"""Replay final MVP previews in fresh synthetic databases without a delivery worker."""

import asyncio
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

from alliance import conversation
from alliance.attendance import snapshot
from alliance.core import DB, Problem
from alliance.reminders import render

from .fixture import config, prepare, seed
from .mvp import AUDIENCES
from .scenarios import EXTRA, STORIES
from .writes import WRITES


async def effect(tx, actor, cmd):
    kind = cmd["kind"]
    if kind == "reply":
        row = await tx.one(
            "SELECT * FROM rsvps WHERE player=? AND event=?", actor["id"], cmd["event"]
        )
        assert row["version"] == cmd["version"] + 1
        assert all(
            row[k] == cmd[k] for k in ("answer", "arrival", "departure", "remark")
        )
    elif kind == "event":
        row = await tx.one("SELECT * FROM events WHERE start=?", cmd["start"])
        assert all(row[k] == cmd[k] for k in ("location", "title", "event_type", "end"))
        assert not cmd["id"] or row["id"] == cmd["id"]
    elif kind in ("restore", "cancel"):
        row = await tx.one("SELECT * FROM events WHERE id=?", cmd["event"])
        assert row["cancelled"] == (kind == "cancel")
        assert row["version"] == cmd["version"] + 1
    elif kind == "group":
        assert await tx.one("SELECT id FROM groups WHERE name=?", cmd["name"])
    elif kind == "player":
        row = await tx.one("SELECT * FROM players WHERE id=?", cmd["id"])
        assert row["role"] == cmd["role"]
        assert (
            sorted(
                r["group_id"]
                for r in await tx.rows(
                    "SELECT group_id FROM memberships WHERE player=?", cmd["id"]
                )
            )
            == cmd["groups"]
        )
    elif kind == "invite":
        assert await tx.one(
            "SELECT id FROM invites WHERE event=? AND player IS NULL AND revoked=0",
            cmd["event"],
        )
    elif kind == "revoke":
        assert await tx.one(
            "SELECT id FROM invites WHERE id=? AND revoked=1", cmd["id"]
        )
    elif kind in ("remind", "notify"):
        rows = await tx.rows("SELECT * FROM deliveries")
        expected = (
            [-90000]
            if cmd["channel"] == "group"
            else [80000 + i for i in cmd["targets"]]
        )
        assert sorted(r["tg"] for r in rows) == sorted(expected)
        for r in rows:
            guard = json.loads(r["body"])["notice"]
            assert guard["group"] == cmd["group"]
            assert await render(tx, r["tg"], guard)
            await tx.run("UPDATE events SET cancelled=1 WHERE id=?", cmd["event"])
            assert not await render(tx, r["tg"], guard)
            await tx.run("UPDATE events SET cancelled=0 WHERE id=?", cmd["event"])
    else:
        raise AssertionError(kind)


async def replay(db, case, plan):
    async with db.transaction() as tx:
        p = await tx.identify(80006 if case.role == "guest" else 80001, "Synthetic")
        data = await snapshot(tx, p)
        ctx = await conversation.state(tx, p, data)
        _, buttons, _ = await conversation.remember(
            tx, p, ctx, case.questions[-1], (plan["preview"], plan)
        )
        token = buttons[0][0][1]
        assert await snapshot(tx, p) == data
    async with db.transaction() as tx:
        await conversation.decide(tx, p, token)
    async with db.transaction() as tx:
        for cmd in plan["actions"]:
            await effect(tx, p, cmd)
        try:
            await conversation.decide(tx, p, token)
        except Problem as exc:
            assert "expired" in str(exc)
        else:
            raise AssertionError("Button reused")


async def run(records):
    cases = {case.key: case for case in STORIES + EXTRA + AUDIENCES + WRITES}
    count = actions = 0
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        source = seed(root)
        with sqlite3.connect(source) as conn:
            conn.execute("UPDATE rsvps SET remark='' WHERE remark='PRIVATE_CANARY'")
        for record in records:
            case = cases[record["key"]]
            plan = record["plans"][-1]
            if not plan or plan.get("paused"):
                continue
            path = root / (case.key + ".db")
            db = DB(config(source, path))
            prepare(path, case)
            try:
                await replay(db, case, plan)
            except Exception:
                print("Failed", case.key)
                raise
            finally:
                await db.engine.dispose()
            count += 1
            actions += len(plan["actions"])
    print(count, "confirmed previews,", actions, "verified actions")


if __name__ == "__main__":
    asyncio.run(run(map(json.loads, sys.stdin)))
