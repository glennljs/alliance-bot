"""Configuration checks use synthetic inputs; service replies are explicit test doubles."""

import httpx
import pytest

from alliance.check_config import main


@pytest.fixture
def configured(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    values = {
        "TELEGRAM_BOT_TOKEN": "123456:fixture_token",
        "TELEGRAM_WEBHOOK_SECRET": "fixture_webhook_secret_123456",
        "OWNER_TELEGRAM_ID": "123456",
        "PUBLIC_BASE_URL": "https://example.invalid",
        "DATABASE_URL": f"sqlite+aiosqlite:///{tmp_path}/must-not-exist.sqlite",
        "TIMEZONE": "Asia/Singapore",
        "OPENROUTER_API_KEY": "fixture-openrouter-key",
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return values


def test_validates_without_database_or_secret_output(configured, capsys, tmp_path):
    assert main([]) == 0
    output = capsys.readouterr().out
    assert "Configuration valid" in output
    for key in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_WEBHOOK_SECRET", "OPENROUTER_API_KEY"):
        assert configured[key] not in output
    assert not (tmp_path / "must-not-exist.sqlite").exists()


def test_bad_input_is_redacted(configured, monkeypatch, capsys):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "bad-sensitive-token")
    assert main([]) == 1
    output = capsys.readouterr().out
    assert "telegram_bot_token" in output
    assert "bad-sensitive-token" not in output


@pytest.mark.parametrize("key,value", [
    ("DATABASE_URL", "not-a-url-sensitive"),
    ("TIMEZONE", "not-a-timezone-sensitive"),
])
def test_invalid_storage_config_is_redacted(configured, monkeypatch, capsys, key, value):
    monkeypatch.setenv(key, value)
    assert main([]) == 1
    output = capsys.readouterr().out
    assert "Invalid DATABASE_URL or TIMEZONE" in output
    assert value not in output


def test_malformed_telegram_response_fails(configured, monkeypatch, capsys):
    original_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True})),
        **kwargs,
    ))
    assert main(["--check-services"]) == 1
    assert "Telegram: FAILED" in capsys.readouterr().out


@pytest.mark.parametrize("status", [200, 401, 500])
def test_read_only_service_checks(configured, monkeypatch, capsys, status):
    calls = []

    def reply(request):
        calls.append(request)
        if request.url.host == "api.telegram.org":
            return httpx.Response(status, json={"ok": status == 200, "result": {"id": 123456, "is_bot": True}})
        return httpx.Response(status, json={"data": {"label": "private-key-label"}})

    original_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(
        transport=httpx.MockTransport(reply), **kwargs,
    ))
    assert main(["--check-services"]) == (0 if status == 200 else 1)
    assert len(calls) == 2
    assert all(request.method == "GET" for request in calls)
    assert calls[0].url.path.endswith("/getMe")
    assert calls[1].url.path == "/api/v1/key"
    output = capsys.readouterr().out
    assert "private-key-label" not in output
    assert configured["TELEGRAM_BOT_TOKEN"] not in output
    assert configured["OPENROUTER_API_KEY"] not in output
