"""Durable private chat inbox. Commit each mutation and its outgoing reply together."""

import asyncio
import json
import logging

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Update, WebAppInfo
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from . import assistant
from .attendance import Reply, apply, snapshot
from .core import Problem, allowed, now, require
from .roster import Redeem


def extract(update: Update):
    callback = update.callback_query
    message = callback.message if callback else update.message
    sender = callback.from_user if callback else getattr(message, "from_user", None)
    if (
        not sender
        or sender.is_bot
        or not message
        or message.chat.type != "private"
        or message.chat.id != sender.id
    ):
        return
    return dict(
        tg=sender.id,
        name=sender.first_name[:60],
        text=(callback.data if callback else message.text) or "",
        callback=callback.id if callback else None,
    )


def menu(data, page=0):
    sessions = [e for e in data["events"] if not e["cancelled"]]
    rows = []
    for e in sessions[page : page + 6]:
        rows.append(
            [(e["start"].replace("T", " ") + " · " + e["title"], f"show:{e['id']}")]
        )
    nav = []
    if page:
        nav.append(("Earlier", f"page:{max(0, page - 6)}"))
    if len(sessions) > page + 6:
        nav.append(("Later", f"page:{page + 6}"))
    if nav:
        rows.append(nav)
    return ("Choose a session." if rows else "No open sessions yet."), rows


async def manual(tx, p, msg):
    text = msg["text"].strip()
    if not msg["callback"] and text.startswith(("/start ", "/join ")):
        await apply(tx, p, Redeem(kind="redeem", code=text.split(maxsplit=1)[1]))
        return "Invitation accepted. Use /events to RSVP.", []
    if not allowed(p, "reply"):
        return (
            "Waiting for admin approval. Guests can use /join CODE."
            if p["role"] == "pending"
            else "Access suspended."
        ), []
    if text == "/cancel" and not msg["callback"]:
        await assistant.withdraw(tx, p)
        return "Pending changes discarded.", []
    if not msg["callback"] and text.startswith("/rsvp "):
        _, revision, answer, arrival, departure, *remark = text.split(maxsplit=5)
        eid, ev, rev = map(int, revision.split("."))
        await apply(
            tx,
            p,
            Reply(
                kind="reply",
                event=eid,
                event_version=ev,
                version=rev,
                answer="limited" if answer == "0.5" else answer,
                arrival="" if arrival == "-" else arrival,
                departure="" if departure == "-" else departure,
                remark=remark[0] if remark else "",
            ),
        )
        return "Saved.", [[("Review", f"show:{eid}")]]
    if msg["callback"]:
        command, *args = text.split(":")
        if command == "confirm":
            return await assistant.confirm(tx, p, int(args[0]))
        if command == "discard":
            old = await assistant.pending(tx, p)
            require(
                old and old["id"] == int(args[0]), "Proposal no longer available.", 409
            )
            await assistant.withdraw(tx, p)
            return "Discarded.", []
        if command == "vote":
            eid, ev, rev, answer = args
            data = await snapshot(tx, p)
            prior = next(
                (
                    r
                    for r in data["replies"]
                    if r["event"] == int(eid) and r["player"] == p["id"]
                ),
                {},
            )
            await apply(
                tx,
                p,
                Reply(
                    kind="reply",
                    event=int(eid),
                    event_version=int(ev),
                    version=int(rev),
                    answer=answer,
                    remark=prior.get("remark", "") if answer else "",
                    arrival=prior.get("arrival", "")
                    if answer in ("yes", "limited")
                    else "",
                    departure=prior.get("departure", "")
                    if answer in ("yes", "limited")
                    else "",
                ),
            )
            return "Saved.", [[("Review", f"show:{eid}")]]
        data = await snapshot(tx, p)
        if command == "page":
            return menu(data, int(args[0]))
        if command == "show":
            e = next((e for e in data["events"] if e["id"] == int(args[0])), None)
            require(e and not e["cancelled"])
            r = next(
                (
                    r
                    for r in data["replies"]
                    if r["event"] == e["id"] and r["player"] == p["id"]
                ),
                {},
            )
            prefix = f"vote:{e['id']}:{e['version']}:{r.get('version', 0)}:"
            summary = assistant.attendance(
                data, e, assistant.Intent(operation="attendance")
            )
            return (
                summary
                + f"\n{e['location']}\nYou: {r.get('answer') or 'Unanswered'} {r.get('arrival', '')} {r.get('departure', '')} {r.get('remark', '')}\nReplace your RSVP (remark visible to members), for example:\n/rsvp {e['id']}.{e['version']}.{r.get('version', 0)} 0.5 09:30 - Light drills",
                [
                    [
                        ("Yes", prefix + "yes"),
                        ("0.5", prefix + "limited"),
                        ("No", prefix + "no"),
                        ("Clear", prefix),
                    ]
                ],
            )
        raise Problem("Unknown button")
    if text in ("/start", "/events"):
        data = await snapshot(tx, p)
        from datetime import datetime

        today = datetime.now(tx.cfg.zone).date().isoformat()
        previous = sum(
            e["start"] < today and not e["cancelled"] for e in data["events"]
        )
        total = sum(not e["cancelled"] for e in data["events"])
        return menu(data, max(0, min(previous, total - 1)))
    if (
        not text
        or text.startswith("/")
        or not (tx.cfg.openrouter_api_key and tx.cfg.openrouter_model)
    ):
        return (
            "Use /events for Yes, No or 0.5 (limited). Open Alliance for times and remarks. /cancel discards a proposal.",
            [],
        )


