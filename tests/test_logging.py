import json
import logging

import pytest
from pydantic import ValidationError

from alliance.api import create_app
from alliance.chat import process_one
from alliance.core import Settings


@pytest.fixture
def environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LOG_LEVEL", raising=False)
    for name, value in {
        "TELEGRAM_BOT_TOKEN": "123456:offline",
        "TELEGRAM_WEBHOOK_SECRET": "x" * 32,
        "OWNER_TELEGRAM_ID": "11",
        "PUBLIC_BASE_URL": "https://example.invalid",
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/test.db",
    }.items():
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.parametrize("level", ["DEBUG", "INFO", "WARNING"])
async def test_startup_summary_is_presence_only(environment, capsys, configured, level):
    cfg = Settings(
        log_level=level,
        openrouter_api_key="PRIVATE_API_KEY" if configured else "",
        openrouter_model="PRIVATE_MODEL" if configured else "",
        google_spreadsheet_id="PRIVATE_SPREADSHEET" if configured else "",
        google_sheet_id=0 if configured else None,
        google_service_account_base64="PRIVATE_CREDENTIAL" if configured else "",
        google_service_account_file="/PRIVATE_CREDENTIAL_PATH" if configured else "",
    )
    app = create_app(cfg, workers=False)
    assert capsys.readouterr().err == ""
    async with app.router.lifespan_context(app):
        output = capsys.readouterr().err
    status = "configured" if configured else "missing"
    expected = (
        "INFO alliance.api: Startup configuration: telegram_token=configured "
        "telegram_webhook_secret=configured "
        f"openrouter_key={status} openrouter_model={status} "
        f"sheets_spreadsheet={status} sheets_tab={status} "
        f"sheets_credentials={status} sheets_enabled={str(configured).lower()}"
    )
    assert (expected in output) == (level != "WARNING")
    for private in (
        "PRIVATE",
        cfg.telegram_bot_token,
        cfg.telegram_webhook_secret,
        cfg.public_base_url,
        cfg.database_url,
    ):
        assert private not in output


@pytest.mark.parametrize(
    "credential", ["google_service_account_base64", "google_service_account_file"]
)
async def test_startup_partial_sheets_configuration(environment, capsys, credential):
    cfg = Settings(**{credential: "PRIVATE_CREDENTIAL"}, google_sheet_id=0)
    app = create_app(cfg, workers=False)
    async with app.router.lifespan_context(app):
        output = capsys.readouterr().err
    assert (
        "sheets_spreadsheet=missing sheets_tab=configured sheets_credentials=configured sheets_enabled=false"
        in output
    )
    assert "PRIVATE" not in output


async def test_summary_precedes_workers(environment, monkeypatch, capsys):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from alliance import api

    close = AsyncMock()

    def bot(token):
        assert "Startup configuration:" in capsys.readouterr().err
        return SimpleNamespace(session=SimpleNamespace(close=close))

    monkeypatch.setattr(api, "Bot", bot)
    app = create_app()
    async with app.router.lifespan_context(app):
        pass
    close.assert_awaited_once()


@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
@pytest.mark.parametrize("callback", [None, "PRIVATE_CALLBACK"])
async def test_manual_processing_logs_outcome_not_content(cfg, capsys, level, callback):
    cfg.log_level = level
    app = create_app(cfg, workers=False)
    db = app.state.db
    async with app.router.lifespan_context(app):
        capsys.readouterr()
        assert not await process_one(db)
        assert capsys.readouterr().err == ""
        async with db.transaction() as tx:
            await tx.run(
                "INSERT INTO updates(id,payload) VALUES(1,?)",
                json.dumps(
                    dict(
                        tg=11,
                        name="PRIVATE_NAME",
                        text="/PRIVATE_TEXT",
                        callback=callback,
                    )
                ),
            )
        assert await process_one(db)
        output = capsys.readouterr().err
        outcome = "rejected" if callback else "handled"
        assert (f"Chat handler: route=manual outcome={outcome}" in output) == (
            level == "DEBUG"
        )
        assert "PRIVATE" not in output
        assert "tg=" not in output
        assert not await process_one(db)
        assert capsys.readouterr().err == ""


