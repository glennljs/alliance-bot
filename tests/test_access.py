from conftest import act, create, login, signed, state, submitted_registration

from alliance.chat import process_one
from alliance.core import DB, now


async def test_identity_inbox_and_restart(api, cfg):
    for data in (
        signed(cfg, 11, -301),
        signed(cfg, 11, 90),
        signed(cfg, 11) + "&x=1",
        signed(cfg, 11) + "&user=2",
    ):
        assert (
            await api.post("/api/session", json={"initData": data})
        ).status_code == 401
    assert (await state(api, {})).status_code == 401
    url = "/telegram/webhook"
    update = {
        "update_id": 40,
        "message": {
            "message_id": 1,
            "date": now(),
            "chat": {"id": 11, "type": "private"},
            "from": {"id": 11, "first_name": "Owner", "is_bot": False},
            "text": "/start",
        },
    }
    secret = "X-Telegram-Bot-Api-Secret-Token"
    for headers in ({}, {secret: "fake"}):
        assert (await api.post(url, headers=headers, json=update)).status_code == 403
    for _ in range(2):
        assert (
            await api.post(
                url, headers={secret: cfg.telegram_webhook_secret}, json=update
            )
        ).is_success
    restarted = DB(cfg)
    assert await process_one(restarted)
    assert not await process_one(restarted)
    await restarted.engine.dispose()
    owner = await login(api, 11)
    assert (await state(api, owner)).json()["players"][0]["name"] == "Owner"
    async with api.db.transaction() as tx:
        assert len(await tx.rows("SELECT * FROM deliveries")) == 1
        assert not (await tx.one("SELECT * FROM updates"))["payload"]
        await tx.run("UPDATE sessions SET expires=0")
    assert (await state(api, owner)).status_code == 401


async def test_approval_and_versioning(api):
    owner = await login(api, 11)
    member = await login(api, 22)
    assert (await state(api, member)).status_code == 403
    assert (await act(api, member, "group", name="Open")).status_code == 403
    headers = {**owner, "Idempotency-Key": "one"}
    assert (await act(api, headers, "group", name="Open")).is_success
    assert (await act(api, headers, "group", name="Mixed")).status_code == 409
    player = dict(id=2, name="Kim", active=False, gender="Male", groups=[1])
    assert (
        await act(api, owner, "player", role="member", version=1, **player)
    ).status_code == 409
    await submitted_registration(api, 22, "Kim")
    assert (
        await act(api, owner, "player", role="member", version=1, **player)
    ).is_success
    view = (await state(api, member)).json()
    assert view["role"] == "member"
    kim = next(p for p in view["players"] if p["name"] == "Kim")
    assert not kim["active"] and kim["groups"] == [1] and not kim["telegram_id"]
    assert kim["gender"] == "Female"
    player["gender"] = kim["gender"]
    assert (
        await act(api, member, "player", role="admin", version=2, **player)
    ).status_code == 403
    eid = await create(api, owner)
    reply = dict(
        event=eid,
        event_version=1,
        answer="limited",
        version=0,
        remark="Knee",
        arrival="10:30",
    )
    assert (await act(api, owner, "reply", player=2, **reply)).status_code == 422
    assert (await act(api, member, "reply", **reply)).is_success
    assert (await act(api, member, "reply", **reply)).status_code == 409
    async with api.db.transaction() as tx:
        await tx.run(
            "INSERT INTO updates(id,payload) VALUES(1,?)",
            '{"tg":22,"name":"Kim","text":"vote:1:1:1:yes","callback":"cb"}',
        )
    await process_one(api.db)
    assert [r["answer"] for r in (await state(api, owner)).json()["replies"]] == ["yes"]
    assert (
        await act(
            api,
            owner,
            "event",
            id=eid,
            version=1,
            title="Edited",
            location="Park",
            start="2030-01-02T10:00",
        )
    ).is_success
    reply["version"] = 2
    assert (await act(api, member, "reply", **reply)).status_code == 409
    assert (await act(api, owner, "cancel", event=eid, version=2)).is_success
    reply["event_version"] = 3
    assert (await act(api, member, "reply", **reply)).status_code == 409
    assert (
        await act(api, owner, "player", role="suspended", version=2, **player)
    ).is_success
    assert (await state(api, member)).status_code == 403
    assert (await act(api, member, "reply", **reply)).status_code == 403


async def test_guest_scope(api):
    owner, guest, other = [await login(api, i) for i in (11, 22, 33)]
    a, b = await create(api, owner), await create(api, owner, 12)
    reply = dict(event=a, event_version=1, version=0, answer="yes")
    await act(api, owner, "reply", remark="private note", **reply)
    code = (await act(api, owner, "invite", event=a, version=1)).json()["code"]
    assert (await act(api, guest, "redeem", code=code)).is_success
    assert (await act(api, other, "redeem", code=code)).status_code == 409
    view = await state(api, guest)
    assert "private note" not in view.text
    assert view.json()["players"] == [] and view.json()["replies"] == []
    assert [e["attendees"] for e in view.json()["events"]] == [["Player 11"]]
    assert (await act(api, guest, "invite", event=a, version=1)).status_code == 403
    assert (await act(api, guest, "reply", **{**reply, "event": b})).status_code == 403
    assert (await act(api, guest, "reply", **reply)).is_success
    assert (await act(api, owner, "revoke", id=1)).is_success
    assert (await state(api, guest)).json()["events"] == []
    assert (await act(api, guest, "reply", **reply)).status_code == 403
    assert len((await state(api, owner)).json()["replies"]) == 1
