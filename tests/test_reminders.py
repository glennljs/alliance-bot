import asyncio
import json
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram.exceptions import TelegramForbiddenError, TelegramRetryAfter
from conftest import create, login

from alliance import hybrid, reminders
from alliance.chat import deliver_one, process_one
from alliance.core import now


@pytest.fixture
async def team(api, monkeypatch):
    owner = await login(api, 11)
    event = await create(api, owner)
    async with api.db.transaction() as tx:
        for tg, role, answer in [
            (22, "member", "yes"),
            (33, "member", "limited"),
            (44, "member", "no"),
            (55, "member", ""),
            (66, "guest", "yes"),
            (77, "suspended", "yes"),
            (-1, "member", "yes"),
            (88, "pending", "yes"),
        ]:
            player = (
                await tx.run(
                    "INSERT INTO players(tg,name,role,active) VALUES(?,?,?,0)",
                    tg,
                    f"Player {tg}",
                    role,
                )
            ).lastrowid
            await tx.run(
                "INSERT INTO rsvps VALUES(?,?,?,'','','PRIVATE',1)",
                event,
                player,
                answer,
            )
            if role == "guest":
                await tx.run(
                    "INSERT INTO invites(event,player,digest) VALUES(?,?,'test')",
                    event,
                    player,
                )
        await tx.run("UPDATE reminder_settings SET chat=-1000,title='Team',connected=1")
        await tx.run(
            "UPDATE events SET description='Bring bibs',end='2030-01-01T11:00'"
        )
    deadline = int(datetime(2029, 12, 31, 10, tzinfo=api.db.cfg.zone).timestamp())
    monkeypatch.setattr(reminders, "now", lambda: deadline)
    monkeypatch.setattr("alliance.chat.now", lambda: deadline)
    monkeypatch.setattr("alliance.conversation.now", lambda: deadline)
    return deadline


@pytest.fixture
def bot():
    mock = AsyncMock()
    mock.get_me.return_value = SimpleNamespace(username="AllianceBot", id=123456)
    mock.get_chat.return_value = SimpleNamespace(
        id=-2000, type="supergroup", title="New team", permissions=None
    )
    mock.get_chat_member.return_value = SimpleNamespace(status="member")
    mock.send_message.return_value = SimpleNamespace(message_id=123)
    return mock


async def drain(api, bot):
    while await deliver_one(api.db, bot):
        pass
    return [(c.args[0], c.args[1]) for c in bot.send_message.await_args_list]


@pytest.fixture
def send(api, bot):
    async def submit(text, tg=11, callback=False, chat=None):
        sender = dict(id=tg, first_name="Admin", is_bot=False)
        message = {
            "from": sender,
            "message_id": 1,
            "date": now(),
            "text": text,
            "chat": chat or dict(id=tg, type="private"),
        }
        async with api.db.transaction() as tx:
            seq = (await tx.one("SELECT coalesce(max(id),0)+1 AS seq FROM updates"))[
                "seq"
            ]
        update = dict(update_id=seq)
        if callback:
            update["callback_query"] = {
                "id": "cb",
                "from": sender,
                "chat_instance": "abc",
                "message": message,
                "data": text,
            }
        else:
            update["message"] = message
        res = await api.post(
            "/telegram/webhook",
            json=update,
            headers={
                "X-Telegram-Bot-Api-Secret-Token": api.db.cfg.telegram_webhook_secret
            },
        )
        assert res.is_success
        if not await process_one(api.db, bot):
            return
        async with api.db.transaction() as tx:
            row = await tx.one(
                "SELECT body FROM deliveries WHERE tg=? ORDER BY id DESC LIMIT 1", tg
            )
            if row:
                return json.loads(row["body"])

    return submit


def button(msg, label):
    return next(v for row in msg["buttons"] for t, v in row if label in t)


async def test_manual_private(team, api, bot, send):
    assert "Only team admins" in (await send("/remind", 22))["text"]
    menu = await send("/remind")
    preview = await send(button(menu, "Training"), callback=True)
    assert "2 people" in preview["text"] and "private messages" in preview["text"]
    await drain(api, bot)
    bot.reset_mock()
    confirm = button(preview, "Confirm")
    assert "queued for 2" in (await send(confirm, callback=True))["text"]
    assert "expired" in (await send(confirm, callback=True))["text"]
    async with api.db.transaction() as tx:
        await tx.run("UPDATE rsvps SET answer='yes' WHERE answer=''")
    calls = await drain(api, bot)
    assert [tg for tg, text in calls if "Quick reminder" in text] == [11]
    history = await send("rem:history", callback=True)
    assert "1 sent, 0 failed, 1 skipped" in history["text"]


