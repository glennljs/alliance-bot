import asyncio
import hmac
import json
import logging
from contextlib import asynccontextmanager

from aiogram import Bot
from aiogram.types import Update
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError

from .attendance import apply, parse, snapshot
from .chat import deliver_one, extract, process_one, worker
from .commands import sync_commands
from .core import DB, Problem, Settings, require
from .logging import application_logging
from .reminders import scheduler
from .sheets import publisher


async def sync_startup_commands(bot):
    try:
        await sync_commands(bot)
    except Exception as exc:
        # Avoid logging request URLs that may contain the bot token.
        logging.getLogger(__name__).warning(
            "Telegram command menu sync failed (%s). Retry with python -m alliance.cli commands.",
            type(exc).__name__,
        )


async def body(request):
    try:
        return await request.json()
    except (ValueError, RecursionError):
        raise Problem("Invalid input") from None


def create_app(cfg=None, workers=True):
    db = DB(cfg or Settings())

    @asynccontextmanager
    async def lifespan(app):
        with application_logging(db.cfg.log_level):
            config = db.cfg

            def presence(value):
                return "configured" if value else "missing"

            logging.getLogger(__name__).info(
                "Startup configuration: telegram_token=%s telegram_webhook_secret=%s "
                "openrouter_key=%s openrouter_model=%s sheets_spreadsheet=%s "
                "sheets_tab=%s sheets_credentials=%s sheets_enabled=%s",
                presence(config.telegram_bot_token),
                presence(config.telegram_webhook_secret),
                presence(config.openrouter_api_key),
                presence(config.openrouter_model),
                presence(config.google_spreadsheet_id),
                presence(config.google_sheet_id is not None),
                presence(
                    config.google_service_account_base64
                    or config.google_service_account_file
                ),
                str(config.sheets_enabled).lower(),
            )
            async with running(app):
                yield

    @asynccontextmanager
    async def running(app):
        tasks = []
        if workers:
            bot = Bot(db.cfg.telegram_bot_token)
            tasks = [
                asyncio.create_task(sync_startup_commands(bot)),
                asyncio.create_task(scheduler(db)),
                asyncio.create_task(worker(process_one, db, bot)),
                asyncio.create_task(worker(deliver_one, db, bot)),
            ]
            if db.cfg.sheets_enabled:
                tasks.append(asyncio.create_task(publisher(db)))
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if workers:
                await bot.session.close()
            await db.engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db = db

    @app.exception_handler(Problem)
    async def problem(request, exc):
        return JSONResponse({"error": str(exc)}, status_code=exc.status)

    @app.exception_handler(IntegrityError)
    async def conflict(request, exc):
        return JSONResponse(
            {"error": "That group or event time already exists."}, status_code=409
        )

    @app.exception_handler(ValidationError)
    async def invalid(request, exc):
        return JSONResponse(
            {"error": "Check required fields, times and lengths."}, status_code=422
        )

    @app.get("/healthz")
    async def health():
        return {"ok": True}

    @app.post("/telegram/webhook")
    async def webhook(request: Request):
        require(
            hmac.compare_digest(
                request.headers.get("x-telegram-bot-api-secret-token", "").encode(),
                db.cfg.telegram_webhook_secret.encode(),
            )
        )
        update = Update.model_validate(await body(request))
        msg = extract(update, int(db.cfg.telegram_bot_token.split(":", 1)[0]))
        async with db.transaction() as tx:
            await tx.run(
                "INSERT OR IGNORE INTO updates(id,payload) VALUES(?,?)",
                update.update_id,
                json.dumps(msg) if msg else None,
            )
        return {"ok": True}

    @app.post("/api/session")
    async def session(request: Request):
        data = await body(request)
        require(
            isinstance(data, dict) and isinstance(data.get("initData"), str),
            "Invalid launch",
            401,
        )
        async with db.transaction() as tx:
            return {"token": await tx.login(data["initData"])}

    @app.get("/api/state")
    async def state(request: Request):
        async with db.transaction() as tx:
            p = await tx.actor(request.headers.get("authorization", ""))
            return JSONResponse(
                await snapshot(tx, p), headers={"Cache-Control": "no-store"}
            )

    @app.post("/api/actions")
    async def actions(request: Request):
        data = await body(request)
        async with db.transaction() as tx:
            p = await tx.actor(request.headers.get("authorization", ""))
            key = request.headers.get("idempotency-key")
            if key:
                require(len(key) <= 100, "Invalid key", 400)
                inserted = await tx.run(
                    "INSERT OR IGNORE INTO requests VALUES(?,?)", p["id"], key
                )
                require(
                    inserted.rowcount, "Already submitted. Refresh to see changes.", 409
                )
            return await apply(tx, p, parse(data))

    app.mount("/app", StaticFiles(directory="web/dist", html=True, check_dir=False))
    return app
