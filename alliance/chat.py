"""Durable private chat inbox. Commit each mutation and its outgoing reply together."""

import asyncio
import json
import logging
from datetime import datetime
from typing import get_args

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramMigrateToChat,
)
from aiogram.types import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Update
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from . import (
    admin,
    conversation,
    hybrid,
    registration,
    reminder_menu,
    reminders,
    settings,
)
from .attendance import EventType, Reply, apply, check_event, snapshot
from .core import Problem, allowed, now, require
from .drafts import RSVP_LABELS, clock_time, event_name, when
from .history import local_time
from .overview import turnout
from .roster import Redeem

TEAM_CHANGED = "Team details changed while I was working on that. Send your request again and I’ll use the latest details."
RSVP_PROMPT_HEADER = "Limited RSVP for "
EVENT_CATEGORIES = (*get_args(EventType), "All")
BACK_TO_EVENTS = [("Back to events", "category")]
UNEDITABLE_MESSAGE = ("message to edit not found", "message can't be edited")
CHAT_ERRORS = {
    "Access denied": "Please ask a team admin for help with that request.",
    "Record changed. Reopen the latest version.": "Those details have changed. Open /events for the latest information before trying again.",
    "Event cancelled": "That event has been cancelled. Use /events to see what else is on.",
    "Invitation unavailable": "This guest invitation is unavailable. Ask a team admin to check it.",
    "Groups changed": "The groups have changed. Send your request again and I’ll check the latest roster.",
}


def extract(update: Update, bot_id):
    if group_msg := reminder_menu.group_update(update):
        return group_msg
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
    reply = message.reply_to_message if not callback else None
    reply_text = (reply.text or "") if reply else ""
    guided_reply = (
        reply.message_id
        if reply
        and reply.from_user
        and reply.from_user.id == bot_id
        and reply_text.startswith(
            (registration.PROMPT_HEADER, settings.PROMPT_HEADER, RSVP_PROMPT_HEADER)
        )
        else None
    )
    return dict(
        tg=sender.id,
        name=sender.first_name[:60],
        text=(callback.data if callback else message.text) or "",
        callback=callback.id if callback else None,
        menu_message=(
            message.message_id
            if callback
            and getattr(message, "from_user", None)
            and message.from_user.id == bot_id
            else None
        ),
        guided_reply=guided_reply,
        profile_reply=bool(guided_reply and reply_text.startswith(settings.PROMPT_HEADER)),
        rsvp_reply=bool(guided_reply and reply_text.startswith(RSVP_PROMPT_HEADER)),
    )


def category_picker():
    return "Choose an event category.", [
        [(category, f"category:{category}")] for category in EVENT_CATEGORIES
    ]


def menu(data, cfg, page=None, category=None):
    events = [
        e
        for e in data["events"]
        if not e["cancelled"]
        and (category in (None, "All") or e["event_type"] == category)
    ]
    if page is None or page >= len(events):
        today = datetime.now(cfg.zone).date().isoformat()
        page = max(0, min(sum(e["start"] < today for e in events), len(events) - 1))

    category_suffix = f":{category}" if category else ""
    rows = []
    for e in events[page : page + 6]:
        rows.append(
            [(f"{when(e['start'])} · {e['title']}", f"show:{e['id']}")]
        )
    nav = []
    if page:
        nav.append(("Earlier", f"page:{max(0, page - 6)}{category_suffix}"))
    if len(events) > page + 6:
        nav.append(("Later", f"page:{page + 6}{category_suffix}"))
    if nav:
        rows.append(nav)
    text = (
        "Pick an event to see the details or RSVP."
        if events
        else "There are no events to show right now."
    )
    if category:
        text = f"{category} events\n\n{text}"
        rows.append([("Change category", "category")])
    return text, rows