async def access_stamp(tx, tg):
    # Drop delayed replies on an access change, especially revoked invitations.
    return await tx.one(
        """SELECT p.role,p.version,group_concat(i.id) AS invitations FROM players p
        LEFT JOIN invites i ON i.player=p.id AND i.revoked=0 WHERE p.tg=? GROUP BY p.id""",
        tg,
    )


async def finish(tx, job, msg, response):
    text, buttons = response
    body = dict(
        text=text[:4000],
        buttons=buttons,
        callback=msg["callback"],
        access=await access_stamp(tx, msg["tg"]),
    )
    await tx.run(
        "INSERT INTO deliveries(tg,body) VALUES(?,?)", msg["tg"], json.dumps(body)
    )
    await tx.run("UPDATE updates SET payload=NULL WHERE id=?", job["id"])


async def process_one(db, call=assistant.provider):
    async with db.transaction() as tx:
        await tx.run(
            "UPDATE proposals SET actions=NULL,status='expired' WHERE expires<=? AND status='pending'",
            now(),
        )
        await tx.run("DELETE FROM recent WHERE expires<=?", now())
        job = await tx.one(
            "SELECT * FROM updates WHERE payload IS NOT NULL AND due<=? ORDER BY rowid LIMIT 1",
            now(),
        )
        if not job:
            return False
        msg = json.loads(job["payload"])
        p = await tx.identify(msg["tg"], msg["name"])
        try:
            async with tx.conn.begin_nested():
                response = await manual(tx, p, msg)
        except (
            OverflowError,
            ValueError,
            IndexError,
            ValidationError,
            Problem,
            IntegrityError,
        ) as exc:
            response = (
                str(exc)
                if isinstance(exc, Problem)
                else "Unable to save. Reopen /events.",
                [],
            )
        if response:
            await finish(tx, job, msg, response)
            return True
        data = await snapshot(tx, p)
        recent = await tx.one(
            "SELECT context FROM recent WHERE player=? AND expires>?", p["id"], now()
        )
    result = await assistant.infer(
        db.cfg,
        data,
        json.loads(recent["context"]) if recent else None,
        msg["text"],
        call,
    )
    async with db.transaction() as tx:
        if not await tx.one(
            "SELECT id FROM updates WHERE id=? AND payload IS NOT NULL", job["id"]
        ):
            return True
        p = await tx.identify(msg["tg"], msg["name"])
        if not allowed(p, "reply") or data != await snapshot(tx, p):
            response = ("Data changed. Please ask again.", [])
        else:
            response = await assistant.handle_result(tx, p, data, result)
        await finish(tx, job, msg, response)
    return True


async def deliver_one(db, bot: Bot):
    async with db.transaction() as tx:
        job = await tx.one(
            "SELECT * FROM deliveries WHERE due<=? ORDER BY id LIMIT 1", now()
        )
        if not job:
            return False
        body = json.loads(job["body"])
        if body.get("access") != await access_stamp(tx, job["tg"]):
            await tx.run("DELETE FROM deliveries WHERE id=?", job["id"])
            return True
        rows = [
            [InlineKeyboardButton(text=t, callback_data=v) for t, v in row]
            for row in body["buttons"]
        ]
        rows.append(
            [
                InlineKeyboardButton(
                    text="Open Alliance",
                    web_app=WebAppInfo(url=db.cfg.public_base_url + "/app/"),
                )
            ]
        )
    if body["callback"]:
        try:
            await bot.answer_callback_query(body["callback"])
        except TelegramAPIError:
            pass
    try:
        await bot.send_message(
            job["tg"],
            body["text"],
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows),
        )
    except TelegramAPIError as exc:
        async with db.transaction() as tx:
            if job["attempts"] < 7:
                await tx.run(
                    "UPDATE deliveries SET attempts=attempts+1,due=? WHERE id=?",
                    now() + getattr(exc, "retry_after", 2 ** job["attempts"]),
                    job["id"],
                )
                return True
        logging.getLogger(__name__).warning("Telegram delivery exhausted retries")
    async with db.transaction() as tx:
        await tx.run("DELETE FROM deliveries WHERE id=?", job["id"])
    return True


async def worker(fn, *args):
    while True:
        try:
            if await fn(*args):
                continue
        except Exception as exc:  # noqa: BLE001 - keep durable workers alive
            logging.getLogger(__name__).error(
                "Worker %s failed (%s)", fn.__name__, type(exc).__name__
            )
            await asyncio.sleep(2)
        await asyncio.sleep(0.5)
