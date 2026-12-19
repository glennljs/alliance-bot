import asyncio
from datetime import datetime

from conftest import act, create, login, state

from alliance import attendance, history


async def test_change_window(api, monkeypatch):
    owner = await login(api, 11)
    event = await create(api, owner)
    start = int(datetime(2030, 1, 1, 10, tzinfo=api.db.cfg.zone).timestamp())
    monkeypatch.setattr(attendance, "now", lambda: start - seconds)
    for version, (seconds, answer, extra) in enumerate(
        [
            (86401, "yes", {}),
            (86400, "no", {}),
            (3600, "yes", {}),
            (3500, "yes", {"arrival": "10:30", "remark": "Late"}),
            (60, "limited", {"remark": "Light training"}),
            (60, "", {}),
            (1, "no", {}),
            (0, "yes", {}),
            (-1, "no", {}),
        ]
    ):
        result = await act(
            api,
            owner,
            "reply",
            event=event,
            event_version=1,
            version=version,
            answer=answer,
            **extra,
        )
        assert result.is_success
    await api.db.engine.dispose()
    monkeypatch.setattr(history, "local_time", lambda tx: "2030-01-01T10:01")
    data = (await state(api, owner)).json()
    assert data["replies"][0]["version"] == 9
    changes = data["events"][0]["attendance_changes"]
    assert [
        (c["previous_answer"], c["answer"], c["seconds_before"]) for c in changes
    ] == [
        ("", "no", 1),
        ("limited", "", 60),
        ("yes", "limited", 60),
        ("no", "yes", 3600),
        ("yes", "no", 86400),
    ]
    assert changes[0]["changed_at"] == start - 1


async def test_private_changes_and_reschedule(api, monkeypatch):
    owner = await login(api, 11)
    start = int(datetime(2030, 1, 1, 10, tzinfo=api.db.cfg.zone).timestamp())
    monkeypatch.setattr(attendance, "now", lambda: start - 600)
    event = await create(api, owner)
    member = await login(api, 22)
    async with api.db.transaction() as tx:
        await tx.run("UPDATE players SET role='member' WHERE tg=22")
    invite = await act(api, owner, "invite", event=event, version=1)
    guest = await login(api, 33)
    assert (await act(api, guest, "redeem", code=invite.json()["code"])).is_success
    results = await asyncio.gather(
        *(
            act(
                api,
                guest,
                "reply",
                event=event,
                event_version=1,
                version=0,
                answer="yes",
            )
            for _ in range(2)
        )
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    for user in [guest, member]:
        view = (await state(api, user)).json()
        assert view["events"] and "attendance_changes" not in view["events"][0]
    changes = (await state(api, owner)).json()["events"][0]["attendance_changes"]
    assert (
        len(changes) == 1
        and changes[0]["player"] == (await state(api, guest)).json()["me"]
    )
    for version, hour in enumerate([11, 10], 1):
        assert (
            await act(
                api,
                owner,
                "event",
                id=event,
                version=version,
                title="Training",
                location="Park",
                start=f"2030-01-01T{hour}:00",
            )
        ).is_success
    view = (await state(api, owner)).json()
    assert "attendance_changes" not in view["events"][0]
    assert view["replies"][0]["answer"] == "yes"
    assert (
        await act(
            api, guest, "reply", event=event, event_version=3, version=1, answer="no"
        )
    ).is_success
    changes = (await state(api, owner)).json()["events"][0]["attendance_changes"]
    assert len(changes) == 1 and changes[0]["previous_answer"] == "yes"
