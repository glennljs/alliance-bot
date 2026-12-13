# Alliance attendance beta

One FastAPI process serves a private Telegram bot and a mobile Mini App from the same SQLite database. Use a dedicated development bot and synthetic players. Keep the spreadsheet authoritative until planners validate the matrix and the access and recovery checks pass. No production rollout, group integration, imports, reminders, payments or expenses.

## Install and prepare an isolated beta

Use Python 3.12+ with uv and Node 24 with npm. Run commands from the repository root on the machine holding SQLite. On macOS with Homebrew, install missing tools with `brew install uv node@24` and `brew install --cask ngrok`. Use a private local disk, outside any served or shared folder.

```sh
umask 077
uv sync --locked
npm --prefix web ci
npm --prefix web run build
cp -n .env.example .env
uv run alembic upgrade head
uv run python -m alliance.cli seed
```

No credentials are required for these steps. Seed only once on an empty migrated database before signing in. It creates 80 players with negative synthetic Telegram IDs, 50 active, three groups and 12 irregular sessions across this and next month. Each session starts with 30 active attendees including five limited, ten No and ten unanswered. Across the full roster those counts are 48 including eight limited, 16 No and 16 unanswered. Real development accounts are additional rows.

For a clean separate fixture without touching another database, export `DATABASE_URL="sqlite+aiosqlite:///$PWD/another.sqlite"` before running the migration, seed and server in the same shell. Use `unset DATABASE_URL` afterwards. Environment variables override .env. Rerun migrations and rebuild the frontend after changes.

## Local connection and webhook

