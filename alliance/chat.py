"""Durable private chat inbox. Commit each mutation and its outgoing reply together."""

import asyncio
import json
import logging
import re
from contextlib import ExitStack
from datetime import datetime
from typing import get_args

from aiogram import Bot
from aiogram.exceptions import (
    TelegramAPIError,
    TelegramBadRequest,
    TelegramForbiddenError,
    TelegramMigrateToChat,
)
from aiogram.types import (
    ForceReply,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputRichMessage,
    Update,
)
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from . import (
    admin,
    announcements,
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
from .personalities import DEFAULT, copy_text, recipient, using
from .roster import Redeem

RSVP_PROMPT_HEADER = "Limited RSVP for "
EVENT_CATEGORIES = (*get_args(EventType), "All")


def back_to_events():
    return [(copy_text("events.back"), "category")]


UNEDITABLE_MESSAGE = ("message to edit not found", "message can't be edited")


CHAT_ERRORS = {
    "Access denied": "errors.access",
    "Record changed. Reopen the latest version.": "errors.record_changed",
    "Event cancelled": "errors.cancelled",
    "Invitation unavailable": "errors.invitation",
    "Groups changed": "errors.groups",
    "Approve the registration before granting admin access.": "errors.approve_first",
}


def chat_error(exc):
    key = CHAT_ERRORS.get(str(exc))
    return copy_text(key) if key else str(exc)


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
            (
                registration.PROMPT_HEADER,
                settings.PROMPT_HEADER,
                RSVP_PROMPT_HEADER,
                announcements.PROMPT,
                announcements.EDIT_PROMPT,
            )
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
        announcement_reply=bool(
            guided_reply
            and reply_text.startswith((announcements.PROMPT, announcements.EDIT_PROMPT))
        ),
        profile_reply=bool(
            guided_reply and reply_text.startswith(settings.PROMPT_HEADER)
        ),
        rsvp_reply=bool(guided_reply and reply_text.startswith(RSVP_PROMPT_HEADER)),
    )


def category_picker():
    return copy_text("events.choose_category"), [
        [
            (
                copy_text("events.all") if category == "All" else category,
                f"category:{category}",
            )
        ]
        for category in EVENT_CATEGORIES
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
            [
                (
                    copy_text("events.choice", time=when(e["start"]), title=e["title"]),
                    f"show:{e['id']}",
                )
            ]
        )
    nav = []
    if page:
        nav.append(
            (copy_text("general.earlier"), f"page:{max(0, page - 6)}{category_suffix}")
        )
    if len(events) > page + 6:
        nav.append((copy_text("general.later"), f"page:{page + 6}{category_suffix}"))
    if nav:
        rows.append(nav)
    text = copy_text("events.pick") if events else copy_text("events.empty")
    if category:
        text = copy_text("events.category", category=category, text=text)
        rows.append([(copy_text("events.change_category"), "category")])
    return text, rows


def attendance_summary(data, event):
    start, end = event["start"], event["end"]
    prefix = when(start)
    if end:
        prefix += " – " + (
            clock_time(end[11:]) if start[:10] == end[:10] else when(end)
        )
    prefix += " · " + event["title"]
    if event["event_type"] != event["title"]:
        prefix += " · " + event["event_type"]
    prefix += f" · {event['location']}\n\n"
    if event.get("description"):
        prefix += event["description"] + "\n\n"
    if data["role"] == "guest":
        names = event["attendees"]
        return (
            prefix + copy_text("events.attending", count=len(names)) + ", ".join(names)
        )
    if event.get("history", {}).get("estimated"):
        prefix += copy_text("events.estimated")
    totals = turnout(data, event)
    groups = [
        (copy_text("events.gender", gender=gender), names)
        for gender, names in totals.attending_by_gender.items()
        if gender != "Unspecified" or names
    ]
    groups.extend(
        [
            (copy_text("events.unavailable"), totals.declined),
            (copy_text("events.unanswered"), totals.unanswered),
        ]
    )
    sections = [
        f"{label} ({len(names)}):\n"
        + (", ".join(sorted(names)) or copy_text("general.none"))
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
            copy_text("rsvp.arrival", arrival=clock_time(r["arrival"]))
            if r.get("arrival")
            else "",
            copy_text("rsvp.departure", departure=clock_time(r["departure"]))
            if r.get("departure")
            else "",
            r.get("remark"),
        ]
        if part
    )
    return (
        summary
        + copy_text("rsvp.current", own_rsvp=own_rsvp)
        + copy_text("rsvp.instructions")
        + copy_text(
            "rsvp.example", time=when(e["start"], include_year=True), title=e["title"]
        ),
        [
            [
                (copy_text("rsvp.yes"), prefix + "yes"),
                (copy_text("rsvp.limited"), prefix + "limited"),
                (copy_text("rsvp.no"), prefix + "no"),
                (copy_text("rsvp.clear"), prefix),
            ],
            back_to_events(),
        ],
    )


