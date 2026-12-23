"""Short-lived private conversations. All database work happens outside model calls."""

import json
import secrets

from . import announcements, registration
from .attendance import apply, parse, snapshot
from .core import allowed, digest, now, require
from .drafts import (
    RSVP_LABELS,
    event_name,
    membership_scope,
    rsvp_changes,
    when,
)
from .history import local_time
from .personalities import copy_text, current_personality
from .reminders import queue_announcement, queue_notice

TTL = 900


def fingerprint(data):
    return digest(json.dumps(data, sort_keys=True, ensure_ascii=False))


def membership_current(data, pending):
    scope = (pending or {}).get("membership")
    return bool(
        scope
        and allowed(data, "manage")
        and scope
        == membership_scope(
            data, [p["id"] for p in scope["players"]], scope["group"]["id"]
        )
    )


async def stored_state(tx, p):
    row = await tx.one(
        "SELECT context FROM recent WHERE player=? AND expires>?", p["id"], now()
    )
    if row:
        context = json.loads(row["context"])
        if isinstance(context, dict):
            return context


def current_context(context, data):
    stamp = fingerprint(data)
    if context and context.get("snapshot") == stamp:
        return context
    if context and membership_current(data, context.get("pending")):
        # The reviewed membership can survive changes that make the chat history stale.
        return context | dict(history=[], snapshot=stamp)
    return dict(history=[], pending=None, snapshot=stamp)


async def state(tx, p, data):
    return current_context(await stored_state(tx, p), data)


async def begin_turn(tx, p, data):
    """Disable buttons before releasing the transaction for model I/O."""
    stored = await stored_state(tx, p)
    if stored and stored.get("token"):
        del stored["token"]
        await tx.run(
            "UPDATE recent SET context=? WHERE player=?", json.dumps(stored), p["id"]
        )
    return current_context(stored, data), stored


def response_current(data, pending, stamp):
    if pending and pending.get("membership") and not pending.get("paused"):
        return membership_current(data, pending)
    return fingerprint(data) == stamp


async def remember(tx, p, context, question, response, *, menu=False):
    text, pending = response
    # Clarifications can retain a draft for correction without authorising it.
    token = secrets.token_urlsafe(16) if pending and not pending.get("paused") else None
    # Keep a stable identifier while button tokens rotate on every revision.
    series = context.get("draft_series") if pending and not menu else None
    if token and not menu and not series:
        series = secrets.token_urlsafe(16)
    history = context["history"] + [
        dict(role="user", content=question),
        dict(role="assistant", content=text),
    ]
    revising = series is not None and series == context.get("draft_series")
    context = dict(
        snapshot=context["snapshot"],
        history=history[-6:],
        pending=pending,
        token=token,
        draft_series=series,
    )
    expires = now() + TTL
    await tx.run(
        """INSERT INTO recent(player,context,expires) VALUES(?,?,?)
           ON CONFLICT(player) DO UPDATE SET context=excluded.context,
               expires=excluded.expires,
               draft_message=CASE WHEN ? THEN recent.draft_message END""",
        p["id"],
        json.dumps(context),
        expires,
        revising,
    )
    buttons = []
    if token:
        buttons = [
            [
                (copy_text("general.confirm"), f"confirm:{token}"),
                (copy_text("drafts.discard"), f"discard:{token}"),
            ]
        ]
        cmd = pending["actions"][0]
        if cmd["kind"] == "announcement":
            buttons = announcements.buttons(cmd, pending["connected"], token)
        elif cmd["kind"] == "remind":
            label = (
                copy_text("drafts.group")
                if cmd["channel"] == "private"
                else copy_text("drafts.private")
            )
            buttons.append(
                [(copy_text("drafts.switch", label=label), f"rem:switch:{token}")]
            )
            buttons.append([(copy_text("events.back"), f"rem:back:{token}")])
    return (
        text,
        buttons,
        dict(
            hybrid=context["snapshot"],
            expires=expires,
            token=token,
            draft_series=series if token else None,
        ),
    )


def rsvp_receipt(event, answer):
    if not answer:
        return copy_text("rsvp.cleared", event=event_name(event))
    return copy_text("rsvp.saved", event=event_name(event), answer=RSVP_LABELS[answer])


