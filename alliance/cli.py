"""Development operations. No bot or provider contact except explicit live commands."""

import argparse
import asyncio
import os
import sqlite3
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from aiogram import Bot
from aiogram.types import MenuButtonWebApp, WebAppInfo
from cryptography.fernet import Fernet
from sqlalchemy.engine import make_url

from .assistant import infer
from .core import Settings, Storage


def path(cfg):
    return Path(make_url(cfg.sync_url).database).resolve()


def seed(cfg):
    names = "Amelia Ben Chloe Daniel Ella Farah Grace Hari Isabel Jay Kai Lena Maya Noah Olivia Priya Quentin Rae Sam Theo".split()
    first = datetime.now(cfg.zone).replace(
        day=1, hour=9, minute=0, second=0, microsecond=0
    )
    second = (first + timedelta(days=32)).replace(day=1)
    with sqlite3.connect(path(cfg)) as db:
        db.execute("BEGIN IMMEDIATE")
        if any(
            db.execute(f"select count(*) from {t}").fetchone()[0]
            for t in ("players", "events", "groups")
        ):
            raise SystemExit("Seed requires an empty migrated database")
        for i, name in enumerate(["Open", "Mixed", "Development"], 1):
            db.execute("INSERT INTO groups VALUES(?,?)", (i, name))
        for i in range(1, 81):
            name = (
                names[(i - 1) % 20] + " " + ["Tan", "Lee", "Koh", "Lim"][(i - 1) // 20]
            )
            db.execute(
                "INSERT INTO players VALUES(?,?,?,'member',?,?,1)",
                (i, -i, name, int(i <= 50), "Women" if i % 2 else "Men"),
            )
            db.execute("INSERT INTO memberships VALUES(?,?)", (i, 1 + i % 3))
        for j, day in enumerate([1, 4, 10, 17, 20, 26, 2, 9, 13, 18, 24, 27], 1):
            start = (first if j <= 6 else second).replace(
                day=day, hour=9 if j % 2 else 19
            )
            db.execute(
                "INSERT INTO events VALUES(?,?,?,?,0,1)",
                (
                    j,
                    "Training" if j % 3 else "Scrimmage",
                    start.strftime("%Y-%m-%dT%H:%M"),
                    "North field" if j % 2 else "South field",
                ),
            )
            for i in range(1, 81):
                slot = (i + j) % 10
                if slot in (8, 9):
                    continue
                answer = "yes" if slot < 5 else "limited" if slot == 5 else "no"
                db.execute(
                    "INSERT INTO rsvps VALUES(?,?,?,?,?,?,1)",
                    (
                        j,
                        i,
                        answer,
                        start.replace(minute=30).strftime("%H:%M") if slot == 1 else "",
                        "",
                        "Light drills only"
                        if slot == 5
                        else "Running late"
                        if slot == 1
                        else "",
                    ),
                )
    print("Seeded 80 synthetic players, 50 active, and 12 sessions.")


def write_new(dest, content):
    with os.fdopen(
        os.open(dest, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
    ) as stream:
        stream.write(content)


def backup(cfg, dest, key):
    cipher = Fernet(Path(key).read_bytes().strip())
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "snapshot"
        with (
            sqlite3.connect(path(cfg).as_uri() + "?mode=ro", uri=True) as source,
            sqlite3.connect(copy) as target,
        ):
            source.backup(target)
        write_new(dest, cipher.encrypt(copy.read_bytes()))


def restore(src, dest, key):
    content = Fernet(Path(key).read_bytes().strip()).decrypt(Path(src).read_bytes())
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "restore"
        copy.write_bytes(content)
        with sqlite3.connect(copy) as db:
            if (
                db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]
                or db.execute("PRAGMA foreign_key_check").fetchall()
            ):
                raise SystemExit("Invalid snapshot")
            print(
                "Restored players:",
                db.execute("SELECT count(*) FROM players").fetchone()[0],
            )
        write_new(dest, content)


async def telegram(action):
    cfg = Settings()
    async with Bot(cfg.telegram_bot_token) as bot:
        url = cfg.public_base_url + "/telegram/webhook"
        if action == "setup":
            await bot.set_webhook(
                url=url,
                secret_token=cfg.telegram_webhook_secret,
                allowed_updates=["message", "callback_query"],
                drop_pending_updates=False,
            )
            await bot.set_chat_menu_button(
                menu_button=MenuButtonWebApp(
                    text="Alliance",
                    web_app=WebAppInfo(url=cfg.public_base_url + "/app/"),
                )
            )
        else:
            await bot.delete_webhook(drop_pending_updates=False)
        info = await bot.get_webhook_info()
        if info.url != (url if action == "setup" else ""):
            raise SystemExit("Webhook URL mismatch")
        print(
            "Webhook verified. Pending:",
            info.pending_update_count,
            "Last error date:",
            info.last_error_date,
        )


async def smoke():
    cfg = Settings()
    if not cfg.openrouter_api_key or not cfg.openrouter_model:
        raise SystemExit("Configure OpenRouter first")
    intent, cost, ms = await infer(
        cfg,
        {
            "role": "member",
            "events": [
                {
                    "id": 1,
                    "title": "Synthetic practice",
                    "start": "2030-01-12T09:00",
                    "cancelled": 0,
                }
            ],
        },
        None,
        "I am 0.5 for practice on 12 January 2030",
    )
    if (
        not intent
        or intent.operation != "reply"
        or len(intent.selections) != 1
        or intent.selections[0].event != 1
        or intent.selections[0].answer != "limited"
    ):
        raise SystemExit("Unexpected provider response")
    print("Limited proposal received.", ms, "ms, cost", cost)


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ["seed", "setup", "remove", "smoke"]:
        sub.add_parser(action)
    for action in ["key", "backup", "restore"]:
        cmd = sub.add_parser(action)
        cmd.add_argument("key")
        if action != "key":
            cmd.add_argument("archive")
        if action == "restore":
            cmd.add_argument("dest")
    args = parser.parse_args()
    match args.action:
        case "seed":
            seed(Storage())
        case "key":
            write_new(args.key, Fernet.generate_key())
        case "backup":
            backup(Storage(), args.archive, args.key)
        case "restore":
            restore(args.archive, args.dest, args.key)
        case "smoke":
            asyncio.run(smoke())
        case _:
            asyncio.run(telegram(args.action))


if __name__ == "__main__":
    main()
