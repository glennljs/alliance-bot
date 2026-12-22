"""Exercise the shell boundary with a deliberately fake external CLI, not live secrets."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = ROOT / "docker" / "with-infisical"


def test_fetches_before_forwarding_command(tmp_path):
    cli = tmp_path / "infisical"
    cli.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "with open(os.environ['CALL_LOG'], 'a') as f:\n"
        "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "assert 'INFISICAL_UNIVERSAL_AUTH_ACCESS_TOKEN' not in os.environ\n"
        "if 'login' in sys.argv:\n"
        "    assert 'INFISICAL_TOKEN' not in os.environ\n"
        "    assert os.environ['INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET'] == 'fixture-secret'\n"
        "    print('fixture-token')\n"
        "else:\n"
        "    assert os.environ['INFISICAL_TOKEN'] == 'fixture-token'\n"
        "    assert 'INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET' not in os.environ\n"
        "    assert 'INFISICAL_UNIVERSAL_AUTH_CLIENT_ID' not in os.environ\n"
        "    for key in ('TELEGRAM_BOT_TOKEN', 'TELEGRAM_WEBHOOK_SECRET', 'OPENROUTER_API_KEY'):\n"
        "        assert key not in os.environ\n"
        "    assert os.environ['DATABASE_URL'] == 'sqlite+aiosqlite:////data/alliance.sqlite'\n"
        "    os.execvp(sys.argv[sys.argv.index('--') + 1], sys.argv[sys.argv.index('--') + 1:])\n"
    )
    cli.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "CALL_LOG": str(tmp_path / "calls"),
        "DATABASE_URL": "sqlite+aiosqlite:////data/alliance.sqlite",
        "TELEGRAM_BOT_TOKEN": "stale-fixture",
        "TELEGRAM_WEBHOOK_SECRET": "stale-fixture",
        "OPENROUTER_API_KEY": "stale-fixture",
        "INFISICAL_PROJECT_ID": "fixture-project",
        "INFISICAL_ENVIRONMENT": "prod",
        "INFISICAL_SECRET_PATH": "/",
        "INFISICAL_DOMAIN": "https://example.invalid",
        "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID": "fixture-id",
        "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET": "fixture-secret",
    }
    result = subprocess.run(
        ["sh", str(WRAPPER), "printf", "%s", "argument with spaces;$HOME"],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "argument with spaces;$HOME"
    calls = [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()]
    assert "login" in calls[0]
    assert calls[1][calls[1].index("--") + 1:] == [
        "printf", "%s", "argument with spaces;$HOME",
    ]
    assert "--projectId=fixture-project" in calls[1]
    assert "--env=prod" in calls[1]
    assert "--path=/" in calls[1]
    for flag in ("--prefer-local-env", "--include-imports=false", "--expand=false",
                 "--secret-overriding=false"):
        assert flag in calls[1]
    assert "fixture-secret" not in str(calls)
    # A later invocation (restart or maintenance) must log in again, not reuse a token.
    env["INFISICAL_TOKEN"] = "expired-fixture-token"
    env["INFISICAL_UNIVERSAL_AUTH_ACCESS_TOKEN"] = "also-expired"
    result = subprocess.run(
        ["sh", str(WRAPPER), "sh", "-c", "exit 17"],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 17
    calls = [json.loads(line) for line in (tmp_path / "calls").read_text().splitlines()]
    assert len(calls) == 4
    assert "login" in calls[2]


@pytest.mark.parametrize("failure", ["login", "empty-token", "fetch", "missing-project"])
def test_failure_never_starts_application(tmp_path, failure):
    cli = tmp_path / "infisical"
    cli.write_text(
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *login*)\n"
        "    [ \"$FAILURE\" != login ] || exit 23\n"
        "    [ \"$FAILURE\" != empty-token ] || exit 0\n"
        "    printf '%s' fixture-token ;;\n"
        "  *) exit 24 ;;\n"
        "esac\n"
    )
    cli.chmod(0o755)
    marker = tmp_path / "started"
    env = {
        "PATH": f"{tmp_path}:{os.defpath}",
        "FAILURE": failure,
        "INFISICAL_DOMAIN": "https://example.invalid",
        "INFISICAL_PROJECT_ID": "" if failure == "missing-project" else "fixture-project",
        "INFISICAL_ENVIRONMENT": "prod",
        "INFISICAL_SECRET_PATH": "/",
        "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID": "fixture-id",
        "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET": "fixture-secret",
    }
    result = subprocess.run(
        ["sh", str(WRAPPER), "touch", str(marker)],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert not marker.exists()
    assert "fixture-secret" not in result.stdout + result.stderr


def test_compose_overlay_replaces_app_env_and_preserves_storage(tmp_path):
    # This is daemon-free configuration validation, not a container launch.
    import shutil

    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI required for configuration validation")
    for name in ("compose.yaml", "compose.infisical.yaml"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    credentials = tmp_path / "credentials.env"
    credentials.write_text("INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET=fixture-$literal\n")
    env = {
        key: value for key, value in os.environ.items()
        if not key.startswith("COMPOSE_")
    }
    env["ALLIANCE_INFISICAL_ENV_FILE"] = str(credentials)
    env["ALLIANCE_ENV_FILE"] = "nonexistent-deploy.env"
    result = subprocess.run(
        ["docker", "compose", "--env-file", "/dev/null", "-f", "compose.yaml",
         "-f", "compose.infisical.yaml", "config", "--format", "json"],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    service = json.loads(result.stdout)["services"]["alliance"]
    assert service["build"]["target"] == "infisical"
    # Compose escapes literal dollars when serializing a reusable config.
    assert service["environment"]["INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET"] == "fixture-$$literal"
    assert "TELEGRAM_BOT_TOKEN" not in service["environment"]
    assert service["environment"]["DATABASE_URL"] == "sqlite+aiosqlite:////data/alliance.sqlite"
    assert service["volumes"][0]["source"] == "alliance-data"
    assert service["volumes"][0]["target"] == "/data"
    assert service["ports"][0]["host_ip"] == "127.0.0.1"
    assert service["restart"] == "unless-stopped"
    assert "healthcheck" in service


@pytest.mark.parametrize("filename", [".env", "deploy.env"])
def test_default_compose_accepts_legacy_or_deploy_file(tmp_path, filename):
    import shutil

    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI required")
    shutil.copyfile(ROOT / "compose.yaml", tmp_path / "compose.yaml")
    (tmp_path / filename).write_text("TELEGRAM_BOT_TOKEN=fixture-token\n")
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("COMPOSE_") and key != "ALLIANCE_ENV_FILE"}
    if filename == "deploy.env":
        env["ALLIANCE_ENV_FILE"] = filename
    result = subprocess.run(
        ["docker", "compose", "--env-file", "/dev/null", "config", "--format", "json"],
        cwd=tmp_path, env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
    service = json.loads(result.stdout)["services"]["alliance"]
    assert service["environment"]["TELEGRAM_BOT_TOKEN"] == "fixture-token"
    assert "target" not in service["build"]
    assert service["environment"]["DATABASE_URL"] == "sqlite+aiosqlite:////data/alliance.sqlite"


def test_opt_in_target_keeps_original_startup_command():
    commands = [line for line in (ROOT / "Dockerfile").read_text().splitlines()
                if line.startswith("CMD ")]
    assert len(commands) == 2
    assert commands[0] == commands[1]