def attendance_summary(data, event):
    start, end = event["start"], event["end"]
    prefix = when(start)
    if end:
        prefix += " – " + (clock_time(end[11:]) if start[:10] == end[:10] else when(end))
    prefix += " · " + event["title"]
    if event["event_type"] != event["title"]:
        prefix += " · " + event["event_type"]
    prefix += f" · {event['location']}\n\n"
    if event.get("description"):
        prefix += event["description"] + "\n\n"
    if data["role"] == "guest":
        names = event["attendees"]
        return prefix + f"{len(names)} attending\n" + ", ".join(names)
    if event.get("history", {}).get("estimated"):
        prefix += "Estimated historical roster\n\n"
    totals = turnout(data, event)
    groups = [
        (f"{gender} Attending", names)
        for gender, names in totals.attending_by_gender.items()
        if gender != "Unspecified" or names
    ]
    groups.extend([("Unavailable", totals.declined), ("Unanswered", totals.unanswered)])
    sections = [
        f"{label} ({len(names)}):\n" + (", ".join(sorted(names)) or "None")
        for label, names in groups
    ]
    return prefix + totals.summary() + "\n" + "\n\n".join(sections)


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
    own_rsvp = " · ".join(
        part
        for part in [
            RSVP_LABELS[r.get("answer") or ""],
            f"Arrive {clock_time(r['arrival'])}" if r.get("arrival") else "",
            f"Leave {clock_time(r['departure'])}" if r.get("departure") else "",
            r.get("remark"),
        ]
        if part
    )
    return (
        summary
        + f"\n\nYour RSVP: {own_rsvp}\n\n"
        + "To add times or a remark, copy and edit this example. "
        + "Limited (0.5) requires a remark that team members can see.\n\n"
        + f"RSVP {when(e['start'], include_year=True)} {e['title']} 0.5 - Light drills only",
        [
            [
                ("Yes", prefix + "yes"),
                ("Limited (0.5)", prefix + "limited"),
                ("No", prefix + "no"),
                ("Clear RSVP", prefix),
            ],
            BACK_TO_EVENTS,
        ],
    )


async def rsvp_view(tx, p, event_id, *, receipt=None, reply_version=None):
    data = await snapshot(tx, p)
    event = next((e for e in data["events"] if e["id"] == event_id), None)
    require(
        event and not event["cancelled"],
        "That event is unavailable. Open /events to see what’s on.",
    )
    text, buttons = event_details(data, event)
    if receipt:
        text = f"{receipt}\n\n{text}"
    view = dict(event=event_id, version=event["version"])
    if receipt:
        view.update(receipt=receipt, reply_version=reply_version)
    return text, buttons, view


async def save_rsvp(tx, p, reply):
    await apply(tx, p, reply)
    event = await tx.one("SELECT title,start FROM events WHERE id=?", reply.event)
    return await rsvp_view(
        tx,
        p,
        reply.event,
        receipt=conversation.rsvp_receipt(event, reply.answer),
        reply_version=reply.version + 1,
    )


async def prompt_rsvp_remark(tx, p, reply):
    event = await check_event(tx, p, reply)
    token = await registration.save_flow(
        tx, p, registration.RSVP_REMARK_STEP, reply.model_dump()
    )
    return (
        RSVP_PROMPT_HEADER + event_name(event)
        + "\n\nReply to this message with a remark to save your RSVP. "
        + "Team members can see it. Use /cancel to exit.",
        [],
        {"prompt": token},
    )


async def handle_rsvp_prompt(tx, p, msg, text):
    is_reply = msg.get("rsvp_reply") and not text.startswith("/")
    is_cancel = not msg["callback"] and text == "/cancel"
    if not (is_reply or is_cancel):
        return None
    current = await registration.flow(tx, p)
    active = current and current["step"] == registration.RSVP_REMARK_STEP
    if is_cancel and not active:
        return None
    if is_cancel:
        await tx.run("DELETE FROM guided_flows WHERE player=?", p["id"])
        return "Limited RSVP cancelled.", [BACK_TO_EVENTS]
    require(
        active and current["prompt_message"] == msg["guided_reply"],
        "That RSVP prompt is out of date. Open /events and tap Limited (0.5) again.",
        409,
    )
    require(
        0 < len(text) <= 240,
        "Reply to the RSVP prompt with a remark of 1 to 240 characters.",
        422,
    )
    result = await save_rsvp(tx, p, Reply(**(current["data"] | {"remark": text})))
    await tx.run("DELETE FROM guided_flows WHERE player=?", p["id"])
    return result


