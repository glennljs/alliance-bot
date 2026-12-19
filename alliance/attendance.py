import json
from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, TypeAdapter, model_validator

from .core import allowed, now, require
from .history import attach_history, freeze_due, local_time, timestamp
from .roster import (
    Command,
    Group,
    Grouping,
    Id,
    Invite,
    Label,
    Redeem,
    RemoveGroup,
    Revoke,
    SavePlayer,
    current,
    invited,
    roster_action,
)

Clock = Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$|^$")]


class Reply(Command):
    kind: Literal["reply"]
    event: Id
    event_version: Id
    version: int = Field(ge=0, lt=2**53)
    answer: Literal["yes", "no", "limited", ""]
    arrival: Clock = ""
    departure: Clock = ""
    remark: str = Field(default="", max_length=240)

    @model_validator(mode="after")
    def times(self):
        if self.arrival and self.departure and self.arrival >= self.departure:
            raise ValueError("Departure must follow arrival")
        if self.answer not in ("yes", "limited") and (self.arrival or self.departure):
            raise ValueError("Times need attendance")
        if not self.answer and self.remark:
            raise ValueError("Choose an answer")
        return self


LocalDateTime = Annotated[str, Field(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d$")]
EventType = Literal["Training", "Scrim", "Tournament", "Cohesion"]
EventDescription = Annotated[
    str, StringConstraints(strip_whitespace=True, max_length=500)
]


class Event(Command):
    kind: Literal["event"]
    id: Id | None = None
    version: Id | None = None
    title: Label
    event_type: EventType = "Training"
    start: LocalDateTime
    end: LocalDateTime | None = None
    location: Label
    description: EventDescription = ""

    @model_validator(mode="after")
    def valid(self):
        datetime.strptime(self.start, "%Y-%m-%dT%H:%M")
        if self.end is not None:
            datetime.strptime(self.end, "%Y-%m-%dT%H:%M")
            if self.end <= self.start:
                raise ValueError("End must follow start")
        if bool(self.id) != bool(self.version):
            raise ValueError("Missing revision")
        return self


class Cancel(Command):
    kind: Literal["cancel"]
    event: Id
    version: Id


Action = Annotated[
    Reply
    | Event
    | Cancel
    | SavePlayer
    | Grouping
    | Group
    | RemoveGroup
    | Invite
    | Revoke
    | Redeem,
    Field(discriminator="kind"),
]
parse = TypeAdapter(Action).validate_python


async def check_event(tx, p, c):
    require(allowed(p, "reply" if isinstance(c, Reply) else "manage"))
    if isinstance(c, Event) and not c.id:
        return
    eid = c.id if isinstance(c, Event) else c.event
    require(allowed(p, "team") or await invited(tx, p, eid))
    event = await tx.one("SELECT * FROM events WHERE id=?", eid)
    current(event, c.event_version if isinstance(c, Reply) else c.version)
    require(not event["cancelled"], "Event cancelled", 409)
    if isinstance(c, Reply):
        old = await tx.one(
            "SELECT version,answer FROM rsvps WHERE event=? AND player=?", eid, p["id"]
        )
        current(old or {"version": 0}, c.version)
        event["previous_answer"] = old["answer"] if old else ""
    return event


async def apply(tx, p, c):
    if not isinstance(c, (Reply, Event, Cancel)):
        return await roster_action(tx, p, c)
    previous = await check_event(tx, p, c)
    if isinstance(c, Reply):
        eid = c.event
        before = previous["previous_answer"]
        kickoff = timestamp(tx, previous["start"])
        changed_at = now()
        if before != c.answer and kickoff - 86400 <= changed_at < kickoff:
            await tx.run(
                """INSERT INTO attendance_changes
                   (event,player,previous_answer,answer,changed_at,kickoff)
                   VALUES(?,?,?,?,?,?)""",
                eid,
                p["id"],
                before,
                c.answer,
                changed_at,
                kickoff,
            )
        await tx.run(
            """INSERT INTO rsvps VALUES(?,?,?,?,?,?,?)
            ON CONFLICT(event,player) DO UPDATE SET answer=excluded.answer,arrival=excluded.arrival,
            departure=excluded.departure,remark=excluded.remark,version=excluded.version""",
            eid,
            p["id"],
            c.answer,
            c.arrival,
            c.departure,
            c.remark.strip(),
            c.version + 1,
        )
    elif isinstance(c, Cancel):
        eid = c.event
        await tx.run("UPDATE events SET cancelled=1,version=version+1 WHERE id=?", eid)
    else:
        if c.id:
            eid = c.id
            # Older clients can omit fields such as type, end and description.
            event_type = (
                c.event_type
                if "event_type" in c.model_fields_set
                else previous["event_type"]
            )
            description = (
                c.description
                if "description" in c.model_fields_set
                else previous["description"]
            )
            end = c.end
            if "end" not in c.model_fields_set and previous["end"]:
                duration = datetime.fromisoformat(
                    previous["end"]
                ) - datetime.fromisoformat(previous["start"])
                end = (datetime.fromisoformat(c.start) + duration).isoformat(
                    timespec="minutes"
                )
            await tx.run(
                """UPDATE events SET title=?,start=?,location=?,event_type=?,end=?,
                   description=?,version=version+1 WHERE id=?""",
                c.title,
                c.start,
                c.location,
                event_type,
                end,
                description,
                eid,
            )
        else:
            eid = (
                await tx.run(
                    """INSERT INTO events(title,start,location,event_type,end,description)
                       VALUES(?,?,?,?,?,?)""",
                    c.title,
                    c.start,
                    c.location,
                    c.event_type,
                    c.end,
                    c.description,
                )
            ).lastrowid
        if not c.id or previous["start"] != c.start:
            if c.id:
                await tx.run(
                    "UPDATE attendance_changes SET archived=1 WHERE event=? AND archived=0",
                    eid,
                )
            await tx.run("UPDATE events SET scheduled_at=? WHERE id=?", now(), eid)
            await tx.run("DELETE FROM event_rosters WHERE event=?", eid)
            if c.start <= local_time(tx):
                await tx.run("INSERT INTO event_rosters VALUES(?,NULL,1)", eid)
    await tx.audit(p, c.kind, eid)
    return {"event": eid}


def event_players(data, event):
    if "history" in event:
        return event["history"]["players"]
    return [
        p
        for p in data["players"]
        if p["role"] in ("admin", "member")
        or (p["role"] == "guest" and event["id"] in p["events"])
    ]


async def snapshot(tx, p):
    require(allowed(p, "reply"))
    await freeze_due(tx)
    team = allowed(p, "team")
    admin = allowed(p, "manage")
    data = dict(
        me=p["id"],
        role=p["role"],
        owner=p["tg"] == tx.cfg.owner_telegram_id,
        timezone=tx.cfg.timezone,
        events=[],
        players=[],
        groups=[],
        replies=[],
        invites=[],
    )
    if admin:
        data["announcement"] = await tx.one(
            "SELECT title,connected,generation FROM reminder_settings WHERE id=1"
        )
    if team:
        data["settings"] = await tx.one(
            "SELECT grouping,version FROM settings WHERE id=1"
        )
        data["events"] = await tx.rows("SELECT * FROM events ORDER BY start")
        data["groups"] = await tx.rows("SELECT * FROM groups ORDER BY name")
        players = await tx.rows(
            """SELECT id,name,role,gender,aliases,active,version,CASE WHEN ? THEN tg END AS telegram_id FROM players WHERE ?
            OR role IN ('member','admin') OR (role='guest' AND EXISTS
            (SELECT 1 FROM invites WHERE player=players.id AND revoked=0)) ORDER BY name""",
            admin,
            admin,
        )
        by_id = {row["id"]: row for row in players}
        for row in players:
            aliases = json.loads(row.pop("aliases"))
            row.update(groups=[], events=[])
            if row["role"] in ("member", "admin") or (
                admin and row["role"] == "suspended"
            ):
                row["aliases"] = aliases
        for registration in await tx.rows(
            "SELECT player,name,gender FROM registrations WHERE status='submitted'"
        ):
            row = by_id.get(registration["player"])
            if not row:
                continue
            if admin and row["role"] in ("pending", "guest"):
                row.update(name=registration["name"], registration_status="submitted")
                if registration["gender"]:
                    row["gender"] = registration["gender"]
        for m in await tx.rows("SELECT * FROM memberships"):
            if m["player"] in by_id:
                by_id[m["player"]]["groups"].append(m["group_id"])
        for i in await tx.rows("SELECT id,event,player FROM invites WHERE revoked=0"):
            if i["player"] in by_id:
                by_id[i["player"]]["events"].append(i["event"])
            if admin:
                data["invites"].append(i)
        data["players"] = players
        await attach_history(tx, data["events"])
        eligible = {
            e["id"]: {player["id"] for player in event_players(data, e)}
            for e in data["events"]
        }
        data["replies"] = [
            r
            for r in await tx.rows("SELECT * FROM rsvps")
            if r["player"] == p["id"] or r["player"] in eligible[r["event"]]
        ]
    else:
        data["events"] = await tx.rows(
            """SELECT e.* FROM events e JOIN invites i ON i.event=e.id
            WHERE i.player=? AND revoked=0 AND e.cancelled=0 ORDER BY start""",
            p["id"],
        )
        for e in data["events"]:
            # Reuse the historical population without exposing the roster to guests.
            recorded = await tx.one(
                "SELECT roster FROM event_rosters WHERE event=?", e["id"]
            )
            if recorded:
                attending = {
                    r["player"]
                    for r in await tx.rows(
                        "SELECT player FROM rsvps WHERE event=? AND answer IN ('yes','limited')",
                        e["id"],
                    )
                }
                e["attendees"] = [
                    person["name"]
                    for person in json.loads(recorded["roster"])["players"]
                    if person["id"] in attending
                ]
            else:
                e["attendees"] = [
                    r["name"]
                    for r in await tx.rows(
                        """SELECT p.name FROM rsvps r JOIN players p ON r.player=p.id
                    WHERE event=? AND answer IN ('yes','limited') AND (p.role IN ('admin','member') OR
                    (p.role='guest' AND EXISTS(SELECT 1 FROM invites i WHERE i.event=r.event AND i.player=p.id AND revoked=0))) ORDER BY name""",
                        e["id"],
                    )
                ]
            reply = await tx.one(
                "SELECT * FROM rsvps WHERE player=? AND event=?", p["id"], e["id"]
            )
            if reply:
                data["replies"].append(reply)
    if admin:
        events = {e["id"]: e for e in data["events"]}
        for change in await tx.rows(
            """SELECT id,event,player,previous_answer,answer,changed_at,
                      kickoff-changed_at AS seconds_before
               FROM attendance_changes WHERE archived=0
               ORDER BY event,changed_at DESC,id DESC"""
        ):
            event = events[change.pop("event")]
            event.setdefault("attendance_changes", []).append(change)
    return data
