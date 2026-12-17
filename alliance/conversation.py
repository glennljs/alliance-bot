"""Short-lived private conversations. All database work happens outside model calls."""

import json
import secrets
from datetime import datetime

from .attendance import apply, parse, snapshot
from .core import allowed, digest, now, require
from .drafts import (
    DISCARDED,
    RSVP_LABELS,
    event_name,
    membership_scope,
    rsvp_changes,
    when,
)
from .history import local_time

TTL = 900
STALE_DRAFT = "This draft has expired or been replaced. Send your request again and I’ll prepare a fresh one."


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


async def remember(tx, p, context, question, response):
    text, pending = response
    # Clarifications can retain a draft for correction without authorising it.
    token = secrets.token_urlsafe(16) if pending and not pending.get("paused") else None
    history = context["history"] + [
        dict(role="user", content=question),
        dict(role="assistant", content=text),
    ]
    context = dict(
        snapshot=context["snapshot"], history=history[-6:], pending=pending, token=token
    )
    expires = now() + TTL
    await tx.run(
        "INSERT OR REPLACE INTO recent(player,context,expires) VALUES(?,?,?)",
        p["id"],
        json.dumps(context),
        expires,
    )
    buttons = []
    if token:
        buttons = [[("Confirm", f"confirm:{token}"), ("Discard", f"discard:{token}")]]
    return (
        text,
        buttons,
        dict(
            hybrid=context["snapshot"],
            expires=expires,
            token=token,
        ),
    )


async def queue_notice(tx, p, data, cmd, event):
    from .chat import access_stamp

    remind = cmd["kind"] == "remind"
    guard = dict(
        event=cmd["event"],
        admin=p["id"],
        version=cmd["version"],
        group=cmd["group"],
        remind=remind,
    )
    due = now()
    if cmd["send_at"]:
        require(
            cmd["send_at"] > local_time(tx),
            "That send time has passed. Ask me to schedule it for a new time.",
        )
        due = int(
            datetime.fromisoformat(cmd["send_at"])
            .replace(tzinfo=tx.cfg.zone)
            .timestamp()
        )
    text = (
        f"Quick reminder to RSVP for {event_name(event)}."
        if remind
        else f"Here are the latest details for {event_name(event)}."
    )
    text += f"\nVenue: {event['location']}"
    if event["end"]:
        text += "\nEnds " + when(event["end"])
    text += "\nTap View event to " + ("reply." if remind else "see the RSVP options.")
    by_id = {person["id"]: person for person in data["players"]}
    for target in cmd["targets"]:
        tg = by_id[target]["telegram_id"]
        body = dict(
            text=text,
            buttons=[[("View event", f"notice:{event['id']}")]],
            callback=None,
            notice=guard,
            access=await access_stamp(tx, tg),
        )
        await tx.run(
            "INSERT INTO deliveries(tg,body,due) VALUES(?,?,?)",
            tg,
            json.dumps(body),
            due,
        )
    await tx.audit(p, cmd["kind"], event["id"])


def rsvp_receipt(event, answer):
    if not answer:
        return f"I’ve cleared your RSVP for {event_name(event)}."
    return f"Your RSVP for {event_name(event)} is set to {RSVP_LABELS[answer]}."


def confirmation(data, events, actions):
    cmd = actions[0]
    kind = cmd["kind"]
    count = len(actions)
    if kind == "reply":
        if count > 1:
            return f"I’ve saved your RSVPs for {count} events."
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
            return f"Your RSVP for {event_name(event)} is already {current}."
        receipt = rsvp_receipt(event, cmd["answer"])
        details = [line for line in changes if not line.startswith("RSVP · ")]
        return "\n".join([receipt, *details]) if cmd["answer"] else receipt
    if kind in ("event", "cancel", "restore"):
        verb = {"cancel": "Cancelled", "restore": "Restored"}.get(kind)
        if kind == "event":
            verb = "Updated" if cmd["id"] else "Added"
        if count > 1:
            return f"{verb} {count} events."
        event = cmd if kind == "event" else events[cmd["event"]]
        return f"{verb} {event_name(event)}."
    if kind == "group":
        return f"I’ve created the {cmd['name']} group."
    if kind == "player":
        player = next(p for p in data["players"] if p["id"] == cmd["id"])
        if player["role"] != cmd["role"]:
            return f"{player['name']} is now a team member."
        before, after = set(player["groups"]), set(cmd["groups"])
        added = after - before
        group_id = next(iter(added or (before - after)))
        group = next(g["name"] for g in data["groups"] if g["id"] == group_id)
        if count > 1:
            return (
                f"Added {count} players to {group}."
                if added
                else f"Removed {count} players from {group}."
            )
        if added:
            return f"{player['name']} is now in {group}."
        return f"Removed {player['name']} from {group}."
    if kind == "revoke":
        invite = next(i for i in data["invites"] if i["id"] == cmd["id"])
        name = next(p["name"] for p in data["players"] if p["id"] == invite["player"])
        return f"I’ve revoked {name}’s invitation to {event_name(events[invite['event']])}."
    if kind in ("remind", "notify"):
        description = "RSVP reminder" if kind == "remind" else "event update"
        recipients = len(cmd["targets"])
        people = "person" if recipients == 1 else "people"
        if cmd["send_at"]:
            return (
                f"I’ve scheduled the {description} for {when(cmd['send_at'])}. "
                f"It’s queued for {recipients} {people}."
            )
        return f"The {description} is queued for {recipients} {people}."
    return "I’ve saved your changes."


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
                "That event has already started. Which upcoming event should I use?",
            )
        if kind == "event":
            require(cmd["start"] > local_time(tx), "Choose a future time.")
        if kind == "restore":
            change = await tx.run(
                "UPDATE events SET cancelled=0, version=version+1 WHERE id=? AND version=? AND cancelled=1",
                eid,
                cmd["version"],
            )
            require(change.rowcount, STALE_DRAFT)
            await tx.audit(p, kind, eid)
        elif kind in ("remind", "notify"):
            await queue_notice(tx, p, data, cmd, events[eid])
        else:
            value = await apply(tx, p, parse(cmd))
            if kind == "invite":
                invitation = (
                    f"I’ve created a guest invitation for {event_name(events[eid])}. "
                    f"Send this command privately to your guest:\n/join {value['code']}"
                )
    return invitation or confirmation(data, events, actions)


async def decide(tx, p, text):
    action, token = text.split(":", 1)
    data = await snapshot(tx, p)
    ctx = await state(tx, p, data)
    require(
        ctx.get("pending") and ctx.get("token") == token,
        STALE_DRAFT,
    )
    if action == "confirm":
        result = await commit(tx, p, data, ctx["pending"]["actions"])
    else:
        require(action == "discard")
        result = DISCARDED
    await tx.run("DELETE FROM recent WHERE player=?", p["id"])
    return result, []
