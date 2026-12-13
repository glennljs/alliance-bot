"""Local Playwright fixture. Keep synthetic credentials separate from development."""

import os
import socket
import tempfile

import uvicorn
from alembic import command
from alembic.config import Config

from alliance.api import create_app
from alliance.cli import seed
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
        openrouter_api_key="",
        openrouter_model="",
    )
    seed(cfg)
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(
        uvicorn.Config(create_app(cfg, workers=False), log_level="error")
    )
    print("PORT", sock.getsockname()[1], flush=True)
    server.run(sockets=[sock])
