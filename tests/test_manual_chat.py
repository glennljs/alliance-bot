import json
from unittest.mock import AsyncMock

from conftest import act, create, login, state

from alliance.chat import deliver_one, process_one


async def test_manual_chat(api, monkeypatch):
    model = AsyncMock(return_value={"content": "Hello!"})
    monkeypatch.setattr("alliance.hybrid.complete", model)
    owner = await login(api, 11)
    eid = await create(api, owner)

    async def send(text, callback=False):
        async with api.db.transaction() as tx:
            await tx.run(
                "INSERT INTO updates(payload) VALUES(?)",
                json.dumps(
                    dict(
                        tg=11,
                        name="Owner",
                        text=text,
                        callback="cb" if callback else None,
                    )
                ),
            )
        assert await process_one(api.db)
        async with api.db.transaction() as tx:
            row = await tx.one("SELECT body FROM deliveries ORDER BY id DESC LIMIT 1")
            return json.loads(row["body"])

    assert (await send("hello"))["text"] == "Hello!"
    assert model.await_args.args[1][-1] == {"role": "user", "content": "hello"}
    assert not (await state(api, owner)).json()["replies"]
    menu = await send("/events")
    show = menu["buttons"][0][0][1]
    assert show == f"show:{eid}"
    detail = await send(show, callback=True)
    assert "0 attending" in detail["text"] and "Park" in detail["text"]
    limited = detail["buttons"][0][1][1]
    assert (await send(limited, callback=True))["text"] == "Saved."
    assert (await send(limited, callback=True))["text"] != "Saved."
    assert (await state(api, owner)).json()["replies"][0]["version"] == 1
    detail = await send(show, callback=True)
    assert "1 attending (1 limited)" in detail["text"]
    assert "Player 11 (0.5)" in detail["text"]
    model.assert_awaited_once()


async def test_revocation_drops_queued_guest_details(api):
    owner, guest = await login(api, 11), await login(api, 22)
    eid = await create(api, owner)
    invite = await act(api, owner, "invite", event=eid, version=1)
    assert (await act(api, guest, "redeem", code=invite.json()["code"])).is_success
    assert (
        await act(
            api,
            owner,
            "reply",
            event=eid,
            event_version=1,
            version=0,
            answer="limited",
            remark="members only",
        )
    ).is_success
    async with api.db.transaction() as tx:
        await tx.run(
            "INSERT INTO updates(payload) VALUES(?)",
            json.dumps(dict(tg=22, name="Guest", text=f"show:{eid}", callback="cb")),
        )
    assert await process_one(api.db)
    async with api.db.transaction() as tx:
        detail = json.loads((await tx.one("SELECT body FROM deliveries"))["body"])
    assert "Player 11" in detail["text"]
    assert "members only" not in detail["text"]
    invitation = (await state(api, owner)).json()["invites"][0]
    assert (await act(api, owner, "revoke", id=invitation["id"])).is_success
    bot = AsyncMock()
    assert await deliver_one(api.db, bot)
    bot.send_message.assert_not_awaited()
    assert not await deliver_one(api.db, bot)


async def test_delivery_refreshes_session_and_menu(api):
    owner = await login(api, 11)
    eid = await create(api, owner)
    bot = AsyncMock()

    async def queue(text):
        async with api.db.transaction() as tx:
            await tx.run(
                "INSERT INTO updates(payload) VALUES(?)",
                json.dumps(
                    dict(
                        tg=11,
                        name="Owner",
                        text=text,
                        callback=None if text.startswith("/") else "cb",
                    )
                ),
            )
        assert await process_one(api.db)

    async def deliver():
        assert await deliver_one(api.db, bot)
        call = bot.send_message.await_args
        bot.reset_mock()
        markup = call.kwargs["reply_markup"]
        if markup is None:
            return call.args[1], None
        assert all(
            button.web_app is None for row in markup.inline_keyboard for button in row
        )
        return call.args[1], markup.inline_keyboard

    await queue(f"show:{eid}")
    await queue("/events")
    assert (
        await act(
            api,
            owner,
            "event",
            id=eid,
            version=1,
            title="Training",
            start="2030-01-01T15:00",
            location="Field",
        )
    ).is_success
    text, rows = await deliver()
    assert "15:00" in text and "10:00" not in text and "Field" in text
    assert rows[0][0].callback_data == f"vote:{eid}:2:0:yes"
    _, rows = await deliver()
    assert "15:00" in rows[0][0].text

    await queue(f"show:{eid}")
    assert (
        await act(
            api, owner, "reply", event=eid, event_version=2, version=0, answer="yes"
        )
    ).is_success
    text, rows = await deliver()
    assert "1 attending" in text
    assert rows[0][0].callback_data == f"vote:{eid}:2:1:yes"

    await queue(f"show:{eid}")
    assert (await act(api, owner, "cancel", event=eid, version=2)).is_success
    text, rows = await deliver()
    assert "cancelled" in text and "attending" not in text
    assert rows is None
