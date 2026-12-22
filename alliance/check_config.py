"""Validate injected settings without starting workers or touching SQLite."""

import argparse
from zoneinfo import ZoneInfoNotFoundError

import httpx
from pydantic import ValidationError
from sqlalchemy.exc import ArgumentError

from .core import Settings


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check-services", action="store_true",
        help="also make read-only Telegram getMe and OpenRouter key checks",
    )
    args = parser.parse_args(argv)
    try:
        # Never silently fall back to a local .env during an injection check.
        cfg = Settings(_env_file=None)
        cfg.sync_url
        cfg.zone
    except ValidationError as error:
        fields = sorted({str(item["loc"][0]) for item in error.errors()})
        print("Missing or invalid settings: " + ", ".join(fields))
        return 1
    except (ValueError, ZoneInfoNotFoundError, ArgumentError):
        print("Invalid DATABASE_URL or TIMEZONE; values suppressed.")
        return 1
    print("Configuration valid; secret values suppressed. No database or workers started.")
    if not args.check_services:
        print("Service credentials and webhook delivery have not been verified.")
        return 0

    # Never log request URLs, headers, response bodies or exception text: the
    # Telegram token is part of its URL. Do not follow credential-bearing redirects.
    checks = [(
        "Telegram", f"https://api.telegram.org/bot{cfg.telegram_bot_token}/getMe", {},
    )]
    if cfg.openrouter_api_key:
        checks.append((
            "OpenRouter", "https://openrouter.ai/api/v1/key",
            {"Authorization": f"Bearer {cfg.openrouter_api_key}"},
        ))
    else:
        print("OpenRouter: skipped (optional key not configured).")
    success = True
    with httpx.Client(timeout=10, follow_redirects=False) as client:
        for name, url, headers in checks:
            try:
                response = client.get(url, headers=headers)
                response.raise_for_status()
                payload = response.json()
                valid = isinstance(payload, dict) and (
                    (payload.get("ok") is True
                     and isinstance(payload.get("result"), dict)
                     and type(payload["result"].get("id")) is int
                     and payload["result"].get("is_bot") is True) if name == "Telegram"
                    else isinstance(payload.get("data"), dict)
                )
                if not valid:
                    raise ValueError("Unexpected response")
            except (httpx.HTTPError, ValueError):
                print(f"{name}: FAILED (credential, network or response error; details suppressed).")
                success = False
            else:
                print(f"{name}: credential accepted by read-only endpoint.")
    print("Webhook delivery and model access/billing are not verified by these checks.")
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
