"""Queue and revalidate private reminders and team announcements."""

import asyncio
import json
import logging
from datetime import datetime

from . import announcements
from .core import now, require
from .drafts import event_name, when
from .history import local_time, timestamp
from .personalities import copy_text


async def settings(tx):
    return await tx.one("SELECT * FROM reminder_settings WHERE id=1")


async def recipients(tx, event, audience, roster=None, player=None):
    rows = await tx.rows(
        """SELECT p.id,p.tg,r.answer FROM players p
           LEFT JOIN rsvps r ON r.event=? AND r.player=p.id
           WHERE p.tg>0 AND (? IS NULL OR p.id=?) AND (p.role IN ('admin','member') OR
             (p.role='guest' AND EXISTS (
               SELECT 1 FROM invites WHERE player=p.id AND event=? AND revoked=0)))
           AND (? IS NULL OR EXISTS (
             SELECT 1 FROM memberships WHERE player=p.id AND group_id=?))""",
        event,
        player,
        player,
        event,
        roster,
        roster,
    )
    return {
        row["id"]: row["tg"]
        for row in rows
        if audience == "all"
        or (audience == "unanswered" and not row["answer"])
        or (audience == "attending" and row["answer"] in ("yes", "limited"))
    }


def notice_buttons(event):
    return [[(copy_text("reminders.view"), f"notice:{event}")]]


async def enqueue(
    tx,
    config,
    event,
    kind,
    due,
    mode,
    audience,
    targets,
    *,
    actor=None,
    roster=None,
    roster_name=None,
    message=None,
):
    private = mode in ("private", "both")
    group = mode in ("group", "both")
    destination = []
    if private:
        destination.append("Private")
    if group:
        destination.append(config["title"] or "Group unlinked")
    status = None
    if group:
        status = "queued" if config["connected"] else "unavailable"
    result = await tx.run(
        """INSERT INTO reminder_runs(event,start,kind,actor,due,mode,destination,total,group_status)
           VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING""",
        event.get("id"),
        event.get("start"),
        kind,
        actor,
        due,
        mode,
        " + ".join(destination),
        len(targets) if private else 0,
        status,
    )
    if not result.rowcount:
        return
    guard = dict(
        run=result.lastrowid,
        event=event.get("id"),
        start=event.get("start"),
        kind=kind,
        admin=actor,
        audience=audience,
        group=roster,
        roster_name=roster_name,
        generation=config["generation"],
    )
    if kind == "announcement":
        guard["message"] = message
    jobs = []
    if group and config["connected"]:
        notice = dict(guard, channel="group")
        if kind in ("remind", "notify"):
            notice["targets"] = list(targets)
        jobs.append((config["chat"], dict(notice=notice, callback=None, buttons=[])))
    if private:
        for player, tg in targets.items():
            jobs.append(
                (
                    tg,
                    dict(
                        notice=dict(guard, channel="private", player=player),
                        callback=None,
                        buttons=[]
                        if kind == "announcement"
                        else notice_buttons(event["id"]),
                    ),
                )
            )
    for tg, body in jobs:
        await tx.run(
            "INSERT INTO deliveries(tg,body,due) VALUES(?,?,?)",
            tg,
            json.dumps(body),
            due,
        )

    return result.lastrowid


async def queue_announcement(tx, player, data, cmd):
    # Confirmation has verified the entire roster and linked group snapshot.
    run = await enqueue(
        tx,
        await settings(tx),
        {},
        "announcement",
        now(),
        "both" if cmd["group"] else "private",
        "all",
        announcements.targets(data),
        actor=player["id"],
        message=announcements.signed_text(data, cmd["text"]),
    )
    await tx.audit(player, "announcement", run)


async def queue_notice(tx, player, data, cmd, event):
    due = now()
    if cmd["send_at"]:
        require(
            cmd["send_at"] > local_time(tx),
            copy_text("errors.past"),
        )
        due = timestamp(tx, cmd["send_at"])
    config = await settings(tx)
    if cmd["channel"] == "group":
        require(
            config["connected"] and config["generation"] == cmd["generation"],
            copy_text("errors.group_changed"),
        )
    approved = set(cmd["targets"])
    targets = {
        p["id"]: p["telegram_id"]
        for p in data["players"]
        if p["id"] in approved and p["telegram_id"] > 0
    }
    audience = "unanswered" if cmd["kind"] == "remind" else "attending"
    await enqueue(
        tx,
        config,
        event,
        cmd["kind"],
        due,
        cmd["channel"],
        audience,
        targets,
        actor=player["id"],
        roster=cmd["group"],
        roster_name=cmd["roster_name"],
    )
    await tx.audit(player, cmd["kind"], event["id"])