def confirmation(data, events, actions):
    cmd = actions[0]
    kind = cmd["kind"]
    count = len(actions)
    if kind == "announcement":
        extra = " and the Telegram group" if cmd["group"] else ""
        return f"Announcement queued for {cmd['count']} private recipients{extra}."
    if kind == "reply":
        if count > 1:
            return copy_text("rsvp.batch", count=count)
        event = events[cmd["event"]]
        previous = next(
            (
                r
                for r in data["replies"]
                if r["event"] == event["id"] and r["player"] == data["me"]
            ),
            {},
        )
        changes = rsvp_changes(previous, cmd)
        if not changes:
            current = RSVP_LABELS[cmd["answer"]] if cmd["answer"] else "clear"
            return copy_text("rsvp.unchanged", event=event_name(event), current=current)
        # Only a simple Yes after an explicit Confirm tap can skip the full receipt.
        ack = current_personality().brief_rsvp_ack
        if (
            ack
            and cmd["answer"] == "yes"
            and not any(
                cmd.get(field) or previous.get(field)
                for field in ("arrival", "departure", "remark")
            )
        ):
            return ack
        receipt = rsvp_receipt(event, cmd["answer"])
        details = [line for line in changes if not line.startswith("RSVP · ")]
        return "\n".join([receipt, *details]) if cmd["answer"] else receipt
    if kind in ("event", "cancel", "restore"):
        verb = {
            "cancel": copy_text("events.cancel"),
            "restore": copy_text("events.restore"),
        }.get(kind)
        if kind == "event":
            verb = copy_text("events.update") if cmd["id"] else copy_text("events.add")
        if count > 1:
            return copy_text("events.batch", verb=verb, count=count)
        event = cmd if kind == "event" else events[cmd["event"]]
        return copy_text("events.receipt", verb=verb, event=event_name(event))
    if kind == "group":
        return copy_text("admin.group_created", name=cmd["name"])
    if kind == "player":
        player = next(p for p in data["players"] if p["id"] == cmd["id"])
        if player["role"] != cmd["role"]:
            return copy_text("admin.member", name=player["name"])
        before, after = set(player["groups"]), set(cmd["groups"])
        added = after - before
        group_id = next(iter(added or (before - after)))
        group = next(g["name"] for g in data["groups"] if g["id"] == group_id)
        if count > 1:
            return (
                copy_text("admin.added_many", count=count, group=group)
                if added
                else copy_text("admin.removed_many", count=count, group=group)
            )
        if added:
            return copy_text("admin.added", name=player["name"], group=group)
        return copy_text("admin.removed", name=player["name"], group=group)
    if kind == "revoke":
        invite = next(i for i in data["invites"] if i["id"] == cmd["id"])
        name = next(p["name"] for p in data["players"] if p["id"] == invite["player"])
        return copy_text(
            "admin.revoked", name=name, event=event_name(events[invite["event"]])
        )
    if kind in ("remind", "notify"):
        description = (
            copy_text("reminders.reminder")
            if kind == "remind"
            else copy_text("reminders.event_update")
        )
        if cmd["channel"] == "group":
            timing = (
                copy_text("reminders.when", time=when(cmd["send_at"]))
                if cmd["send_at"]
                else ""
            )
            return copy_text(
                "reminders.queued_group", description=description, timing=timing
            )
        recipients = len(cmd["targets"])
        people = copy_text("general.person" if recipients == 1 else "general.people")
        if cmd["send_at"]:
            return copy_text(
                "reminders.scheduled",
                description=description,
                time=when(cmd["send_at"]),
                recipients=recipients,
                people=people,
            )
        return copy_text(
            "reminders.queued_private",
            description=description,
            recipients=recipients,
            people=people,
        )
    return copy_text("drafts.saved")


async def commit(tx, p, data, actions):
    """Caller holds an immediate transaction and has verified the preview snapshot."""
    events = {e["id"]: e for e in data["events"]}
    invitation = None
    for cmd in actions:
        kind = cmd["kind"]
        require(allowed(p, "reply" if kind == "reply" else "manage"))
        eid = cmd.get("event") or (cmd.get("id") if kind == "event" else None)
        if eid:
            require(
                eid in events and events[eid]["start"] > local_time(tx),
                copy_text("errors.started"),
            )
        if kind == "event":
            require(cmd["start"] > local_time(tx), copy_text("errors.future"))
        if kind == "restore":
            change = await tx.run(
                "UPDATE events SET cancelled=0, version=version+1 WHERE id=? AND version=? AND cancelled=1",
                eid,
                cmd["version"],
            )
            require(change.rowcount, copy_text("errors.draft"))
            await tx.audit(p, kind, eid)
        elif kind == "announcement":
            await queue_announcement(tx, p, data, cmd)
        elif kind in ("remind", "notify"):
            await queue_notice(tx, p, data, cmd, events[eid])
        else:
            value = await apply(tx, p, parse(cmd))
            if kind == "invite":
                invitation = (
                    copy_text("admin.invite", event=event_name(events[eid]))
                    + f"/join {value['code']}"
                )
    return invitation or confirmation(data, events, actions)


async def decide(tx, p, text):
    action, token = text.split(":", 1)
    data = await snapshot(tx, p)
    ctx = await state(tx, p, data)
    require(
        ctx.get("pending") and ctx.get("token") == token,
        copy_text("errors.draft"),
    )
    if action in ("announce_group", "announce_edit"):
        cmd = ctx["pending"]["actions"][0]
        require(cmd["kind"] == "announcement")
        if action == "announce_edit":
            require(allowed(p, "manage"), announcements.ACCESS)
            prompt = await registration.save_flow(
                tx, p, "announcement", {"group": cmd["group"]}
            )
            # Retire the old buttons and bind this reply to the same preview snapshot.
            editing = dict(
                snapshot=ctx["snapshot"], history=[], pending=None, editing=prompt
            )
            await tx.run(
                "UPDATE recent SET context=?, expires=? WHERE player=?",
                json.dumps(editing),
                now() + TTL,
                p["id"],
            )
            return (
                announcements.EDIT_PROMPT
                + "Reply with the full replacement text or /cancel.\n\n"
                + cmd["text"],
                [],
                {"prompt": prompt},
            )
        plan = announcements.draft(data, cmd["text"], group=not cmd["group"])
        return await remember(
            tx, p, ctx, "Toggle Telegram group", (plan["preview"], plan)
        )
    if action == "confirm":
        result = await commit(tx, p, data, ctx["pending"]["actions"])
    else:
        require(action == "discard")
        result = copy_text("drafts.discarded")
    await tx.run("DELETE FROM recent WHERE player=?", p["id"])
    return result, []
