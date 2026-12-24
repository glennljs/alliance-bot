import logging

import pytest
from pydantic import ValidationError

from alliance.api import create_app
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
