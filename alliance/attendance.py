from datetime import datetime
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter, model_validator

from .core import allowed, require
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


class Event(Command):
    kind: Literal["event"]
    id: Id | None = None
    version: Id | None = None
    title: Label
    start: str = Field(pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d$")
    location: Label

    @model_validator(mode="after")
    def valid(self):
        datetime.strptime(self.start, "%Y-%m-%dT%H:%M")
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
    require(not event["cancelled"], "Session cancelled", 409)
    if isinstance(c, Reply):
        old = await tx.one(
            "SELECT version FROM rsvps WHERE event=? AND player=?", eid, p["id"]
        )
        current(old or {"version": 0}, c.version)
    return event


async def apply(tx, p, c):
    if not isinstance(c, (Reply, Event, Cancel)):
        return await roster_action(tx, p, c)
    await check_event(tx, p, c)
    if isinstance(c, Reply):
        eid = c.event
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
    elif c.id:
        eid = c.id
        await tx.run(
            "UPDATE events SET title=?,start=?,location=?,version=version+1 WHERE id=?",
            c.title,
            c.start,
            c.location,
            eid,
        )
    else:
        eid = (
            await tx.run(
                "INSERT INTO events(title,start,location) VALUES(?,?,?)",
                c.title,
                c.start,
                c.location,
            )
        ).lastrowid
    await tx.audit(p, c.kind, eid)
    return {"event": eid}


async def snapshot(tx, p):
    require(allowed(p, "reply"))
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
    if team:
        data["settings"] = await tx.one(
            "SELECT grouping,version FROM settings WHERE id=1"
        )
        data["events"] = await tx.rows("SELECT * FROM events ORDER BY start")
        data["groups"] = await tx.rows("SELECT * FROM groups ORDER BY name")
        players = await tx.rows(
            """SELECT id,name,role,gender,active,version,CASE WHEN ? THEN tg END AS telegram_id FROM players WHERE ?
            OR role IN ('member','admin') OR (role='guest' AND EXISTS
            (SELECT 1 FROM invites WHERE player=players.id AND revoked=0)) ORDER BY name""",
            admin,
            admin,
        )
        by_id = {row["id"]: row for row in players}
        for row in players:
            row.update(groups=[], events=[])
        for m in await tx.rows("SELECT * FROM memberships"):
            if m["player"] in by_id:
                by_id[m["player"]]["groups"].append(m["group_id"])
        for i in await tx.rows("SELECT id,event,player FROM invites WHERE revoked=0"):
            if i["player"] in by_id:
                by_id[i["player"]]["events"].append(i["event"])
            if admin:
                data["invites"].append(i)
        data["players"] = players
        data[
            "replies"
        ] = await tx.rows("""SELECT r.* FROM rsvps r JOIN players p ON p.id=r.player
            WHERE p.role IN ('admin','member') OR (p.role='guest' AND EXISTS
            (SELECT 1 FROM invites i WHERE i.event=r.event AND i.player=r.player AND revoked=0))""")
    else:
        data["events"] = await tx.rows(
            """SELECT e.* FROM events e JOIN invites i ON i.event=e.id
            WHERE i.player=? AND revoked=0 ORDER BY start""",
            p["id"],
        )
        for e in data["events"]:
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
    return data
