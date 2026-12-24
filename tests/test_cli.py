import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from alliance import api, cli


@pytest.mark.parametrize("action", ["setup", "commands"])
async def test_telegram_commands(cfg, monkeypatch, action):
    bot = AsyncMock()
    bot.__aenter__.return_value = bot
    bot.get_webhook_info.return_value = SimpleNamespace(
        url=cfg.public_base_url + "/telegram/webhook",
        pending_update_count=0,
        last_error_date=None,
    )
    monkeypatch.setattr(cli, "Settings", lambda: cfg)
    monkeypatch.setattr(cli, "Bot", lambda token: bot)

    await cli.telegram(action)

    bot.set_my_commands.assert_awaited_once()
    commands = bot.set_my_commands.await_args.kwargs["commands"]
    assert [item.command for item in commands] == [
        "start",
        "events",
        "settings",
        "personality",
        "register",
        "join",
        "admin",
        "announcement",
        "cancel",
    ]
    assert bot.set_webhook.await_count == (action == "setup")
    assert bot.set_chat_menu_button.await_count == (action == "setup")
    bot.delete_webhook.assert_not_awaited()


@pytest.mark.parametrize("failure", [False, True])
async def test_worker_startup_syncs_menu(cfg, monkeypatch, capsys, failure):
    bot = AsyncMock()
    if failure:
        bot.set_my_commands.side_effect = TimeoutError("private request URL")
    monkeypatch.setattr(api, "Bot", lambda token: bot)
    monkeypatch.setattr(api, "scheduler", AsyncMock())
    monkeypatch.setattr(api, "worker", AsyncMock())
    app = api.create_app(cfg)
    async with app.router.lifespan_context(app):
        await asyncio.sleep(0)
        bot.set_my_commands.assert_awaited_once()
        commands = bot.set_my_commands.await_args.kwargs["commands"]
        assert "announcement" in [item.command for item in commands]
        bot.set_webhook.assert_not_awaited()
        bot.set_chat_menu_button.assert_not_awaited()
        output = capsys.readouterr().err
        assert ("command menu sync failed" in output) == failure
        assert "private request URL" not in output
    bot.session.close.assert_awaited_once()


async def test_no_menu_sync_without_workers(cfg, monkeypatch):
    factory = AsyncMock()
    monkeypatch.setattr(api, "Bot", factory)
    app = api.create_app(cfg, workers=False)
    async with app.router.lifespan_context(app):
        factory.assert_not_called()