async def rsvp_view(tx, p, event_id, *, receipt=None, reply_version=None):
    data = await snapshot(tx, p)
    event = next((e for e in data["events"] if e["id"] == event_id), None)
    require(
        event and not event["cancelled"],
        copy_text("errors.unavailable"),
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
        RSVP_PROMPT_HEADER + event_name(event) + copy_text("rsvp.prompt"),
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
        return copy_text("rsvp.cancelled"), [back_to_events()]
    require(
        active and current["prompt_message"] == msg["guided_reply"],
        copy_text("errors.rsvp_stale"),
        409,
    )
    require(
        0 < len(text) <= 240,
        copy_text("errors.remark_length"),
        422,
    )
    result = await save_rsvp(tx, p, Reply(**(current["data"] | {"remark": text})))
    await tx.run("DELETE FROM guided_flows WHERE player=?", p["id"])
    return result


async def manual_announcement(tx, p, msg, text):
    require(allowed(p, "manage"), announcements.ACCESS)
    current = None
    if msg.get("announcement_reply"):
        current = await registration.flow(tx, p)
        require(
            current
            and current["step"] == "announcement"
            and current["prompt_message"] == msg["guided_reply"],
            "This prompt expired. Use /announcement again.",
        )
        message = msg["text"]
    elif text == "/announcement":
        await tx.run("DELETE FROM recent WHERE player=?", p["id"])
        token = await registration.save_flow(tx, p, "announcement", {})
        return (
            announcements.PROMPT
            + "Reply with the exact text to preview, or use /cancel.",
            [],
            {"prompt": token},
        )
    else:
        message = msg["text"].lstrip().split(maxsplit=1)[1]
    data = await snapshot(tx, p)
    group = False
    edit_prompt = None
    if current and "group" in current["data"]:
        editing = await conversation.state(tx, p, data)
        require(editing.get("editing") == current["token"], copy_text("errors.draft"))
        group = current["data"]["group"]
        edit_prompt = current["prompt_message"]
    plan = announcements.draft(data, message, group=group)
    await tx.run(
        "DELETE FROM guided_flows WHERE player=? AND step='announcement'", p["id"]
    )
    ctx = conversation.current_context(None, data)
    preview, buttons, view = await conversation.remember(
        tx, p, ctx, "/announcement", (plan["preview"], plan)
    )
    if edit_prompt:
        view["edit_prompt"] = edit_prompt
    return preview, buttons, view


async def manual(tx, p, msg):
    text = msg["text"].strip()
    if not msg["callback"]:
        if text == "/cancel":
            current = await registration.flow(tx, p)
            if current and current["step"] == "announcement":
                await tx.run("DELETE FROM guided_flows WHERE player=?", p["id"])
                return "Announcement cancelled.", []
            if not current:
                context = await conversation.stored_state(tx, p)
                pending = context and context.get("pending")
                if pending and pending["actions"][0]["kind"] == "announcement":
                    await tx.run("DELETE FROM recent WHERE player=?", p["id"])
                    return "Announcement cancelled.", []
        elif msg.get("announcement_reply") or text.split(maxsplit=1)[:1] == [
            "/announcement"
        ]:
            return await manual_announcement(tx, p, msg, text)
    if not msg["callback"] and text == "/sync":
        require(allowed(p, "manage"))
        if not tx.cfg.sheets_enabled:
            return "Google Sheets sync is disabled.", []
        await tx.run("UPDATE sheet_sync SET revision=revision+1")
        await tx.run(
            "INSERT OR REPLACE INTO sheet_requests SELECT ?,revision FROM sheet_sync",
            p["id"],
        )
        return "Attendance refresh queued. I’ll report the result here.", []
    if not msg["callback"] and text.startswith(("/start ", "/join ")):
        await apply(tx, p, Redeem(kind="redeem", code=text.split(maxsplit=1)[1]))
        return copy_text("general.joined"), []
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
        return copy_text("errors.suspended"), []
    if msg["callback"]:
        command, *args = text.split(":")
        if command in ("confirm", "discard", "announce_group", "announce_edit"):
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
                copy_text("errors.category"),
            )
            data = await snapshot(tx, p)
            return (
                *menu(data, tx.cfg, page, category),
                dict(page=page, category=category),
            )
        if command in ("show", "notice"):
            return await rsvp_view(tx, p, int(args[0]))
        raise Problem(copy_text("errors.button"))
    if text == "/events":
        return category_picker()
    if text == "/start":
        data = await snapshot(tx, p)
        return (*menu(data, tx.cfg), dict(page=None))
    return (
        copy_text("general.help"),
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
    with ExitStack() as scope:
        return await _process_one(db, bot, scope)


async def _process_one(db, bot, scope):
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
        personality = await recipient(tx, msg["tg"])
        scope.enter_context(using(personality))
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
            outcome = "handled"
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
                outcome = "rejected"
                # A late tap or invalid reply must not replace a screen that already moved on.
                menu_message = None
                response = (
                    chat_error(exc)
                    if isinstance(exc, Problem)
                    else (
                        copy_text("errors.save")
                        if msg["callback"] and msg["text"].startswith("confirm:")
                        else copy_text("errors.manual")
                    ),
                    [],
                )
            await finish(tx, job, msg, response, menu_message)
            logging.getLogger(__name__).debug(
                "Chat handler: route=manual outcome=%s", outcome
            )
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
    logging.getLogger(__name__).debug("Chat model request started")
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
                personality=personality,
            )
    except Problem as exc:
        failure = chat_error(exc)
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "Hybrid request failed (%s)", type(exc).__name__
        )
        failure = copy_text("errors.chat")
    finally:
        if typing is not None:
            typing.cancel()
            await asyncio.gather(typing, return_exceptions=True)
    logging.getLogger(__name__).debug(
        "Chat model request completed: outcome=%s",
        "fallback" if response is None else "response",
    )
    async with db.transaction() as tx:
        if not await tx.one(
            "SELECT id FROM updates WHERE id=? AND payload IS NOT NULL", job["id"]
        ):
            return True
        current = await tx.one("SELECT * FROM players WHERE tg=?", msg["tg"])
        reply = (copy_text("errors.team_changed"), [])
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
            body.update(text=copy_text("errors.team_changed"), buttons=[])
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
            text = copy_text("events.cancelled", event=event_name(event))
            buttons = [back_to_events()]
        else:
            text, buttons = event_details(data, event)
            if event["version"] != view["version"]:
                text = copy_text("events.latest") + text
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
    view = body.get("view") or {}
    if view.get("link"):
        me = await bot.get_me()
        body["text"] = body["text"].replace("@BotUsername", f"@{me.username}")
    text = body["text"]
    # Keep previews literal and prevent model-supplied HTML controls or media.
    if (
        "hybrid" in view
        and not view.get("token")
        and not re.search(r"<[a-zA-Z!/]|!\[", text)
    ):
        # Older model replies sometimes escaped both bold delimiters.
        markdown = re.sub(r"\\\*\\\*([^*\n]+?)\\\*\\\*", r"**\1**", text)
        rich = InputRichMessage(markdown=markdown)
        try:
            return await send_or_edit(bot, tg, body, markup, prompt, rich)
        except TelegramBadRequest:
            # Telegram rejected the rich request. Retry once as literal text.
            pass
    return await send_or_edit(bot, tg, body, markup, prompt)


