"""Capture a roster once, before the first read or membership change after kickoff."""

import json
from datetime import datetime


def timestamp(tx, local):
    return int(datetime.fromisoformat(local).replace(tzinfo=tx.cfg.zone).timestamp())


def local_time(tx):
    return datetime.now(tx.cfg.zone).isoformat(timespec="minutes")


async def freeze_due(tx):
    # The same write transaction protects both capture and the subsequent mutation.
    due = await tx.rows(
        """SELECT e.id FROM events e LEFT JOIN event_rosters h ON h.event=e.id
        WHERE e.start<=? AND h.roster IS NULL""",
        local_time(tx),
    )
    if not due:
        return
    groups = await tx.rows("SELECT id,name FROM groups ORDER BY name")
    players = await tx.rows(
        """SELECT id,name,gender,active,role FROM players
        WHERE role IN ('admin','member','guest') ORDER BY name"""
    )
    memberships = {p["id"]: [] for p in players}
    for m in await tx.rows("SELECT * FROM memberships"):
        if m["player"] in memberships:
            memberships[m["player"]].append(m["group_id"])
    for p in players:
        p["groups"] = memberships[p["id"]]
    for event in due:
        eid = event["id"]
        guests = {
            row["player"]
            for row in await tx.rows(
                "SELECT player FROM invites WHERE event=? AND revoked=0", eid
            )
        }
        roster = [p for p in players if p["role"] != "guest" or p["id"] in guests]
        await tx.run(
            """INSERT INTO event_rosters VALUES(?,?,0)
            ON CONFLICT(event) DO UPDATE SET roster=excluded.roster""",
            eid,
            json.dumps(dict(players=roster, groups=groups)),
        )


async def attach_history(tx, events):
    history = {
        row["event"]: row
        for row in await tx.rows("SELECT * FROM event_rosters WHERE roster IS NOT NULL")
    }
    for event in events:
        row = history.get(event["id"])
        if row:
            event["history"] = dict(
                **json.loads(row["roster"]), estimated=bool(row["estimated"])
            )