@pytest.mark.parametrize("level", ["DEBUG", "INFO"])
@pytest.mark.parametrize("failed", [False, True])
async def test_model_processing_logs_safe_outcome(
    cfg, monkeypatch, capsys, level, failed
):
    from unittest.mock import AsyncMock

    from alliance import hybrid

    cfg.log_level = level
    complete = AsyncMock(return_value={"content": "PRIVATE_REPLY"})
    if failed:
        complete.side_effect = RuntimeError("PRIVATE_REQUEST_URL")
    monkeypatch.setattr(hybrid, "complete", complete)
    app = create_app(cfg, workers=False)
    async with app.router.lifespan_context(app):
        capsys.readouterr()
        async with app.state.db.transaction() as tx:
            await tx.run(
                "INSERT INTO updates(id,payload) VALUES(1,?)",
                json.dumps(
                    dict(
                        tg=11, name="PRIVATE_NAME", text="PRIVATE_PROMPT", callback=None
                    )
                ),
            )
        assert await process_one(app.state.db)
        output = capsys.readouterr().err
        outcome = "fallback" if failed else "response"
        assert ("Chat model request started" in output) == (level == "DEBUG")
        assert (f"Chat model request completed: outcome={outcome}" in output) == (
            level == "DEBUG"
        )
        assert "PRIVATE" not in output
        complete.assert_awaited()


def test_default_log_level(environment):
    assert Settings().log_level == "DEBUG"


@pytest.mark.parametrize("level", ["debug", "Info", "WARNING", "error", "critical"])
def test_log_level_environment(environment, monkeypatch, level):
    monkeypatch.setenv("LOG_LEVEL", level)
    assert Settings().log_level == level.upper()


@pytest.mark.parametrize("level", ["", "TRACE", "20", "NOTSET", "INFO "])
def test_invalid_log_level_prevents_app_creation(environment, monkeypatch, level):
    monkeypatch.setenv("LOG_LEVEL", level)
    with pytest.raises(ValidationError, match="log_level"):
        create_app(workers=False)


@pytest.mark.parametrize("level", [None, "INFO", "WARNING", "ERROR", "CRITICAL"])
async def test_application_log_output(environment, monkeypatch, capsys, level):
    if level is not None:
        monkeypatch.setenv("LOG_LEVEL", level)
    app = create_app(workers=False)
    async with app.router.lifespan_context(app):
        logger = logging.getLogger("alliance.chat")
        for severity in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            logger.log(getattr(logging, severity), "synthetic %s", severity)
        output = capsys.readouterr()
        assert output.out == ""
        for severity in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            expected = getattr(logging, severity) >= getattr(logging, level or "DEBUG")
            assert (
                f"{severity} alliance.chat: synthetic {severity}" in output.err
            ) == expected


async def test_repeated_apps_do_not_duplicate_logs(environment, capsys):
    first, second = create_app(workers=False), create_app(workers=False)
    logger = logging.getLogger("alliance")
    before = (logger.level, logger.propagate, logger.handlers[:])
    async with first.router.lifespan_context(first):
        async with second.router.lifespan_context(second):
            logging.getLogger("alliance.sheets").debug("synthetic once")
            assert capsys.readouterr().err.count("synthetic once") == 1
        logging.getLogger("alliance.sheets").debug("synthetic restored")
        assert capsys.readouterr().err.count("synthetic restored") == 1
    assert (logger.level, logger.propagate, logger.handlers) == before


async def test_dependency_logging_is_unchanged(environment, caplog, capsys):
    loggers = [
        logging.getLogger(name)
        for name in (
            "",
            "httpx",
            "httpcore",
            "aiogram",
            "sqlalchemy",
            "uvicorn",
            "uvicorn.error",
            "uvicorn.access",
        )
    ]

    def snapshot():
        return [
            (
                log.level,
                log.getEffectiveLevel(),
                log.propagate,
                log.disabled,
                log.handlers[:],
            )
            for log in loggers
        ]

    before = snapshot()
    app = create_app(workers=False)
    async with app.router.lifespan_context(app):
        assert snapshot() == before
        logging.getLogger("alliance.api").warning("synthetic isolated warning")
        assert "synthetic isolated warning" in capsys.readouterr().err
        assert "synthetic isolated warning" not in caplog.text
    assert snapshot() == before


async def test_logging_is_restored_after_lifespan_error(environment):
    logger = logging.getLogger("alliance")
    before = (logger.level, logger.propagate, logger.handlers[:])
    app = create_app(workers=False)
    with pytest.raises(RuntimeError, match="synthetic failure"):
        async with app.router.lifespan_context(app):
            raise RuntimeError("synthetic failure")
    assert (logger.level, logger.propagate, logger.handlers) == before
