"""Short-lived private conversations. All database work happens outside model calls."""

import json
import secrets
from datetime import datetime

from .attendance import apply, parse, snapshot
from .core import allowed, digest, now, require
from .drafts import label
from .history import local_time

TTL = 900


def fingerprint(data):
    return digest(json.dumps(data, sort_keys=True, ensure_ascii=False))


async def state(tx, p, data):
    row = await tx.one(
        "SELECT context FROM recent WHERE player=? AND expires>?", p["id"], now()
    )
    if row:
        context = json.loads(row["context"])
        if isinstance(context, dict) and context.get("snapshot") == fingerprint(data):
            return context
    return dict(history=[], pending=None, snapshot=fingerprint(data))


async def begin_turn(tx, p, data):
    """Disable buttons before releasing the transaction for model I/O."""
    ctx = await state(tx, p, data)
    if ctx.get("token"):
        del ctx["token"]
        await tx.run(
            "UPDATE recent SET context=? WHERE player=?", json.dumps(ctx), p["id"]
        )
    return ctx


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
        require(cmd["send_at"] > local_time(tx), "The scheduled time has passed.")
        due = int(
            datetime.fromisoformat(cmd["send_at"])
            .replace(tzinfo=tx.cfg.zone)
            .timestamp()
        )
    text = ("Please RSVP for " if remind else "Updated event details · ") + label(event)
    if event["end"]:
        text += " until " + event["end"]
    by_id = {person["id"]: person for person in data["players"]}
    for target in cmd["targets"]:
        tg = by_id[target]["telegram_id"]
        body = dict(
            text=text,
            buttons=[[("Review", f"show:{event['id']}")]],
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


async def commit(tx, p, data, actions):
    """Caller holds an immediate transaction and has verified the preview snapshot."""
    events = {e["id"]: e for e in data["events"]}
    results = []
    for cmd in actions:
        kind = cmd["kind"]
        require(allowed(p, "reply" if kind == "reply" else "manage"))
        eid = cmd.get("event") or (cmd.get("id") if kind == "event" else None)
        if eid:
            require(
                eid in events and events[eid]["start"] > local_time(tx),
                "Event has already started.",
            )
        if kind == "event":
            require(cmd["start"] > local_time(tx), "Choose a future time.")
        if kind == "restore":
            change = await tx.run(
                "UPDATE events SET cancelled=0, version=version+1 WHERE id=? AND version=? AND cancelled=1",
                eid,
                cmd["version"],
            )
            require(change.rowcount, "Event changed.")
            await tx.audit(p, kind, eid)
        elif kind in ("remind", "notify"):
            await queue_notice(tx, p, data, cmd, events[eid])
            results.append("Queued for " + str(len(cmd["targets"])) + " recipients.")
        else:
            value = await apply(tx, p, parse(cmd))
            if kind == "invite":
                results.append(
                    "Share privately with your guest:\n/join " + value["code"]
                )
    return "\n".join(results) or f"Saved {len(actions)} change(s)."


async def decide(tx, p, text):
    action, token = text.split(":", 1)
    data = await snapshot(tx, p)
    ctx = await state(tx, p, data)
    require(
        ctx.get("pending") and ctx.get("token") == token,
        "This draft expired or changed. Please request it again.",
    )
    if action == "confirm":
        result = await commit(tx, p, data, ctx["pending"]["actions"])
    else:
        require(action == "discard")
        result = "Draft discarded. Nothing saved."
    await tx.run("DELETE FROM recent WHERE player=?", p["id"])
    return result, []
