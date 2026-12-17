import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.types import ForceReply, Update
from conftest import act, create, login, state

from alliance.chat import deliver_one, extract, process_one


@pytest.mark.parametrize(
    ("error", "fallback"),
    [
        ("Bad Request: message to edit not found", True),
        ("Bad Request: message is not modified", False),
    ],
)
async def test_menu_edit_handles_deleted_and_already_updated_messages(
    api, error, fallback
):
    await login(api, 11)
    async with api.db.transaction() as tx:
        await tx.run(
            "INSERT INTO updates(payload) VALUES(?)",
            json.dumps(
                dict(
                    tg=11,
                    name="Owner",
                    text="category",
                    callback="cb",
                    menu_message=100,
                )
            ),
        )
    assert await process_one(api.db)
    bot = AsyncMock()
    bot.edit_message_text.side_effect = TelegramBadRequest(method=None, message=error)
    assert await deliver_one(api.db, bot)
    assert bot.edit_message_text.await_args.kwargs["message_id"] == 100
    assert bool(bot.send_message.await_count) == fallback
    assert not await deliver_one(api.db, bot)


async def test_newer_edit_waits_for_retry_on_the_same_message(api):
    await login(api, 11)
    async with api.db.transaction() as tx:
        for text in ("category", "category:Training"):
            await tx.run(
                "INSERT INTO updates(payload) VALUES(?)",
                json.dumps(
                    dict(
                        tg=11, name="Owner", text=text, callback="cb", menu_message=100
                    )
                ),
            )
    assert await process_one(api.db)
    assert await process_one(api.db)
    bot = AsyncMock()
    bot.edit_message_text.side_effect = [
        TelegramNetworkError(method=None, message="Network unavailable"),
        None,
        None,
    ]
    assert await deliver_one(api.db, bot)
    # Make the retry ineligible without relying on how fast the test runs.
    async with api.db.transaction() as tx:
        await tx.run("UPDATE deliveries SET due=due+3600 WHERE attempts=1")
    assert not await deliver_one(api.db, bot)
    async with api.db.transaction() as tx:
        await tx.run("UPDATE deliveries SET due=0 WHERE attempts=1")
    assert await deliver_one(api.db, bot)
    assert await deliver_one(api.db, bot)
    assert bot.edit_message_text.await_args.kwargs["text"].startswith("Training events")
    bot.send_message.assert_not_awaited()