1. Create a dedicated bot in BotFather. Store its token in `TELEGRAM_BOT_TOKEN` in .env. Set `OWNER_TELEGRAM_ID` to your numeric Telegram user ID. Only this ID bootstraps an admin when first seen. Keep the owner fixed for the lifetime of this database. Changing the environment does not revoke existing grants.
2. Generate a separate random value with `uv run python -c 'import secrets; print(secrets.token_urlsafe(32))'` and paste it into `TELEGRAM_WEBHOOK_SECRET`. Keep .env private. Leave both OpenRouter fields blank for manual operation.
3. Authenticate the [ngrok agent](https://ngrok.com/docs/getting-started) locally once. Run the following in a separate terminal. Keep traffic inspection off to avoid retaining private requests.

```sh
ngrok config add-authtoken "$NGROK_AUTHTOKEN"
ngrok http 8000 --inspect=false
```

4. Set `PUBLIC_BASE_URL` to the assigned HTTPS origin with no trailing slash or path. Keep `TIMEZONE=Asia/Singapore` unless the entire team uses another zone. Start a single server worker.

```sh
uv run uvicorn alliance.api:create_app --factory --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

5. In another shell at the repo root run the following. Expect a healthy response and HTTP 403 from the unsigned POST. The setup command registers the secret-protected webhook, sets the default Mini App menu and verifies the URL via getWebhookInfo. It retains pending updates. Restart the server and rerun setup after changing origin or secret. Never run polling alongside this webhook.

```sh
curl -fsS http://127.0.0.1:8000/healthz
curl -i -X POST http://127.0.0.1:8000/telegram/webhook
uv run python -m alliance.cli setup
```

The only static mount is `/app/` from web/dist. The [Telegram launch signature](https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app) is checked server-side, with a five-minute freshness window. The app keeps a one-hour bearer session in memory. The database stores its digest. Every request resolves current access again. No public login or development bypass. Use the Telegram menu, including on desktop. In-app paths such as `/app/?event=1` and `/app/?page=Sessions` select authorized records only.

## Walk through the milestones

1. Send /start privately and use the menu. Confirm the owner identity under Roster matches chat. A second user starts pending. An unsigned webhook, stale launch or tampered identity must fail. Restart the process with a queued update and check for one resulting write.
2. Verify the pending user's numeric ID before approving them under **Roster → Player → Access → Approved member**. Change active status, gender or display name. Add groups under Manage groups, choose a team default grouping, assign players, and try the matrix filters. Only the owner can grant or remove admin privileges. Suspension blocks team access. Inactive players keep their access.
3. Create, edit and cancel sessions under Sessions. Session starts are unique local minute values, including cancelled sessions. For a replacement at a reserved time, edit the original before cancelling or choose another time. RSVP via Your RSVP or /events. Yes and 0.5 each count once. Limited participants are flagged. No and unanswered remain separate. Clearing removes times and remarks. For manual chat details, use the versioned /rsvp example displayed by a session, replacing the answer with yes, no or 0.5, the times with HH:MM or a dash, and the final text with a public remark. This replaces the whole RSVP. Buttons preserve remarks unless clearing. Change a record on another device before saving a stale form and confirm a conflict and reload. Verify refresh on return, every 15 seconds while visible, and after restarting.
4. Open a session's Guest invitations, create a single-use code and privately share the displayed /join command with a test guest. They can also enter the code in the Mini App. Confirm the guest sees only that event, attendee names and their own details. Test a second redemption and revoke access. Check sticky names and dates, inline remarks, gender totals, group filters, theme changes and edits in Telegram on phone and desktop. Matrix totals follow filters. Your RSVP remains editable outside a filter. Detail and chat include inactive players unless a group is requested.
5. Optionally set `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` to a tool-capable model ID and restart. Run `uv run python -m alliance.cli smoke` for one billable synthetic provider request. Try “0.5 for the next training”, “actually arriving at 09:30”, “who's coming?”, two exact dates, an ambiguous weekday, an unsupported expense, and an admin session cancellation. Inspect the preview before pressing Confirm. Discard or /cancel withdraws the proposal. Test expiry after ten minutes and repeated taps. Changing an RSVP before confirmation should yield a replacement preview. A stale administrative edit requires a fresh request. Disable the key and restart to verify the manual path.

Only private free text goes through the optional provider. It receives the message, local time, available session IDs/titles/times and recent structured references. Avoid sensitive details in messages and titles. Roster names, Telegram IDs and existing remarks are excluded from automatic context. Name or group lookup matches a unique display name or prefix locally. One pending proposal per person is replaced on correction. Model interpretation still needs human review. Do not send real team data before validation.

## Offline verification

These commands use temporary databases and fake credentials. The Chromium fixture serves the built app on a random loopback port with a synthetic signed launch and no Telegram delivery worker. Keep it local. Browser installation requires network access once.

```sh
uv run ruff check alliance migrations tests
uv run pytest -q
npm --prefix web run build
(cd web && npx playwright install chromium)
npm --prefix web test
```

The Python suite covers identity, authorization, replay, restart, version conflicts, invitation boundaries, fake-provider corrections and bulk confirmation, fixture totals and encrypted restore. The browser suite covers widths 390, 768, 1024 and 1440, horizontal and vertical scrolling, group filtering, editing, totals, session detail and remembered navigation. Real Telegram webviews, ngrok, model quality and off-site recovery require the separate live checks above and below.

## Encrypted off-site recovery drill

Use a separately mounted private off-site volume. Set OFFSITE to its actual mount path, verify it is mounted, and store a recovery copy of the key separately. Never put the key alongside the archive. Key creation is one-time. The commands refuse to overwrite existing files.

```sh
umask 077
mkdir -p "$HOME/.config/alliance"
KEY="$HOME/.config/alliance/backup.key"
uv run python -m alliance.cli key "$KEY"
OFFSITE=/Volumes/AllianceBackup
ARCHIVE="$OFFSITE/alliance-$(date +%Y%m%d-%H%M%S).enc"
test -d "$OFFSITE" && uv run python -m alliance.cli backup "$KEY" "$ARCHIVE"
RECOVERY=$(mktemp -d)
uv run python -m alliance.cli restore "$KEY" "$ARCHIVE" "$RECOVERY/check.sqlite"
sqlite3 "$RECOVERY/check.sqlite" 'PRAGMA integrity_check; PRAGMA foreign_key_check; SELECT count(*) FROM players; SELECT count(*) FROM events; SELECT count(*) FROM rsvps;'
```

The backup takes a consistent SQLite snapshot and encrypts it with Fernet. Restore authenticates it, checks SQLite integrity and foreign keys and writes a new private file. For the untouched seed expect ok, no foreign key violations, 80 players, 12 events and 768 replies. Compare against your actual source counts if changed. Keep restored plaintext private. For a real recovery stop the worker and webhook, preserve the original file, select a verified restored copy via DATABASE_URL, migrate it and review pending deliveries, updates, sessions and proposals before restarting. An old snapshot can replay jobs or restore obsolete access.

## Operations and teardown

- `alliance/core.py` owns SQLite transactions, identity, capabilities and audit metadata. Roster and attendance commands share validation across API, chat and AI. `GET /api/state` returns a role-scoped snapshot. `POST /api/actions` uses typed commands, version checks and Mini App idempotency keys. `POST /api/session` takes signed initData only.
- The inbox stores unique update IDs before acknowledgement. The worker commits mutations, an outbox reply and inbox completion together, clearing processed payloads. AI calls happen outside transactions. Telegram delivery retries use SQLite due times. A crash after an external send but before acknowledgement can repeat a message. Application writes remain protected. Repeated delivery failures eventually drop the outgoing reply with a warning. Audit and metrics store identifiers, operations, timing and outcomes without raw message bodies.
- If the app shows an ngrok Visit page, continue through it inside Telegram and reopen the menu. If authentication fails check the clock, bot token and menu origin. For a missing bundle rerun the build. For missing tables check the working directory and `uv run alembic current`. For webhook errors recheck the tunnel and secret, rerun setup and inspect the reported pending count. Avoid request dumps, debug logging and sharing signed data.
- To tear down, run `uv run python -m alliance.cli remove` while the bot credentials are available. This deletes the [webhook](https://core.telegram.org/bots/api#deletewebhook) without dropping pending updates. Stop Uvicorn and ngrok with Ctrl-C. The development menu remains configured until the next setup. Retain the private database for restart or select a fresh path for a new fixture.
