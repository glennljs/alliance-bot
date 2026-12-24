import asyncio
import hashlib
import hmac
import json
import secrets
import time
from contextlib import asynccontextmanager
from urllib.parse import parse_qsl
from zoneinfo import ZoneInfo

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from .history import freeze_due


class Storage(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )
    database_url: str = "sqlite+aiosqlite:///alliance.sqlite"
    timezone: str = "Asia/Singapore"

    @property
    def sync_url(self):
        url = make_url(self.database_url)
        if (
            url.drivername != "sqlite+aiosqlite"
            or not url.database
            or url.database == ":memory:"
        ):
            raise ValueError("Use file-backed sqlite+aiosqlite")
        return str(url.set(drivername="sqlite"))

    @property
    def zone(self):
        return ZoneInfo(self.timezone)


class Settings(Storage):
    log_level: str = "DEBUG"
    google_spreadsheet_id: str = Field(default="", pattern=r"^[a-zA-Z0-9_-]*$")
    google_sheet_id: int | None = Field(default=None, ge=0)
    google_service_account_base64: str = Field(default="", repr=False)
    google_service_account_file: str = Field(default="", repr=False)

    openrouter_api_key: str = Field(default="", repr=False)
    openrouter_model: str = "openai/gpt-6-luna"
    telegram_bot_token: str = Field(pattern=r"^[0-9]+:[\w-]+$", repr=False)
    telegram_webhook_secret: str = Field(pattern=r"^[a-zA-Z0-9_-]{24,256}$", repr=False)
    owner_telegram_id: int = Field(gt=0, lt=2**53)
    public_base_url: str = Field(pattern=r"^https://[A-Za-z0-9.-]+(:\d+)?$")

    @field_validator("log_level")
    @classmethod
    def normalize_log_level(cls, value):
        value = value.upper()
        if value not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("Use DEBUG, INFO, WARNING, ERROR or CRITICAL")
        return value

    @property
    def sheets_enabled(self):
        return bool(
            self.google_spreadsheet_id
            and self.google_sheet_id is not None
            and (self.google_service_account_base64 or self.google_service_account_file)
        )


class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def require(ok, message="Access denied", status=403):
    if not ok:
        raise Problem(message, status)


def now():
    return int(time.time())


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def verify(data, cfg):
    try:
        pairs = parse_qsl(
            data, keep_blank_values=True, strict_parsing=True, max_num_fields=50
        )
        values = dict(pairs)
        require(len(values) == len(pairs), "Invalid launch", 401)
        signature = values.pop("hash")
        body = "\n".join(f"{k}={v}" for k, v in sorted(values.items()))
        key = hmac.digest(b"WebAppData", cfg.telegram_bot_token.encode(), "sha256")
        require(
            hmac.compare_digest(
                hmac.digest(key, body.encode(), "sha256").hex(), signature
            ),
            "Invalid launch",
            401,
        )
        require(
            0 <= now() - int(values["auth_date"]) <= 300, "Reopen from Telegram", 401
        )
        user = json.loads(values["user"])
        uid = user["id"]
        require(type(uid) is int and 0 < uid < 2**53, "Invalid launch", 401)
        return uid, str(user["first_name"])[:60]
    except (ValueError, TypeError, KeyError, RecursionError):
        raise Problem("Invalid launch", 401) from None


class DB:
    def __init__(self, cfg):
        self.cfg = cfg
        self.sheet_changed = asyncio.Event()
        self.engine = create_async_engine(
            cfg.database_url, hide_parameters=True, connect_args={"timeout": 10}
        )

    @asynccontextmanager
    async def transaction(self):
        async with self.engine.begin() as connection:
            await connection.exec_driver_sql("PRAGMA foreign_keys=ON")
            await connection.exec_driver_sql("BEGIN IMMEDIATE")
            tx = Tx(connection, self.cfg)
            track = getattr(self.cfg, "sheets_enabled", False)
            if track:
                before = await tx.one("SELECT revision FROM sheet_sync")
            yield tx
            changed = track and before != await tx.one(
                "SELECT revision FROM sheet_sync"
            )
        if changed:
            self.sheet_changed.set()


class Tx:
    def __init__(self, connection, cfg):
        self.conn = connection
        self.cfg = cfg

    async def run(self, sql, *args):
        return await self.conn.exec_driver_sql(sql, args)

    async def rows(self, sql, *args):
        return [dict(row) for row in (await self.run(sql, *args)).mappings()]

    async def one(self, sql, *args):
        return next(iter(await self.rows(sql, *args)), None)

    async def identify(self, tg, name):
        role = "admin" if tg == self.cfg.owner_telegram_id else "pending"
        if role == "admin":
            await freeze_due(self)
        await self.run(
            "INSERT OR IGNORE INTO players(tg,name,role,registration_required) VALUES(?,?,?,?)",
            tg,
            name,
            role,
            int(role == "pending"),
        )
        if role == "admin":
            await self.run(
                "UPDATE players SET role='admin' WHERE tg=? AND role!='admin'", tg
            )
        return await self.one("SELECT * FROM players WHERE tg=?", tg)

    async def login(self, data):
        player = await self.identify(*verify(data, self.cfg))
        token = secrets.token_urlsafe(32)
        await self.run("DELETE FROM sessions WHERE expires<=?", now())
        await self.run(
            "INSERT INTO sessions VALUES(?,?,?)",
            digest(token),
            player["id"],
            now() + 3600,
        )
        return token

    async def actor(self, header):
        require(header.startswith("Bearer "), "Open from Telegram", 401)
        player = await self.one(
            "SELECT p.* FROM players p JOIN sessions s ON p.id=s.player WHERE s.digest=? AND s.expires>?",
            digest(header[7:]),
            now(),
        )
        require(player, "Reopen from Telegram", 401)
        return player

    async def audit(self, p, action, subject):
        await self.run(
            "INSERT INTO audit(actor,action,subject,at) VALUES(?,?,?,?)",
            p["id"],
            action,
            subject,
            now(),
        )


def allowed(p, capability):
    return capability in {
        "admin": {"manage", "team", "reply"},
        "member": {"team", "reply"},
        "guest": {"reply"},
    }.get(p["role"], set())
