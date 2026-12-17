import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient

from alliance.api import create_app
from alliance.core import Settings


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path}/team.db")
    command.upgrade(Config("alembic.ini"), "head")
    return Settings(
        _env_file=None,
        telegram_bot_token="123456:offline",
        telegram_webhook_secret="x" * 32,
        owner_telegram_id=11,
        public_base_url="https://example.invalid",
    )


@pytest.fixture
async def api(cfg):
    app = create_app(cfg, workers=False)
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        client.db = app.state.db
        yield client
    await app.state.db.engine.dispose()


def signed(cfg, user, offset=0):
    values = {
        "auth_date": str(int(time.time()) + offset),
        "user": json.dumps({"id": user, "first_name": "Player " + str(user)}),
    }
    check = "\n".join(f"{key}={values[key]}" for key in sorted(values))
    secret = hmac.new(
        b"WebAppData", cfg.telegram_bot_token.encode(), hashlib.sha256
    ).digest()
    return urlencode(
        {**values, "hash": hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()}
    )


async def login(api, user):
    response = await api.post(
        "/api/session", json={"initData": signed(api.db.cfg, user)}
    )
    return {"Authorization": "Bearer " + response.json()["token"]}


async def state(api, headers):
    return await api.get("/api/state", headers=headers)


async def act(api, headers, kind, **fields):
    return await api.post(
        "/api/actions", headers=headers, json={"kind": kind, **fields}
    )


async def submitted_registration(api, telegram_id, name):
    async with api.db.transaction() as tx:
        await tx.run(
            """INSERT INTO registrations(player,name,aliases,gender,status,version)
               SELECT id,?,'[]','Female','submitted',1 FROM players WHERE tg=?""",
            name,
            telegram_id,
        )


async def create(api, h, hour=10):
    return (
        await act(
            api,
            h,
            "event",
            title="Training",
            start=f"2030-01-01T{hour}:00",
            location="Park",
        )
    ).json()["event"]
