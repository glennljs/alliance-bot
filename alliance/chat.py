"""Durable private chat inbox. Commit each mutation and its outgoing reply together."""

import asyncio
import json
import logging
from datetime import datetime

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Update
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from . import conversation, hybrid
from .attendance import Reply, apply, snapshot
from .core import Problem, allowed, now, require
from .history import local_time
from .overview import turnout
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


def initial_page(data, cfg):
    today = datetime.now(cfg.zone).date().isoformat()
    starts = [e["start"] for e in data["events"] if not e["cancelled"]]
    return max(0, min(sum(start < today for start in starts), len(starts) - 1))


def menu(data, page=0):
    events = [e for e in data["events"] if not e["cancelled"]]
    rows = []
    for e in events[page : page + 6]:
        rows.append(
            [(e["start"].replace("T", " ") + " · " + e["title"], f"show:{e['id']}")]
        )
    nav = []
    if page:
        nav.append(("Earlier", f"page:{max(0, page - 6)}"))
    if len(events) > page + 6:
        nav.append(("Later", f"page:{page + 6}"))
    if nav:
        rows.append(nav)
    return ("Choose an event." if rows else "No open events yet."), rows


def attendance_summary(data, event):
    prefix = event["start"].replace("T", " ")
    if event["end"]:
        prefix += " – " + event["end"].replace("T", " ")
    prefix += " · " + event["title"]
    if event["event_type"] != event["title"]:
        prefix += " · " + event["event_type"]
    prefix += "\n"
    if data["role"] == "guest":
        names = event["attendees"]
        return prefix + f"{len(names)} attending\n" + ", ".join(names)
    if event.get("history", {}).get("estimated"):
        prefix += "Estimated historical roster\n"
    totals = turnout(data, event)
    names = sorted(totals.full + [name + " (0.5)" for name in totals.limited])
    return prefix + totals.summary() + "\n" + ", ".join(names)


def event_details(data, e):
    r = next(
        (
            r
            for r in data["replies"]
            if r["event"] == e["id"] and r["player"] == data["me"]
        ),
        {},
    )
    prefix = f"vote:{e['id']}:{e['version']}:{r.get('version', 0)}:"
    summary = attendance_summary(data, e)[:3300]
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
        if command in ("confirm", "discard"):
            return await conversation.decide(tx, p, text)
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
            page = int(args[0])
            return (*menu(data, page), dict(page=page))
        if command == "show":
            e = next((e for e in data["events"] if e["id"] == int(args[0])), None)
            require(e and not e["cancelled"])
            return (
                *event_details(data, e),
                dict(event=e["id"], version=e["version"]),
            )
        raise Problem("Unknown button")
    if text in ("/start", "/events"):
        data = await snapshot(tx, p)

        return (*menu(data, initial_page(data, tx.cfg)), dict(page=None))
    return (
        "Use /events for Yes, No or 0.5 (limited). Open Alliance for times and remarks.",
        [],
    )


async def access_stamp(tx, tg):
    return await tx.one(
        """SELECT p.role,p.version,group_concat(i.id) AS invitations FROM players p
        LEFT JOIN invites i ON i.player=p.id AND i.revoked=0 WHERE p.tg=? GROUP BY p.id""",
        tg,
    )


async def still_eligible(tx, tg, guard):
    """Recheck recipients and event state immediately before delivery."""
    row = await tx.one(
        """SELECT e.start,r.answer FROM players p JOIN events e ON e.id=?
        JOIN players a ON a.id=? AND a.role='admin'
        LEFT JOIN rsvps r ON r.player=p.id AND r.event=e.id
        WHERE p.tg=? AND e.version=? AND e.cancelled=0
        AND (p.role IN ('member','admin') OR (p.role='guest' AND EXISTS
          (SELECT 1 FROM invites WHERE player=p.id AND event=e.id AND revoked=0)))
        AND (? IS NULL OR EXISTS (SELECT 1 FROM memberships WHERE player=p.id AND group_id=?))""",
        guard["event"],
        guard["admin"],
        tg,
        guard["version"],
        guard["group"],
        guard["group"],
    )
    return bool(
        row
        and row["start"] > datetime.now(tx.cfg.zone).isoformat(timespec="minutes")
        and (
            not row["answer"]
            if guard["remind"]
            else row["answer"] in ("yes", "limited")
        )
    )


async def finish(tx, job, msg, response):
    text, buttons, *view = response
    body = dict(
        text=text[:4000],
        view=view[0] if view else None,
        buttons=buttons,
        callback=msg["callback"],
        access=await access_stamp(tx, msg["tg"]),
    )
    await tx.run(
        "INSERT INTO deliveries(tg,body) VALUES(?,?)", msg["tg"], json.dumps(body)
    )
    await tx.run("UPDATE updates SET payload=NULL WHERE id=?", job["id"])


