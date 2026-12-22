from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from alliance import cli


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
        "cancel",
    ]
    assert bot.set_webhook.await_count == (action == "setup")
    assert bot.set_chat_menu_button.await_count == (action == "setup")
    bot.delete_webhook.assert_not_awaited()
