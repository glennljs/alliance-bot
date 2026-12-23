"""Default Telegram menu shared by the running bot and management CLI."""

from aiogram.types import BotCommand

from .personalities import DEFAULT, render


async def sync_commands(bot):
    await bot.set_my_commands(
        commands=[
            BotCommand(
                command=name,
                description=render(DEFAULT, f"general.command_{name}"),
            )
            for name in (
                "start",
                "events",
                "settings",
                "personality",
                "register",
                "join",
                "admin",
                "announcement",
                "cancel",
            )
        ]
    )