async def manual(tx, p, msg):
    text = msg["text"].strip()
    if not msg["callback"] and text.startswith(("/start ", "/join ")):
        await apply(tx, p, Redeem(kind="redeem", code=text.split(maxsplit=1)[1]))
        return "You’re in! Open /events to see your event and RSVP.", []
    reminder = await reminder_menu.handle(tx, p, msg, text)
    if reminder is not None:
        return reminder
    admin_response = await admin.handle(tx, p, msg, text)
    if admin_response is not None:
        return admin_response
    rsvp_response = await handle_rsvp_prompt(tx, p, msg, text)
    if rsvp_response is not None:
        return rsvp_response
    profile = await settings.handle(tx, p, msg, text)
    if profile is not None:
        return profile
    guided = await registration.handle(tx, p, msg, text)
    if guided is not None:
        return guided
    if not allowed(p, "reply"):
        return "Your access is suspended. Please contact a team admin.", []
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
            reply = Reply(
                kind="reply",
                event=int(eid),
                event_version=int(ev),
                version=int(rev),
                answer=answer,
                remark=prior.get("remark", "") if answer in ("yes", "no") else "",
                arrival=prior.get("arrival", "")
                if answer in ("yes", "limited")
                else "",
                departure=prior.get("departure", "")
                if answer in ("yes", "limited")
                else "",
            )
            if answer == "limited":
                return await prompt_rsvp_remark(tx, p, reply)
            return await save_rsvp(tx, p, reply)
        if command == "category" and not args:
            return category_picker()
        if command in ("category", "page"):
            page = int(args.pop(0)) if command == "page" else None
            category = args[0] if args else None
            require(
                category is None or category in EVENT_CATEGORIES,
                "Choose a category in /events.",
            )
            data = await snapshot(tx, p)
            return (
                *menu(data, tx.cfg, page, category),
                dict(page=page, category=category),
            )
        if command in ("show", "notice"):
            return await rsvp_view(tx, p, int(args[0]))
        raise Problem(
            "That button is out of date. Open /events for the latest options."
        )
    if text == "/events":
        return category_picker()
    if text == "/start":
        data = await snapshot(tx, p)
        return (*menu(data, tx.cfg), dict(page=None))
    return (
        "Open /events to find an event and RSVP. You can add times and remarks in Alliance.",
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
        tg > 0
        and row
        and row["start"] > datetime.now(tx.cfg.zone).isoformat(timespec="minutes")
        and (
            not row["answer"]
            if guard["remind"]
            else row["answer"] in ("yes", "limited")
        )
    )


async def finish(tx, job, msg, response, menu_message=None):
    text, buttons, *view = response
    view = view[0] if view else None
    guided = (view or {}).get("prompt") or (view or {}).get("guided")
    if guided and menu_message:
        await tx.run(
            "UPDATE guided_flows SET menu_message=? WHERE token=?", menu_message, guided
        )
    body = dict(
        text=text[:4000],
        view=view,
        buttons=buttons,
        callback=msg["callback"],
        menu_message=menu_message,
        access=await access_stamp(tx, msg["tg"]),
    )
    await tx.run(
        "INSERT INTO deliveries(tg,body) VALUES(?,?)", msg["tg"], json.dumps(body)
    )
    await tx.run("UPDATE updates SET payload=NULL WHERE id=?", job["id"])


async def show_typing(bot: Bot, chat_id: int):
    try:
        while True:
            await bot.send_chat_action(chat_id=chat_id, action="typing")
            await asyncio.sleep(4)
    except TelegramAPIError:
        # Typing is best effort. The reply has its own delivery and retry path.
        return


