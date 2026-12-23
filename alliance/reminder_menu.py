"""Private administration and the one permitted group setup command."""

import re
import secrets
from datetime import datetime

from aiogram.exceptions import TelegramAPIError

from . import conversation, reminders
from .attendance import snapshot
from .core import allowed, digest, now, require
from .drafts import build, calendar, event_name
from .history import local_time
from .personalities import copy_text
from .registration import admin_menu_row


def modes():
    return {
        "private": copy_text("reminders.private"),
        "group": copy_text("reminders.group"),
        "both": copy_text("reminders.both"),
        "off": copy_text("reminders.off"),
    }


def audiences():
    return {
        "attending": copy_text("reminders.attending"),
        "all": copy_text("reminders.all"),
    }


def group_menu_row():
    return [(copy_text("admin.group"), "rem:group")]


def group_update(update):
    change = update.my_chat_member
    if change and change.chat.type in ("group", "supergroup"):
        member = change.new_chat_member
        return dict(
            group_status=change.chat.id,
            title=change.chat.title,
            connected=can_send(member),
        )
    message = update.message
    if not message or message.chat.type not in ("group", "supergroup"):
        return
    sender = message.from_user
    match = re.fullmatch(r"/link(?:@(\w+))?\s+([\w-]{16,32})", message.text or "")
    if match and sender and not sender.is_bot and not message.sender_chat:
        return dict(
            tg=sender.id,
            name=sender.first_name[:60],
            callback=None,
            link_chat=message.chat.id,
            username=match[1],
            code=digest(match[2]),
        )


def can_send(member):
    return member.status in ("administrator", "creator", "member") or (
        member.status == "restricted" and member.is_member and member.can_send_messages
    )


async def disconnect(tx, chat):
    await tx.run("DELETE FROM group_link WHERE chat=?", chat)
    await tx.run(
        """UPDATE reminder_settings SET connected=0, generation=generation+1,
                    version=version+1 WHERE chat=? AND connected=1""",
        chat,
    )


async def verify_link(bot, msg):
    try:
        me = await bot.get_me()
        if msg["username"] and msg["username"].lower() != me.username.lower():
            return
        chat = await bot.get_chat(msg["link_chat"])
        member = await bot.get_chat_member(chat.id, me.id)
        if (
            chat.type in ("group", "supergroup")
            and can_send(member)
            and (
                member.status != "member"
                or not chat.permissions
                or chat.permissions.can_send_messages
            )
        ):
            return chat.title
    except TelegramAPIError:
        return


async def link_request(tx, msg):
    if msg["tg"] != tx.cfg.owner_telegram_id:
        return
    return await tx.one(
        "SELECT id FROM group_link WHERE token=? AND expires>? AND chat IS NULL",
        msg["code"],
        now(),
    )


async def propose_link(tx, msg, title):
    if not title:
        return (
            copy_text("errors.verify"),
            [group_menu_row()],
        )
    token = secrets.token_urlsafe(12)
    await tx.run(
        "UPDATE group_link SET token=?,chat=?,title=? WHERE id=1",
        digest(token),
        msg["link_chat"],
        title,
    )
    return (
        copy_text("reminders.link_prompt", title=title, link_chat=msg["link_chat"]),
        [
            [(copy_text("reminders.confirm_link"), f"rem:save:{token}")],
            [(copy_text("general.cancel"), "rem:cancel")],
        ],
    )