async def process_one(db):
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
        use_model = (
            allowed(p, "reply")
            and not msg["callback"]
            and msg["text"].strip()
            and not msg["text"].strip().startswith("/")
        )
        if not use_model:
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
            await finish(tx, job, msg, response)
            return True

        data = await snapshot(tx, p)
        ctx = await conversation.begin_turn(tx, p, data)
        local = local_time(tx)

    # Release SQLite during network I/O. Competing workers can only finish once.
    response = None
    try:
        async with asyncio.timeout(60):
            response = await hybrid.turn(
                data,
                local,
                msg["text"],
                ctx["history"],
                ctx["pending"],
                lambda messages, options: hybrid.complete(db.cfg, messages, options),
            )
    except Problem as exc:
        failure = str(exc)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Hybrid request failed (%s)", type(exc).__name__
        )
        failure = "I couldn’t complete that request. Nothing was saved. Try again or use /events."
    async with db.transaction() as tx:
        if not await tx.one(
            "SELECT id FROM updates WHERE id=? AND payload IS NOT NULL", job["id"]
        ):
            return True
        current = await tx.one("SELECT * FROM players WHERE tg=?", msg["tg"])
        reply = ("Data or access changed. Please ask again.", [])
        if current and allowed(current, "reply"):
            fresh = await snapshot(tx, current)
            if ctx == await conversation.state(tx, current, fresh):
                if response is None:
                    reply = (failure, [])
                else:
                    reply = await conversation.remember(
                        tx, current, ctx, msg["text"], response
                    )
        await finish(tx, job, msg, reply)
    return True


async def refresh_view(tx, tg, body):
    """Refresh read-only replies on every attempt. Never replay a mutation."""
    view = body.get("view")
    if "view" not in body and body["buttons"] and "notice" not in body:
        # Before view metadata, event details carried the revision in the vote button.
        first = body["buttons"][0][0][1]
        if first.startswith("vote:"):
            _, event, version, *_ = first.split(":")
            view = dict(event=int(event), version=int(version))
        elif first.startswith("show:") and body["text"] in (
            "Choose a session.",
            "Choose an event.",
        ):
            view = dict(page=None)
    if not view:
        return True
    player = await tx.one("SELECT * FROM players WHERE tg=?", tg)
    if not player or not allowed(player, "reply"):
        return False
    data = await snapshot(tx, player)
    if "hybrid" in view:
        if view["expires"] <= now():
            return False
        if conversation.fingerprint(data) != view["hybrid"]:
            body.update(text="Team data changed. Please ask again.", buttons=[])
        elif (
            view.get("token")
            and (await conversation.state(tx, player, data)).get("token")
            != view["token"]
        ):
            return False
        return True
    if "page" in view:
        page = view["page"]
        if page is None or page >= sum(not e["cancelled"] for e in data["events"]):
            page = initial_page(data, tx.cfg)
        text, buttons = menu(data, page)
    else:
        event = next((e for e in data["events"] if e["id"] == view["event"]), None)
        if not event:
            return False
        if event["cancelled"]:
            text = f"{event['title']} on {event['start'].replace('T', ' ')} has been cancelled. Use /events for other events."
            buttons = []
        else:
            text, buttons = event_details(data, event)
            if event["version"] != view["version"]:
                text = "Updated event details\n" + text
    body.update(text=text[:4000], buttons=buttons)
    return True


async def deliver_one(db, bot: Bot):
    async with db.transaction() as tx:
        job = await tx.one(
            "SELECT * FROM deliveries WHERE due<=? ORDER BY id LIMIT 1", now()
        )
        if not job:
            return False
        body = json.loads(job["body"])
        if (
            body.get("access") != await access_stamp(tx, job["tg"])
            or (
                "notice" in body
                and not await still_eligible(tx, job["tg"], body["notice"])
            )
            or not await refresh_view(tx, job["tg"], body)
        ):
            await tx.run("DELETE FROM deliveries WHERE id=?", job["id"])
            return True
        rows = [
            [InlineKeyboardButton(text=t, callback_data=v) for t, v in row]
            for row in body["buttons"]
        ]
    try:
        await bot.send_message(
            job["tg"],
            body["text"],
            reply_markup=InlineKeyboardMarkup(inline_keyboard=rows) if rows else None,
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
    if body["callback"]:
        try:
            await bot.answer_callback_query(body["callback"])
        except TelegramAPIError:
            pass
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