async def process_one(db, bot: Bot | None = None):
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
        if "group_status" in msg:
            if not msg["connected"]:
                await reminder_menu.disconnect(tx, msg["group_status"])
            else:
                await tx.run(
                    "UPDATE reminder_settings SET title=? WHERE chat=?",
                    msg["title"],
                    msg["group_status"],
                )
            await tx.run("UPDATE updates SET payload=NULL WHERE id=?", job["id"])
            return True
        if "link_chat" in msg:
            if not await reminder_menu.link_request(tx, msg):
                await tx.run("UPDATE updates SET payload=NULL WHERE id=?", job["id"])
                return True
        else:
            p = await tx.identify(msg["tg"], msg["name"])
        linking = "link_chat" in msg
        use_model = (
            not linking
            and allowed(p, "reply")
            and not msg["callback"]
            and not msg.get("guided_reply")
            and msg["text"].strip()
            and not msg["text"].strip().startswith("/")
        )
        if not use_model and not linking:
            menu_message = msg.get("menu_message")
            text = msg["text"].strip()
            if msg["callback"] and text.startswith("notice:"):
                menu_message = None
            if not msg["callback"] and (msg.get("guided_reply") or text == "/cancel"):
                guided = await tx.one(
                    "SELECT menu_message,prompt_message FROM guided_flows WHERE player=?",
                    p["id"],
                )
                if guided and (
                    text == "/cancel" or msg["guided_reply"] == guided["prompt_message"]
                ):
                    menu_message = guided["menu_message"]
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
                # A late tap or invalid reply must not replace a screen that already moved on.
                menu_message = None
                response = (
                    CHAT_ERRORS.get(str(exc), str(exc))
                    if isinstance(exc, Problem)
                    else (
                        "I couldn’t save those changes. Send the request again to get a fresh draft."
                        if msg["callback"] and msg["text"].startswith("confirm:")
                        else "I couldn’t complete that. Open /events for the latest RSVP options."
                    ),
                    [],
                )
            await finish(tx, job, msg, response, menu_message)
            return True

        if not linking:
            data = await snapshot(tx, p)
            ctx, stored = await conversation.begin_turn(tx, p, data)
            local = local_time(tx)

    if linking:
        title = await reminder_menu.verify_link(bot, msg)
        async with db.transaction() as tx:
            if await reminder_menu.link_request(tx, msg):
                await finish(
                    tx, job, msg, await reminder_menu.propose_link(tx, msg, title)
                )
            else:
                await tx.run("UPDATE updates SET payload=NULL WHERE id=?", job["id"])
        return True

    # Release SQLite during network I/O. Competing workers can only finish once.
    response = None
    typing = asyncio.create_task(show_typing(bot, msg["tg"])) if bot else None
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
        failure = CHAT_ERRORS.get(str(exc), str(exc))
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Hybrid request failed (%s)", type(exc).__name__
        )
        failure = "I couldn’t complete that request. Try sending it again, or use /events to RSVP."
    finally:
        if typing is not None:
            typing.cancel()
            await asyncio.gather(typing, return_exceptions=True)
    async with db.transaction() as tx:
        if not await tx.one(
            "SELECT id FROM updates WHERE id=? AND payload IS NOT NULL", job["id"]
        ):
            return True
        current = await tx.one("SELECT * FROM players WHERE tg=?", msg["tg"])
        reply = (TEAM_CHANGED, [])
        if (
            current
            and allowed(current, "reply")
            and stored == await conversation.stored_state(tx, current)
        ):
            fresh = await snapshot(tx, current)
            pending = response[1] if response else None
            if conversation.response_current(fresh, pending, ctx["snapshot"]):
                if response is None:
                    reply = (failure, [])
                else:
                    reply = await conversation.remember(
                        tx,
                        current,
                        conversation.current_context(ctx, fresh),
                        msg["text"],
                        response,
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
    if not view or view.get("link"):
        return True
    if guided := view.get("prompt") or view.get("guided"):
        return bool(
            await tx.one(
                """SELECT f.player FROM guided_flows f JOIN players p ON p.id=f.player
                   WHERE p.tg=? AND f.token=?""",
                tg,
                guided,
            )
        )
    player = await tx.one("SELECT * FROM players WHERE tg=?", tg)
    if not player or not allowed(player, "reply"):
        return False
    data = await snapshot(tx, player)
    if "hybrid" in view:
        if view["expires"] <= now():
            return False
        pending = None
        if token := view.get("token"):
            stored = await conversation.stored_state(tx, player)
            if not stored or stored.get("token") != token:
                return False
            pending = stored["pending"]
        if not conversation.response_current(data, pending, view["hybrid"]):
            body.update(text=TEAM_CHANGED, buttons=[])
        elif view.get("draft_series"):
            row = await tx.one(
                "SELECT draft_message FROM recent WHERE player=?", player["id"]
            )
            body["draft_player"] = player["id"]
            body["previous_draft"] = row["draft_message"]
        return True
    if "page" in view:
        text, buttons = menu(data, tx.cfg, view["page"], view.get("category"))
    else:
        event = next((e for e in data["events"] if e["id"] == view["event"]), None)
        if not event:
            return False
        if event["cancelled"]:
            text = f"{event_name(event)} has been cancelled. Open /events to see what else is on."
            buttons = [BACK_TO_EVENTS]
        else:
            text, buttons = event_details(data, event)
            if event["version"] != view["version"]:
                text = "Here are the latest event details.\n\n" + text
            elif view.get("receipt") and any(
                reply["event"] == event["id"]
                and reply["player"] == data["me"]
                and reply["version"] == view["reply_version"]
                for reply in data["replies"]
            ):
                text = f"{view['receipt']}\n\n{text}"
    body.update(text=text[:4000], buttons=buttons)
    return True


async def deliver_message(bot, tg, body, markup, prompt):
    if (body.get("view") or {}).get("link"):
        me = await bot.get_me()
        body["text"] = body["text"].replace("@BotUsername", f"@{me.username}")
    if message_id := body.get("menu_message"):
        try:
            if prompt:
                await bot.edit_message_reply_markup(chat_id=tg, message_id=message_id)
            else:
                await bot.edit_message_text(
                    chat_id=tg,
                    message_id=message_id,
                    text=body["text"],
                    reply_markup=markup,
                )
                return message_id
        except TelegramBadRequest as exc:
            error = exc.message.lower()
            if "message is not modified" in error:
                if not prompt:
                    return message_id
            elif not any(reason in error for reason in UNEDITABLE_MESSAGE):
                raise
    sent = await bot.send_message(tg, body["text"], reply_markup=markup)
    return sent.message_id


async def retire_draft(bot, tg, message_id):
    try:
        await bot.delete_message(chat_id=tg, message_id=message_id)
        return
    except TelegramBadRequest as exc:
        if "message to delete not found" in exc.message.lower():
            return
    except TelegramAPIError:
        pass
    try:
        await bot.edit_message_text(
            chat_id=tg,
            message_id=message_id,
            text="This draft was replaced by a newer version.",
            reply_markup=None,
        )
    except TelegramAPIError:
        logging.getLogger(__name__).warning("Could not remove superseded draft")


async def deliver_one(db, bot: Bot):
    async with db.transaction() as tx:
        # A retry must finish before a newer edit can change the same menu.
        job = await tx.one(
            """SELECT d.* FROM deliveries d WHERE d.due<=? AND NOT EXISTS (
                   SELECT 1 FROM deliveries prior WHERE prior.tg=d.tg AND prior.id<d.id
                   AND json_extract(prior.body,'$.menu_message')=
                       json_extract(d.body,'$.menu_message')
               ) ORDER BY d.id LIMIT 1""",
            now(),
        )
        if not job:
            return False
        body = json.loads(job["body"])
        notice = body.get("notice", {})
        tracked = "run" in notice
        if tracked:
            body["text"] = await reminders.render(tx, job["tg"], notice)
            if not body["text"]:
                await reminders.outcome(tx, notice, "skipped")
                await tx.run("DELETE FROM deliveries WHERE id=?", job["id"])
                return True
        elif (
            body.get("access") != await access_stamp(tx, job["tg"])
            or (
                "registration" in body
                and not await tx.one(
                    "SELECT player FROM registrations WHERE player=? AND version=?",
                    body["registration"]["player"],
                    body["registration"]["version"],
                )
            )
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
        prompt = (body.get("view") or {}).get("prompt")
        markup = InlineKeyboardMarkup(inline_keyboard=rows) if rows else None
        if prompt:
            markup = ForceReply(force_reply=True)
    message_id = None
    try:
        message_id = await deliver_message(bot, job["tg"], body, markup, prompt)
    except TelegramAPIError as exc:
        async with db.transaction() as tx:
            permanent = tracked and isinstance(
                exc, (TelegramForbiddenError, TelegramBadRequest, TelegramMigrateToChat)
            )
            if not permanent and job["attempts"] < 7:
                await tx.run(
                    "UPDATE deliveries SET attempts=attempts+1,due=? WHERE id=?",
                    now() + getattr(exc, "retry_after", 2 ** job["attempts"]),
                    job["id"],
                )
                return True
            if permanent and notice["channel"] == "group":
                await reminder_menu.disconnect(tx, job["tg"])
        logging.getLogger(__name__).warning(
            "Telegram delivery failed (%s)", type(exc).__name__
        )
    retire_id = None
    async with db.transaction() as tx:
        if tracked:
            await reminders.outcome(
                tx, notice, "sent" if message_id is not None else "failed"
            )
        if message_id is not None and "draft_player" in body:
            # Only the delivery that replaced this exact draft may retire it.
            previous = body["previous_draft"]
            updated = await tx.run(
                """UPDATE recent SET draft_message=?
                   WHERE player=(SELECT id FROM players WHERE id=? AND tg=?)
                     AND json_extract(context,'$.draft_series')=?
                     AND draft_message IS ?""",
                message_id,
                body["draft_player"],
                job["tg"],
                body["view"]["draft_series"],
                previous,
            )
            if updated.rowcount == 1 and previous != message_id:
                retire_id = previous
        if message_id is not None and prompt:
            await tx.run(
                "UPDATE guided_flows SET prompt_message=? WHERE token=?",
                message_id,
                prompt,
            )
        elif message_id is not None and (
            guided := (body.get("view") or {}).get("guided")
        ):
            await tx.run(
                "UPDATE guided_flows SET menu_message=? WHERE token=?",
                message_id,
                guided,
            )
        await tx.run("DELETE FROM deliveries WHERE id=?", job["id"])
    if retire_id:
        await retire_draft(bot, job["tg"], retire_id)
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