async def schedule_due(db):
    async with db.transaction() as tx:
        config = await settings(tx)
        if config["mode"] == "off":
            return
        current = now()
        deadline = current - current % 60
        start = datetime.fromtimestamp(deadline + 86400, tx.cfg.zone).strftime(
            "%Y-%m-%dT%H:%M"
        )
        event = await tx.one(
            "SELECT * FROM events WHERE start=? AND cancelled=0 AND scheduled_at<=?",
            start,
            deadline,
        )
        if not event or timestamp(tx, start) != deadline + 86400:
            return
        targets = await recipients(tx, event["id"], config["audience"])
        run = await enqueue(
            tx,
            config,
            event,
            "auto",
            deadline,
            config["mode"],
            config["audience"],
            targets,
        )
    if run is not None:
        logging.getLogger(__name__).debug(
            "Reminder schedule queued: eligible_recipients=%d", len(targets)
        )


async def scheduler(db):
    while True:
        try:
            await schedule_due(db)
        except Exception:
            logging.getLogger(__name__).error("Reminder scheduling failed")
        await asyncio.sleep(15)


async def render(tx, tg, notice):
    """Rebuild the message at each attempt, dropping invalid destinations."""
    group = notice["channel"] == "group"
    if group:
        config = await settings(tx)
        if (
            not config["connected"]
            or config["chat"] != tg
            or config["generation"] != notice["generation"]
        ):
            return
    if notice["admin"] and not await tx.one(
        "SELECT id FROM players WHERE id=? AND role='admin'", notice["admin"]
    ):
        return
    kind = notice["kind"]
    if kind == "announcement":
        if group or await tx.one(
            """SELECT id FROM players WHERE id=? AND tg=? AND tg>0
               AND role IN ('admin','member','guest')""",
            notice["player"],
            tg,
        ):
            return notice["message"]
        return
    if kind == "test":
        return copy_text("reminders.test_message")
    event = await tx.one(
        "SELECT * FROM events WHERE id=? AND start=? AND cancelled=0 AND start>?",
        notice["event"],
        notice["start"],
        local_time(tx),
    )
    if not event:
        return
    if not group or kind != "auto":
        eligible = await recipients(
            tx, event["id"], notice["audience"], notice["group"], notice.get("player")
        )
        if group:
            if not any(player in eligible for player in notice["targets"]):
                return
        elif tg <= 0 or eligible.get(notice["player"]) != tg:
            return

    title = event_name(event)
    if kind == "remind":
        text = copy_text("reminders.request", title=title)
        if group:
            text = copy_text("reminders.group_request", title=title)
    elif kind == "notify":
        text = copy_text("reminders.update", title=title)
    else:
        text = copy_text("reminders.automatic", title=title)
    if group and notice["roster_name"]:
        text = copy_text(
            "reminders.audience", roster_name=notice["roster_name"], text=text
        )
    text += copy_text("reminders.venue", location=event["location"])
    if event["end"]:
        text += copy_text("reminders.ends") + when(event["end"])
    if event["description"]:
        text += "\n\n" + event["description"]
    if not group:
        text += (
            copy_text("reminders.reply", button=copy_text("reminders.view"))
            if kind == "remind"
            else copy_text("reminders.options", button=copy_text("reminders.view"))
        )
    elif kind == "remind":
        text += copy_text("reminders.open")
    return text


async def outcome(tx, notice, status):
    if notice["channel"] == "group":
        await tx.run(
            "UPDATE reminder_runs SET group_status=? WHERE id=?", status, notice["run"]
        )
    else:
        assert status in ("sent", "skipped", "failed")
        await tx.run(
            f"UPDATE reminder_runs SET {status}={status}+1 WHERE id=?", notice["run"]
        )