async def history(tx):
    rows = await tx.rows(
        """SELECT r.*,e.title,p.name FROM reminder_runs r
           LEFT JOIN events e ON r.event=e.id LEFT JOIN players p ON p.id=r.actor
           ORDER BY r.id DESC LIMIT 8"""
    )
    lines = [copy_text("reminders.recent")] if rows else [copy_text("reminders.empty")]
    labels = {
        "announcement": "Announcement",
        "auto": copy_text("reminders.auto"),
        "remind": copy_text("reminders.rsvp"),
        "notify": copy_text("reminders.update_label"),
        "test": copy_text("reminders.test"),
    }
    for r in rows:
        due = datetime.fromtimestamp(r["due"], tx.cfg.zone)
        pending = r["total"] - r["sent"] - r["failed"] - r["skipped"]
        line = copy_text(
            "reminders.history_entry",
            title="Team"
            if r["kind"] == "announcement"
            else r["title"] or copy_text("admin.group"),
            kind=labels[r["kind"]],
            actor=r["name"] or copy_text("reminders.scheduler"),
            due=due.strftime("%d %b %Y %H:%M"),
            destination=r["destination"],
        )
        if r["mode"] != "group":
            line += copy_text(
                "reminders.counts",
                sent=r["sent"],
                failed=r["failed"],
                skipped=r["skipped"],
                pending=pending,
            )
        if r["group_status"]:
            line += copy_text("reminders.status", group_status=r["group_status"])
        lines.append(line)
    return "\n\n".join(lines), [
        [(copy_text("general.refresh"), "rem:history")],
        admin_menu_row(),
    ]


def preferences(config):
    version = config["version"]
    rows = [
        [(label, f"rem:mode:{value}:{version}")] for value, label in modes().items()
    ]
    rows.extend(
        [
            [(label, f"rem:audience:{value}:{version}")]
            for value, label in audiences().items()
        ]
    )
    text = copy_text(
        "reminders.preferences",
        mode=modes()[config["mode"]],
        audience=audiences()[config["audience"]],
    )
    if not config["connected"] and config["mode"] in ("both", "group"):
        text += copy_text("reminders.unavailable")
    return text, [*rows, admin_menu_row()]


async def group_menu(tx, actor, action, args, config):
    owner = actor["tg"] == tx.cfg.owner_telegram_id
    title = config["title"]
    version = config["version"]
    if action == "group":
        rows = []
        if owner:
            rows.append(
                [
                    (
                        copy_text("reminders.replace")
                        if title
                        else copy_text("reminders.link"),
                        "rem:link",
                    )
                ]
            )
            if title:
                rows.append([(copy_text("reminders.unlink"), f"rem:unlink:{version}")])
            if config["connected"]:
                rows.append(
                    [(copy_text("reminders.test_button"), f"rem:test:{version}")]
                )
        status = (
            copy_text("reminders.connected")
            if config["connected"]
            else copy_text("reminders.disconnected")
        )
        text = f"{title} · {status}" if title else copy_text("reminders.no_group")
        return text, [*rows, admin_menu_row()]
    require(owner, copy_text("errors.group_owner"))
    if action == "link":
        token = secrets.token_urlsafe(12)
        await tx.run(
            "INSERT OR REPLACE INTO group_link VALUES(1,?,?,NULL,NULL)",
            digest(token),
            now() + 600,
        )
        return (
            copy_text("reminders.link_instructions") + f"/link@BotUsername {token}",
            [[(copy_text("general.cancel"), "rem:cancel")]],
            dict(link=True),
        )
    if action == "cancel":
        await tx.run("DELETE FROM group_link")
        return copy_text("reminders.cancelled"), [group_menu_row()]
    if action == "save":
        link = await tx.one(
            "SELECT * FROM group_link WHERE token=? AND expires>? AND chat IS NOT NULL",
            digest(args[0]),
            now(),
        )
        require(link, copy_text("errors.link"))
        await tx.run(
            """UPDATE reminder_settings SET chat=?,title=?,connected=1,
                       generation=generation+1,version=version+1""",
            link["chat"],
            link["title"],
        )
        await tx.run("DELETE FROM group_link")
        await tx.audit(actor, "link_group", link["chat"])
        return copy_text("reminders.linked", title=link["title"]), [group_menu_row()]
    require(title and args == [str(version)], copy_text("errors.preferences"))
    if action in ("unlink", "test"):
        label = (
            copy_text("reminders.unlink_action")
            if action == "unlink"
            else copy_text("reminders.send_test")
        )
        return copy_text("reminders.action", action=label, title=title), [
            [(copy_text("general.confirm"), f"rem:do_{action}:{version}")],
            group_menu_row(),
        ]
    if action == "do_unlink":
        await tx.run("""UPDATE reminder_settings SET chat=NULL,title=NULL,connected=0,
                        generation=generation+1,version=version+1""")
        await tx.run("DELETE FROM group_link")
        await tx.audit(actor, "unlink_group", config["chat"])
        return copy_text("reminders.unlinked"), [group_menu_row()]
    require(
        action == "do_test" and config["connected"], copy_text("errors.preferences")
    )
    await tx.run("UPDATE reminder_settings SET version=version+1")
    await reminders.enqueue(
        tx, config, {}, "test", now(), "group", None, {}, actor=actor["id"]
    )
    return copy_text("reminders.queued"), [group_menu_row()]