async def test_group_switch_and_notification(team, api, bot, send, monkeypatch):
    menu = await send("/remind")
    preview = await send(button(menu, "Training"), callback=True)
    group = await send(button(preview, "Change to group"), callback=True)
    assert "Post once to Team" in group["text"]
    await send(button(group, "Confirm"), callback=True)
    calls = await drain(api, bot)
    posts = [text for tg, text in calls if tg == -1000]
    assert len(posts) == 1 and "RSVP" in posts[0] and "Player" not in posts[0]
    assert "PRIVATE" not in posts[0]
    args = dict(items=[dict(action="notify", entry=1, audience="everyone")])
    fn = dict(name="draft_notice", arguments=json.dumps(args))
    monkeypatch.setattr(
        hybrid, "complete", AsyncMock(return_value=dict(tool_calls=[dict(function=fn)]))
    )
    preview = await send("Notify attendees of the new details")
    assert "Post once to Team" in preview["text"]
    await send(button(preview, "Confirm"), callback=True)
    bot.reset_mock()
    calls = await drain(api, bot)
    assert [tg for tg, text in calls if "latest details" in text] == [-1000]


@pytest.mark.parametrize(
    "mode,audience,expected",
    [
        ("both", "attending", [-1000, 22, 33, 66]),
        ("private", "all", [11, 22, 33, 44, 55, 66]),
        ("group", "attending", [-1000]),
        ("off", "attending", []),
    ],
)
async def test_dispatch_once_and_refresh(team, api, bot, mode, audience, expected):
    async with api.db.transaction() as tx:
        await tx.run("UPDATE reminder_settings SET mode=?,audience=?", mode, audience)
    await asyncio.gather(reminders.schedule_due(api.db), reminders.schedule_due(api.db))
    async with api.db.transaction() as tx:
        await tx.run("UPDATE events SET version=version+1,location='New park'")
    calls = await drain(api, bot)
    assert sorted(tg for tg, text in calls) == expected
    for tg, text in calls:
        assert "New park" in text and "Bring bibs" in text and "11am" in text
        assert "PRIVATE" not in text and "Player" not in text
    await reminders.schedule_due(api.db)
    assert not await deliver_one(api.db, bot)


async def test_zero_attendees_and_missed_window(team, api, bot, monkeypatch):
    async with api.db.transaction() as tx:
        await tx.run("UPDATE rsvps SET answer='no'")
    for instant in [team - 1, team + 60]:
        monkeypatch.setattr(reminders, "now", lambda: instant)
        await reminders.schedule_due(api.db)
        assert not await deliver_one(api.db, bot)
    monkeypatch.setattr(reminders, "now", lambda: team + 59)
    await reminders.schedule_due(api.db)
    assert [tg for tg, _ in await drain(api, bot)] == [-1000]


async def test_late_creation_and_reschedule(team, api, bot, monkeypatch):
    async with api.db.transaction() as tx:
        await tx.run("UPDATE events SET scheduled_at=?", team + 1)
    await reminders.schedule_due(api.db)
    assert not await deliver_one(api.db, bot)
    async with api.db.transaction() as tx:
        await tx.run("UPDATE events SET end=NULL,start='2030-01-01T11:00'")
    monkeypatch.setattr(reminders, "now", lambda: team + 3600)
    monkeypatch.setattr("alliance.chat.now", lambda: team + 3600)
    await reminders.schedule_due(api.db)
    assert len(await drain(api, bot)) == 4


@pytest.mark.parametrize(
    "change,expected",
    [
        ("UPDATE events SET cancelled=1", []),
        ("UPDATE events SET end=NULL,start='2030-01-02T10:00'", []),
        ("UPDATE invites SET revoked=1", [-1000, 22, 33]),
        ("UPDATE rsvps SET answer='no'", [-1000]),
        ("UPDATE reminder_settings SET chat=-5555,generation=2", [22, 33, 66]),
    ],
)
async def test_revalidation(team, api, bot, change, expected):
    await reminders.schedule_due(api.db)
    async with api.db.transaction() as tx:
        await tx.run(change)
    assert sorted(tg for tg, _ in await drain(api, bot)) == expected


async def test_group_failure_and_rate_limit(team, api, bot, monkeypatch):
    await reminders.schedule_due(api.db)
    bot.send_message.side_effect = [
        TelegramForbiddenError(method=None, message="forbidden"),
        TelegramRetryAfter(method=None, message="wait", retry_after=10),
        SimpleNamespace(message_id=1),
        SimpleNamespace(message_id=2),
    ]
    await drain(api, bot)
    async with api.db.transaction() as tx:
        assert not (await reminders.settings(tx))["connected"]
        assert (await tx.one("SELECT due FROM deliveries"))["due"] == team + 10
    bot.send_message.side_effect = None
    monkeypatch.setattr("alliance.chat.now", lambda: team + 11)
    assert await deliver_one(api.db, bot)
    async with api.db.transaction() as tx:
        run = await tx.one("SELECT * FROM reminder_runs")
        assert run["group_status"] == "failed" and run["sent"] == 3


