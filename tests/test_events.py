import json
from unittest.mock import AsyncMock

from conftest import act, create, login, state

from alliance import history
from alliance.chat import attendance_summary, deliver_one, process_one


async def test_typed_event_reschedule(api):
    owner = await login(api, 11)
    fields = dict(
        title="Weekend Cup",
        event_type="Tournament",
        location="Park",
        start="2037-02-14T09:00",
        end="2037-02-15T17:00",
    )
    for invalid in [
        dict(event_type="Practice"),
        dict(end=fields["start"]),
        dict(end="2037-02-13T17:00"),
        dict(end="2037-02-31T09:00"),
    ]:
        assert (await act(api, owner, "event", **(fields | invalid))).status_code == 422
    eid = (await act(api, owner, "event", **fields)).json()["event"]
    assert (
        await act(
            api,
            owner,
            "reply",
            event=eid,
            event_version=1,
            version=0,
            answer="limited",
            arrival="10:00",
            departure="14:00",
            remark="Bibs",
        )
    ).is_success
    before = (await state(api, owner)).json()
    assert before["events"][0]["end"] == fields["end"]
    assert "Tournament" in attendance_summary(before, before["events"][0])
    fields.update(id=eid, version=1, title="Cup", start="2037-03-14T09:00", end=None)
    assert (await act(api, owner, "event", **fields)).is_success
    after = (await state(api, owner)).json()
    assert after["replies"] == before["replies"]
    assert after["events"][0]["event_type"] == "Tournament"
    assert after["events"][0]["end"] is None


async def test_guest_reentry_and_cancellation(api):
    owner, guest = await login(api, 11), await login(api, 22)
    eid = await create(api, owner)

    async def join():
        res = (await act(api, owner, "invite", event=eid, version=1)).json()
        assert (await act(api, guest, "redeem", code=res["code"])).is_success
        return res["invite"]

    invite = await join()
    assert (
        await act(
            api,
            guest,
            "reply",
            event=eid,
            event_version=1,
            version=0,
            answer="yes",
            arrival="11:00",
            departure="13:00",
            remark="Bibs",
        )
    ).is_success
    assert (await act(api, owner, "revoke", id=invite)).is_success
    await join()
    reply = (await state(api, guest)).json()["replies"][0]
    assert not any(reply[k] for k in ("answer", "arrival", "departure", "remark"))
    assert reply["version"] > 1
    assert (
        await act(
            api, guest, "reply", event=eid, event_version=1, version=1, answer="yes"
        )
    ).status_code == 409
    async with api.db.transaction() as tx:
        await tx.run(
            "INSERT INTO updates(payload) VALUES(?)",
            json.dumps(dict(tg=22, name="Guest", text=f"show:{eid}", callback="cb")),
        )
    assert await process_one(api.db)
    assert (await act(api, owner, "cancel", event=eid, version=1)).is_success
    bot = AsyncMock()
    assert await deliver_one(api.db, bot)
    bot.send_message.assert_not_awaited()
    data = (await state(api, guest)).json()
    assert data["events"] == data["replies"] == []
    assert (await state(api, owner)).json()["events"][0]["cancelled"]


async def test_event_time_roster_survives_later_changes(api, monkeypatch):
    owner, member, guest, later = [await login(api, i) for i in (11, 22, 33, 44)]
    assert (await act(api, owner, "group", name="Juniors")).is_success
    player = dict(
        id=2,
        version=1,
        name="Alex",
        gender="Unspecified",
        role="member",
        active=False,
        groups=[1],
    )
    assert (await act(api, owner, "player", **player)).is_success
    eid = await create(api, owner)
    second = await create(api, owner, 12)
    invite = (await act(api, owner, "invite", event=eid, version=1)).json()
    assert (await act(api, guest, "redeem", code=invite["code"])).is_success
    assert (
        await act(
            api, member, "reply", event=eid, version=0, event_version=1, answer="yes"
        )
    ).is_success
    data = (await state(api, owner)).json()
    assert "1 attending (0 limited), 0 unavailable, 2 unanswered" in attendance_summary(
        data, data["events"][0]
    )
    monkeypatch.setattr(history, "local_time", lambda tx: "2030-01-01T10:00")
    # No snapshot between the start and the first membership change.
    assert (await act(api, owner, "remove_group", id=1, name="Juniors")).is_success
    player.update(version=3, role="suspended", groups=[])
    assert (await act(api, owner, "player", **player)).is_success
    view = (await state(api, guest)).json()
    assert view["events"][0]["attendees"] == ["Alex"]
    assert "history" not in view["events"][0] and not view["players"]
    assert (await act(api, owner, "revoke", id=invite["invite"])).is_success
    player.update(id=4, version=1, role="member", name="New")
    assert (await act(api, owner, "player", **player)).is_success
    data = (await state(api, later)).json()
    past, future = data["events"]
    assert future["id"] == second and "history" not in future
    roster = past["history"]
    assert not roster["estimated"]
    assert roster["groups"] == [dict(id=1, name="Juniors")]
    assert {p["id"]: p["groups"] for p in roster["players"]} == {1: [], 2: [1], 3: []}
    assert "telegram_id" not in json.dumps(roster)
    assert "1 attending (0 limited), 0 unavailable, 2 unanswered" in attendance_summary(
        data, past
    )
    assert "0 attending (0 limited), 0 unavailable, 2 unanswered" in attendance_summary(
        data, future
    )
    assert (await state(api, guest)).json()["events"] == []


def test_upgrade_existing_calendar(tmp_path, monkeypatch):
    import sqlite3

    from alembic import command
    from alembic.config import Config

    db = tmp_path / "old.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db}")
    cfg = Config("alembic.ini")
    command.upgrade(cfg, "003")
    with sqlite3.connect(db) as conn:
        conn.execute(
            "INSERT INTO players(id,tg,name,role) VALUES(1,11,'Owner','admin')"
        )
        conn.execute(
            "INSERT INTO events VALUES(1,'Sunday Scrimmage','2001-01-01T10:00','Park',0,3)"
        )
        conn.execute(
            "INSERT INTO events VALUES(2,'Open training','2099-01-01T10:00','Park',0,1)"
        )
        conn.execute("INSERT INTO rsvps VALUES(1,1,'yes','','','Bibs',2)")
    command.upgrade(cfg, "head")
    with sqlite3.connect(db) as conn:
        assert conn.execute(
            "SELECT event_type,end,version FROM events ORDER BY id"
        ).fetchall() == [("Scrim", None, 3), ("Training", None, 1)]
        assert conn.execute("SELECT event,estimated FROM event_rosters").fetchall() == [
            (1, 1)
        ]
        assert conn.execute("SELECT answer,remark,version FROM rsvps").fetchall() == [
            ("yes", "Bibs", 2)
        ]
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    command.downgrade(cfg, "003")
    command.upgrade(cfg, "head")