async def manual(tx, actor, action, args):
    data = await snapshot(tx, actor)
    events = calendar(data)
    local = local_time(tx)
    ctx = await conversation.state(tx, actor, data)
    if action in ("switch", "back"):
        require(
            ctx.get("token") == args[0] and ctx.get("pending"),
            copy_text("errors.draft"),
        )
        cmd = ctx["pending"]["actions"][0]
        require(cmd["kind"] == "remind")
        if action == "back":
            action, args = "events", []
    if action == "events":
        if ctx.get("pending") and ctx["pending"]["actions"][0]["kind"] == "remind":
            await tx.run("DELETE FROM recent WHERE player=?", actor["id"])
        page = int(args[0]) if args else 0
        upcoming = [e for e in events if not e["cancelled"] and e["start"] > local]
        rows = [
            [(event_name(e), f"rem:pick:{e['id']}:{e['version']}")]
            for e in upcoming[page : page + 8]
        ]
        if page:
            rows.append(
                [(copy_text("general.earlier"), f"rem:events:{max(0, page - 8)}")]
            )
        if len(upcoming) > page + 8:
            rows.append([(copy_text("general.more"), f"rem:events:{page + 8}")])
        return (
            copy_text("reminders.choose") if rows else copy_text("reminders.no_events")
        ), rows
    if action == "switch":
        event_id = cmd["event"]
        item = dict(
            channel="private" if cmd["channel"] == "group" else "group",
            send_at=cmd["send_at"],
            group=cmd["roster_name"],
            audience="group" if cmd["group"] else "everyone",
        )
    else:
        event_id, version = map(int, args)
        require(
            any(e["id"] == event_id and e["version"] == version for e in events),
            copy_text("errors.reminder_event"),
        )
        item = dict(channel="private", audience="everyone")
    entry = next(i for i, e in enumerate(events, 1) if e["id"] == event_id)
    plan = build(
        data, local, "draft_notice", [dict(item, entry=entry, action="remind")]
    )
    return await conversation.remember(
        tx, actor, ctx, "/remind", (plan["preview"], plan), menu=True
    )


async def handle(tx, actor, msg, text):
    if msg["callback"] and text.startswith("rem:"):
        _, action, *args = text.split(":")
    elif not msg["callback"] and text == "/remind":
        action, args = "events", []
    else:
        return
    require(allowed(actor, "manage"), copy_text("errors.reminder_access"))
    if action in ("events", "pick", "switch", "back"):
        return await manual(tx, actor, action, args)
    if action == "history":
        return await history(tx)
    config = await reminders.settings(tx)
    if action in ("mode", "audience"):
        value, version = args
        require(version == str(config["version"]), copy_text("errors.preferences"))
        require(
            value in (modes() if action == "mode" else audiences()),
            copy_text("errors.preferences"),
        )
        require(
            value != "group" or config["connected"],
            copy_text("errors.link_first"),
        )
        await tx.run(
            f"UPDATE reminder_settings SET {action}=?,version=version+1", value
        )
        await tx.audit(actor, f"reminder_{action}_{value}", 1)
        config = await reminders.settings(tx)
        action = "settings"
    if action == "settings":
        return preferences(config)
    return await group_menu(tx, actor, action, args, config)
