"""Local Playwright fixture. Keep synthetic credentials separate from development."""

import os
import socket
import sqlite3
import tempfile
from datetime import datetime

import uvicorn
from alembic import command
from alembic.config import Config

from alliance import attendance
from alliance.api import create_app
from alliance.cli import path, seed
from alliance.core import Settings

with tempfile.TemporaryDirectory() as folder, socket.socket() as sock:
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{folder}/browser.db"
    command.upgrade(Config("alembic.ini"), "head")
    cfg = Settings(
        _env_file=None,
        telegram_bot_token="123456:offline",
        telegram_webhook_secret="x" * 32,
        owner_telegram_id=11,
        public_base_url="https://example.invalid",
    )
    seed(cfg)
    # The first event in next month's matrix is the browser test's RSVP target.
    with sqlite3.connect(path(cfg)) as db:
        start = db.execute("SELECT start FROM events WHERE id=7").fetchone()[0]
    kickoff = int(datetime.fromisoformat(start).replace(tzinfo=cfg.zone).timestamp())
    attendance.now = lambda: kickoff - 45 * 60
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(create_app(cfg, workers=False), log_level="error")
    )
    print("PORT", sock.getsockname()[1], flush=True)
    server.run(sockets=[sock])
