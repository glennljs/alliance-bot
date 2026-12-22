"""Exercise the shell boundary with a deliberately fake external CLI, not live secrets."""

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = ROOT / "docker" / "with-infisical"


@pytest.mark.parametrize("selectors", [False, True])
def test_without_identity_uses_local_secrets_without_calling_cli(tmp_path, selectors):
    cli = tmp_path / "infisical"
    cli.write_text("#!/bin/sh\nexit 99\n")
    cli.chmod(0o755)
    env = {
        "PATH": f"{tmp_path}:{os.defpath}",
        "TELEGRAM_BOT_TOKEN": "local-fixture",
        "INFISICAL_PROJECT_ID": "",
        "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID": "",
        "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET": "",
    }
    if selectors:
        env.update(INFISICAL_DOMAIN="https://example.invalid",
                   INFISICAL_ENVIRONMENT="prod", INFISICAL_SECRET_PATH="/")
    result = subprocess.run(
        ["sh", str(WRAPPER), "sh", "-c", 'test "$TELEGRAM_BOT_TOKEN" = local-fixture'],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("key", [
    "INFISICAL_PROJECT_ID", "INFISICAL_UNIVERSAL_AUTH_CLIENT_ID",
    "INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET",
])
def test_partial_infisical_configuration_never_falls_back(tmp_path, key):
    marker = tmp_path / "started"
    env = {"PATH": os.defpath, key: "fixture", "TELEGRAM_BOT_TOKEN": "local-fixture"}
    result = subprocess.run(
        ["sh", str(WRAPPER), "touch", str(marker)],
        env=env, capture_output=True, text=True,
    )
    assert result.returncode != 0
    assert not marker.exists()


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
        "TELEGRAM_BOT_TOKEN": "local-fixture-must-not-fallback",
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


@pytest.mark.parametrize("filename", [".env", "deploy.env"])
def test_default_compose_accepts_legacy_or_deploy_file(tmp_path, filename):
    import shutil

    if not shutil.which("docker"):
        pytest.skip("Docker Compose CLI required")
    shutil.copyfile(ROOT / "compose.yaml", tmp_path / "compose.yaml")
    template = (ROOT / (".env.example" if filename == ".env" else "deploy.env.example")).read_text()
    (tmp_path / filename).write_text(template.replace("TELEGRAM_BOT_TOKEN=", "TELEGRAM_BOT_TOKEN=fixture-token"))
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
    assert service["environment"]["INFISICAL_PROJECT_ID"] == ""
    assert service["environment"]["INFISICAL_UNIVERSAL_AUTH_CLIENT_ID"] == ""
    assert service["environment"]["INFISICAL_UNIVERSAL_AUTH_CLIENT_SECRET"] == ""
    assert service["environment"]["INFISICAL_SECRET_PATH"] == "/"
    assert service["volumes"][0]["source"] == "alliance-data"
    assert service["volumes"][0]["target"] == "/data"
    assert service["ports"][0]["host_ip"] == "127.0.0.1"
    assert service["restart"] == "unless-stopped"
    assert "healthcheck" in service
    assert service["environment"]["DATABASE_URL"] == "sqlite+aiosqlite:////data/alliance.sqlite"


def test_standard_image_keeps_original_startup_command():
    commands = [line for line in (ROOT / "Dockerfile").read_text().splitlines()
                if line.startswith("CMD ")]
    assert len(commands) == 1
    assert json.loads(commands[0][4:]) == [
        "sh", "-c",
        "umask 077 && alembic upgrade head && exec python -m uvicorn "
        "alliance.api:create_app --factory --host 0.0.0.0 --port 8000 "
        "--workers 1 --no-access-log",
    ]
    final_stage = (ROOT / "Dockerfile").read_text().split("FROM ")[-1]
    assert "ENTRYPOINT [\"with-infisical\"]" in final_stage