async def test_manual_chat(api, monkeypatch):
    model = AsyncMock(return_value={"content": "Hello!"})
    monkeypatch.setattr("alliance.hybrid.complete", model)
    owner = await login(api, 11)
    eid = await create(api, owner)
    scrim = await act(
        api,
        owner,
        "event",
        title="Friendly",
        event_type="Scrim",
        start="2030-01-01T11:00",
        location="Park",
    )
    scrim_id = scrim.json()["event"]

    async def send(text, callback=False, reply=None):
        msg = dict(tg=11, name="Owner", text=text, callback="cb" if callback else None)
        if reply:
            private_chat = {"id": 11, "type": "private"}
            update = Update.model_validate(
                dict(
                    update_id=1,
                    message={
                        "message_id": 200,
                        "date": 0,
                        "chat": private_chat,
                        "from": {"id": 11, "first_name": "Owner", "is_bot": False},
                        "text": text,
                        "reply_to_message": {
                            "message_id": 100,
                            "date": 0,
                            "chat": private_chat,
                            "from": {"id": 99, "first_name": "Alliance", "is_bot": True},
                            "text": reply["text"],
                        },
                    },
                )
            )
            msg = extract(update, bot_id=99)
        async with api.db.transaction() as tx:
            await tx.run(
                "INSERT INTO updates(payload) VALUES(?)",
                json.dumps(msg),
            )
        assert await process_one(api.db)
        async with api.db.transaction() as tx:
            row = await tx.one("SELECT body FROM deliveries ORDER BY id DESC LIMIT 1")
            return json.loads(row["body"])

    assert (await send("hello"))["text"] == "Hello!"
    assert model.await_args.args[1][-1] == {"role": "user", "content": "hello"}
    assert not (await state(api, owner)).json()["replies"]
    picker = await send("/events")
    assert picker["text"] == "Choose an event category."
    categories = dict(button for row in picker["buttons"] for button in row)
    assert list(categories) == ["Training", "Scrim", "Tournament", "Cohesion", "All"]
    empty = await send(categories["Tournament"], callback=True)
    assert "There are no events" in empty["text"]
    assert (await send(empty["buttons"][0][0][1], callback=True))["buttons"] == picker[
        "buttons"
    ]
    all_events = await send(categories["All"], callback=True)
    assert [row[0][1] for row in all_events["buttons"][:-1]] == [
        f"show:{eid}",
        f"show:{scrim_id}",
    ]
    assert all_events["buttons"][0][0][0] == "Tuesday 1 Jan 10am · Training"
    training = await send(categories["Training"], callback=True)
    show = f"show:{eid}"
    assert [row[0][1] for row in training["buttons"][:-1]] == [show]
    detail = await send(show, callback=True)
    assert detail["text"].startswith("Tuesday 1 Jan 10am · Training · Park\n\n")
    assert "0 attending" in detail["text"]
    limited = detail["buttons"][0][1][1]
    prompt = await send(limited, callback=True)
    assert "Reply to this message with a remark" in prompt["text"]
    assert not (await state(api, owner)).json()["replies"]
    bot = AsyncMock()
    bot.send_message.return_value = SimpleNamespace(message_id=100)
    while await deliver_one(api.db, bot):
        pass
    assert isinstance(bot.send_message.await_args.kwargs["reply_markup"], ForceReply)
    assert "1 to 240 characters" in (await send(" " * 3, reply=prompt))["text"]
    assert not (await state(api, owner)).json()["replies"]
    saved = await send("  Light drills only  ", reply=prompt)
    assert saved["text"].startswith(
        "Your RSVP for Training on Tuesday 1 Jan 10am is set to Limited (0.5).\n\n"
    )
    assert saved["buttons"][-1] == [["Back to events", "category"]]
    assert "details have changed" in (await send(limited, callback=True))["text"]
    assert "out of date" in (await send("Second reply", reply=prompt))["text"]
    rsvp = (await state(api, owner)).json()["replies"][0]
    assert (rsvp["version"], rsvp["remark"]) == (1, "Light drills only")
    detail = await send(show, callback=True)
    assert "1 attending (1 limited)" in detail["text"]
    assert "Player 11 (Light drills only)" in detail["text"]
    clear = detail["buttons"][0][3][1]
    assert (await send(clear, callback=True))["text"].startswith(
        "I’ve cleared your RSVP for Training on Tuesday 1 Jan 10am.\n\n"
    )
    assert (await state(api, owner)).json()["replies"][0]["answer"] == ""

    detail = await send(show, callback=True)
    yes, limited, *_ = [button[1] for button in detail["buttons"][0]]
    prompt = await send(limited, callback=True)
    while await deliver_one(api.db, bot):
        pass
    assert (await send("/cancel"))["text"] == "Limited RSVP cancelled."
    assert "out of date" in (await send("Light drills", reply=prompt))["text"]

    prompt = await send(limited, callback=True)
    while await deliver_one(api.db, bot):
        pass
    await send(yes, callback=True)
    assert "details have changed" in (await send("Late reply", reply=prompt))["text"]
    assert (await state(api, owner)).json()["replies"][0]["answer"] == "yes"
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
    assert detail["text"].startswith(
        "Tuesday 1 Jan 10am · Training · Park\n\n1 attending\nPlayer 11"
    )
    assert "Unanswered (" not in detail["text"]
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
    await queue("category:Training")
    assert (
        await act(
            api,
            owner,
            "event",
            id=eid,
            version=1,
            title="Training",
            start="2030-01-01T15:00",
            end="2030-01-01T16:30",
            location="Field",
        )
    ).is_success
    text, rows = await deliver()
    assert text.startswith("Here are the latest event details.\n\nTuesday 1 Jan 3pm – 4:30pm")
    assert "Field" in text
    assert rows[0][0].callback_data == f"vote:{eid}:2:0:yes"
    _, rows = await deliver()
    assert rows[0][0].text == "Tuesday 1 Jan 3pm · Training"
    assert rows[-1][0].text == "Change category"

    for hour in range(16, 22):
        await create(api, owner, hour)
    await queue("category:Training")
    _, rows = await deliver()
    later = next(button for button in rows[-2] if button.text == "Later")
    await queue(later.callback_data)
    assert (
        await act(
            api,
            owner,
            "event",
            title="Friendly",
            event_type="Scrim",
            start="2030-01-01T22:00",
            location="Park",
        )
    ).is_success
    text, rows = await deliver()
    assert text.startswith("Training events")
    assert [row[0].text for row in rows] == [
        "Tuesday 1 Jan 9pm · Training",
        "Earlier",
        "Change category",
    ]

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
    assert [button.text for button in rows[0]] == ["Back to events"]