async def test_group_link_settings_and_unlink(team, api, bot, send):
    menu = await send("rem:group", callback=True)
    await send(button(menu, "Replace group"), callback=True)
    calls = await drain(api, bot)
    command = calls[-1][1].splitlines()[-1]
    assert command.startswith("/link@AllianceBot ")
    group = dict(id=-2000, type="supergroup", title="New team")
    assert await send("hello", chat=group) is None
    assert await send(command, 22, chat=group) is None
    proposal = await send(command, chat=group)
    assert "New team" in proposal["text"]
    saved = await send(button(proposal, "Confirm group"), callback=True)
    assert "Connected" in saved["text"]
    settings = await send("rem:settings", callback=True)
    updated = await send(button(settings, "All eligible"), callback=True)
    assert "All eligible" in updated["text"]
    menu = await send("rem:group", callback=True)
    preview = await send(button(menu, "Test message"), callback=True)
    await send(button(preview, "Confirm"), callback=True)
    assert any(
        tg == -2000 and "test announcement" in text
        for tg, text in await drain(api, bot)
    )
    menu = await send("rem:group", callback=True)
    preview = await send(button(menu, "Unlink group"), callback=True)
    await send(button(preview, "Confirm"), callback=True)
    await reminders.schedule_due(api.db)
    async with api.db.transaction() as tx:
        assert (await reminders.settings(tx))["chat"] is None
        assert (await tx.one("SELECT total FROM reminder_runs WHERE kind='auto'"))[
            "total"
        ] == 6


async def test_legacy_private_notice_and_synthetic_account(team, api, bot):
    from alliance.chat import access_stamp

    async with api.db.transaction() as tx:
        for tg in (22, -1):
            body = dict(
                text="Previously scheduled event update",
                callback=None,
                buttons=[[("View event", "notice:1")]],
                access=await access_stamp(tx, tg),
                notice=dict(event=1, version=1, group=None, admin=1, remind=False),
            )
            await tx.run(
                "INSERT INTO deliveries(tg,body) VALUES(?,?)", tg, json.dumps(body)
            )
    assert await drain(api, bot) == [(22, "Previously scheduled event update")]


async def test_manual_discard_and_unlinked_group(team, api, send, bot):
    async with api.db.transaction() as tx:
        await tx.run("UPDATE reminder_settings SET chat=NULL,title=NULL,connected=0")
    menu = await send("/remind")
    preview = await send(button(menu, "Training"), callback=True)
    error = await send(button(preview, "Change to group"), callback=True)
    assert "link an announcement group" in error["text"]
    await send(button(preview, "Discard"), callback=True)
    await send(button(preview, "Confirm"), callback=True)
    assert all(tg == 11 for tg, _ in await drain(api, bot))
    async with api.db.transaction() as tx:
        assert not await tx.one("SELECT id FROM reminder_runs")
    bot.reset_mock()
    await reminders.schedule_due(api.db)
    assert sorted(tg for tg, _ in await drain(api, bot)) == [22, 33, 66]


async def test_bot_removed_from_linked_group(team, api, bot):
    await reminders.schedule_due(api.db)
    user = dict(id=123456, first_name="Bot", is_bot=True)
    change = {
        "chat": dict(id=-1000, type="group", title="Team"),
        "from": dict(id=11, first_name="Admin", is_bot=False),
        "date": now(),
        "old_chat_member": dict(status="member", user=user),
        "new_chat_member": dict(status="left", user=user),
    }
    response = await api.post(
        "/telegram/webhook",
        json=dict(update_id=1, my_chat_member=change),
        headers={"X-Telegram-Bot-Api-Secret-Token": api.db.cfg.telegram_webhook_secret},
    )
    assert response.is_success
    assert await process_one(api.db, bot)
    assert sorted(tg for tg, _ in await drain(api, bot)) == [22, 33, 66]
    async with api.db.transaction() as tx:
        assert not (await reminders.settings(tx))["connected"]
        assert (await tx.one("SELECT group_status FROM reminder_runs"))[
            "group_status"
        ] == "skipped"


async def test_delivery_resolves_latest_private_personality(
    team, api, bot, synthetic_voice
):
    await reminders.schedule_due(api.db)
    async with api.db.transaction() as tx:
        await tx.run(
            "INSERT INTO player_preferences SELECT id, 'test' FROM players WHERE tg IN (11,22)"
        )
    calls = dict(await drain(api, bot))
    assert calls[22].startswith("Test reminder") and "Tap Test view" in calls[22]
    assert calls[33].startswith("Event reminder")
    assert calls[-1000].startswith("Event reminder")
    for call in bot.send_message.await_args_list:
        if call.args[0] == 22:
            button = call.kwargs["reply_markup"].inline_keyboard[0][0]
            assert button.text == "Test view" and button.callback_data.startswith(
                "notice:"
            )