async def send_or_edit(bot, tg, body, markup, prompt, rich=None):
    if message_id := body.get("menu_message"):
        try:
            if prompt:
                await bot.edit_message_reply_markup(chat_id=tg, message_id=message_id)
            else:
                await bot.edit_message_text(
                    chat_id=tg,
                    message_id=message_id,
                    reply_markup=markup,
                    **({"rich_message": rich} if rich else {"text": body["text"]}),
                )
                return message_id
        except TelegramBadRequest as exc:
            error = exc.message.lower()
            if "message is not modified" in error:
                if not prompt:
                    return message_id
            elif not any(reason in error for reason in UNEDITABLE_MESSAGE):
                raise
    if rich:
        sent = await bot.send_rich_message(tg, rich_message=rich, reply_markup=markup)
    else:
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
            text=copy_text("drafts.replaced"),
            reply_markup=None,
        )
    except TelegramAPIError:
        logging.getLogger(__name__).warning("Could not remove superseded draft")


async def deliver_one(db, bot: Bot):
    with ExitStack() as scope:
        return await _deliver_one(db, bot, scope)


async def _deliver_one(db, bot, scope):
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
        style = (
            DEFAULT
            if notice.get("channel") == "group"
            else await recipient(tx, job["tg"])
        )
        scope.enter_context(using(style))
        tracked = "run" in notice
        if tracked:
            if notice["channel"] == "private" and notice["kind"] != "announcement":
                body["buttons"] = reminders.notice_buttons(notice["event"])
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
    # Clean up only after the revised preview has reached Telegram.
    edit_prompt = (body.get("view") or {}).get("edit_prompt")
    if (
        edit_prompt
        and "draft_player" in body
        and message_id
        and message_id != edit_prompt
    ):
        try:
            await bot.delete_message(chat_id=job["tg"], message_id=edit_prompt)
        except TelegramAPIError:
            pass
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
