# Alliance attendance beta

One FastAPI process serves a private Telegram bot and a mobile Mini App from the same SQLite database. Use a dedicated development bot and synthetic players. Use a separate empty tab for the Google Sheets mirror during planner verification. The bot supports private reminders and one linked Telegram announcement group.

See the [project roadmap](ROADMAP.md) for the highest-priority work and remaining backlog.

## Architecture

One team shares a calendar, roster and set of RSVPs. The Mini App and bot read the same role-scoped snapshot. Both use the same attendance and roster commands for changes.

```mermaid
flowchart LR
    Mini[Telegram Mini App] --> API[FastAPI endpoints]
    API --> Domain[Attendance and roster]
    Domain <--> DB[(SQLite)]
    Chat[Private Telegram chat] --> Hook[Webhook]
    Hook --> Inbox[SQLite inbox]
    Inbox --> Worker[Update worker]
    Worker -->|Commands and callbacks| Domain
    Worker -->|Free text| Hybrid[Hybrid assistant]
    Hybrid <-->|Context and tools| Model[OpenRouter]
    Hybrid --> Review[Draft preview]
    Review --> Outbox[SQLite outbox]
    Worker --> Outbox
    Outbox --> Delivery[Delivery worker]
    Delivery --> Chat
```

### Application boundaries

| Component | Responsibility |
| --- | --- |
| [Mini App](web/src/main.tsx) | Presents the [attendance matrix](web/src/Matrix.tsx), [event editor](web/src/Events.tsx) and roster. Sends signed launch data to `POST /api/session`, reads `GET /api/state` and submits versioned commands to `POST /api/actions`. |
| [FastAPI](alliance/api.py) and [storage](alliance/core.py) | Serve the built app, authenticate requests, enforce access, manage SQLite transactions and audit changes. Mini App idempotency keys prevent duplicate submissions. |
| [Attendance](alliance/attendance.py), [roster](alliance/roster.py) and [history](alliance/history.py) | Resolve visible events, players and invitations. Validate writes and preserve event-time rosters for historical turnout. |
| [Reminders](alliance/reminders.py) | Check the 24-hour deadline every 15 seconds and queue private messages and group announcements. |
| [Telegram workers](alliance/chat.py) | Store webhook updates by unique ID, handle commands and callbacks, and enqueue replies. The delivery worker rechecks access and event state before sending. |
| [Hybrid chat](alliance/hybrid.py), [drafts](alliance/drafts.py) and [conversation state](alliance/conversation.py) | Give the model permitted context, validate proposed changes, render previews and bind each confirmation to its player and data snapshot. |

### How a chat request works

1. The inbox worker identifies the sender and checks access. Slash commands and button taps take the manual path. Eligible free text goes to the hybrid assistant.
2. The worker reads a snapshot and releases the database transaction before contacting OpenRouter. The model receives the visible calendar, attendance summaries, detailed attendance for the next two active events, recent conversation and any pending preview. The available tools depend on the caller's permissions.
3. The model can answer directly, request more details or propose a change. The application resolves calendar entries and people against the snapshot. It builds the preview locally. A rename can only change the title. Creation, scheduling, cancellation and roster actions have separate tool schemas.
4. The model has no commit tool. A player's **Confirm** tap triggers fresh access, expiry and snapshot checks. The worker applies the batch, records the reply and completes the inbox item in one transaction. **Discard** drops the draft. Manual RSVP buttons save immediately.
5. The delivery worker sends queued replies and notices. It checks notice recipients again and suppresses obsolete details. A crash between an external send and its acknowledgement can repeat a message.

**Review the preview carefully.** The model can omit a date, assume the wrong event or infer a change from Yes to Limited when given only arrival and departure times. Validation checks the proposed fields. It cannot detect every difference between those fields and the original request.

## Single-host Docker deployment

Install [Docker Desktop](https://docs.docker.com/get-started/get-docker/) or Docker Engine with the Compose v2 plugin and start Docker. Run these commands from the repository root. The image builds the Mini App and includes the API, bot workers and Alembic. Keep one replica and one Uvicorn worker.

```sh
docker compose version
umask 077
cp -n .env.example .env
```

Follow steps 1–4 of [Local connection and webhook](#local-connection-and-webhook) to fill in the Telegram credentials, owner ID and public HTTPS origin. Use a host reverse proxy or ngrok pointing at 127.0.0.1:8000. Skip the local Uvicorn command. Stop any other instance using the same bot before starting Compose.

Compose overrides the local DATABASE_URL with `sqlite+aiosqlite:////data/alliance.sqlite` in the project’s `alliance-data` volume. **To import existing data, restore before the first startup** using the instructions below. Otherwise startup creates an empty database and runs migrations.

```sh
docker compose config -q
docker compose up -d --build
docker compose ps
docker compose logs -f
```

Exit the log viewer with Ctrl-C. For a synthetic beta only, run `docker compose exec alliance python -m alliance.cli seed` once on an empty database before signing in. Verify health and the Mini App, then register the webhook explicitly once HTTPS is reachable.

```sh
curl -fsS http://127.0.0.1:8000/healthz
curl -fsS http://127.0.0.1:8000/app/ >/dev/null
curl -i -X POST http://127.0.0.1:8000/telegram/webhook  # expect 403
docker compose exec alliance python -m alliance.cli setup
```

For upgrades, back up first, stop the service with `docker compose stop`, update the checkout and repeat `docker compose up -d --build`. Recreate with `docker compose up -d --force-recreate` after editing .env and repeat setup after origin or secret changes. For restart loops, check `docker compose logs --tail 100 alliance` for migration failures, missing settings or volume permissions (UID 10001). Check for port conflicts if binding fails. Keep the same Compose project name to reuse the volume. `docker compose down` preserves it. **Adding `-v` deletes the volume.**

### Docker backups and local database import

Build the image before running one-off commands. Generate a private key once, or reuse your existing key. Keep it separate from the encrypted off-site archives. The examples use a private local staging directory.

```sh
docker compose build
umask 077
mkdir -p "$HOME/.config/alliance" backups
KEY="$HOME/.config/alliance/backup.key"
ARCHIVE="$PWD/backups/alliance-$(date +%Y%m%d-%H%M%S).enc"
(set -C; docker compose run --rm -T alliance sh -ec 'python -m alliance.cli key /tmp/key && cat /tmp/key' > "$KEY")
```

Choose one source. For the running Docker database, stream the key into a temporary container and save its encrypted SQLite snapshot. Check the command succeeded and the archive is nonempty before copying it off-site.

```sh
(set -C; docker compose run --rm -T alliance sh -ec '
  umask 077
  cat > /tmp/key
  python -m alliance.cli backup /tmp/key /tmp/archive
  cat /tmp/archive
' < "$KEY" > "$ARCHIVE")
```

For a local import instead, stop the local worker and use the existing host installation with uv. This takes a consistent snapshot and leaves the original file in place.

```sh
DATABASE_URL="sqlite+aiosqlite:///$PWD/alliance.sqlite" uv run python -m alliance.cli backup "$KEY" "$ARCHIVE"
```

To restore either archive, stop all workers and use an empty volume. For recovery into a new volume, export a fresh `COMPOSE_PROJECT_NAME` before building and keep it set for subsequent commands. Preserve the old volume. Set KEY and ARCHIVE to the matching files. The restore checks integrity and foreign keys and refuses to overwrite a database.

```sh
docker compose stop
docker compose build
tar --format=ustar -cf - -C "$(dirname "$KEY")" "$(basename "$KEY")" -C "$(dirname "$ARCHIVE")" "$(basename "$ARCHIVE")" |
  docker compose run --rm -T alliance sh -ec '
    umask 077
    tar -xf - -C /tmp
    python -m alliance.cli restore "/tmp/$1" "/tmp/$2" /data/alliance.sqlite
  ' sh "$(basename "$KEY")" "$(basename "$ARCHIVE")"
docker compose run --rm alliance alembic upgrade head
```

Check the restored player count and review pending deliveries, reminders and sessions before starting the service. Keep the same owner ID. Follow the startup and webhook steps above.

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

No credentials are required for these steps. Seed only once on an empty migrated database before signing in. It creates 80 players with negative synthetic Telegram IDs, 50 active, three groups and 12 irregular events across this and next month. Each event starts with 30 active attendees including five limited, ten No and ten unanswered. Across the full roster those counts are 48 including eight limited, 16 No and 16 unanswered. Real development accounts are additional rows.

For a clean separate fixture without touching another database, export `DATABASE_URL="sqlite+aiosqlite:///$PWD/another.sqlite"` before running the migration, seed and server in the same shell. Use `unset DATABASE_URL` afterwards. Environment variables override .env. Rerun migrations and rebuild the frontend after changes.

## Local connection and webhook

1. Create a dedicated bot in BotFather. Store its token in `TELEGRAM_BOT_TOKEN` in .env. Set `OWNER_TELEGRAM_ID` to your numeric Telegram user ID. Only this ID bootstraps an admin when first seen. Keep the owner fixed for the lifetime of this database. Changing the environment does not revoke existing grants.
2. Generate a separate random value with `uv run python -c 'import secrets; print(secrets.token_urlsafe(32))'` and paste it into `TELEGRAM_WEBHOOK_SECRET`. Keep .env private.
3. Authenticate the [ngrok agent](https://ngrok.com/docs/getting-started) locally once. Run the following in a separate terminal. Keep traffic inspection off to avoid retaining private requests.

```sh
ngrok config add-authtoken "$NGROK_AUTHTOKEN"
ngrok http 8000 --inspect=false
```

4. Set `PUBLIC_BASE_URL` to the assigned HTTPS origin with no trailing slash or path. Keep `TIMEZONE=Asia/Singapore` unless the entire team uses another zone. Start a single server worker.

```sh
uv run uvicorn alliance.api:create_app --factory --host 127.0.0.1 --port 8000 --workers 1 --no-access-log
```

5. In another shell at the repo root run the following. Expect a healthy response and HTTP 403 from the unsigned POST. The setup command registers the secret-protected webhook, sets the default slash commands and Mini App menu and verifies the URL via getWebhookInfo. It retains pending updates. Restart the server and rerun setup after changing origin or secret. Never run polling alongside this webhook.

```sh
curl -fsS http://127.0.0.1:8000/healthz
curl -i -X POST http://127.0.0.1:8000/telegram/webhook
uv run python -m alliance.cli setup
```

The bot syncs the default slash commands in the background on every worker startup. If Telegram is unavailable, the bot logs a warning and keeps running. To retry without restarting, run `uv run python -m alliance.cli commands`. Both paths leave the webhook and Mini App button unchanged.

The only static mount is `/app/` from web/dist. The [Telegram launch signature](https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app) is checked server-side, with a five-minute freshness window. The app keeps a one-hour bearer session in memory. The database stores its digest. Every request resolves current access again. No public login or development bypass. Use the Telegram menu, including on desktop. In-app paths such as `/app/?event=1` and `/app/?page=Events` select authorized records only.

## Application logging

Set `LOG_LEVEL` in `.env` or the process environment to `DEBUG` (the current default), `INFO`, `WARNING`, `ERROR` or `CRITICAL`. Values are case-insensitive; invalid values stop server startup. Restart the server after changing it.

During the server lifespan, `alliance` application logs go to stderr with severity and logger name. This does not change root, HTTP client or Uvicorn logging, enable access logs, or change CLI command output. Use `INFO` to suppress diagnostic events, or `WARNING` to suppress the startup summary too.

Before starting workers, one INFO summary reports only configured/missing status for Telegram token/webhook secret, OpenRouter key/model, Sheets spreadsheet/tab/credentials, and the computed Sheets enabled flag. `configured` means a value is present—not that credentials, files, permissions, connectivity, or webhook registration were verified. It says nothing about the source or freshness of settings. Required-setting validation still fails before this summary.

Example messages (values are statuses/counts, never configuration or request contents):

```text
INFO alliance.api: Startup configuration: telegram_token=configured telegram_webhook_secret=configured openrouter_key=missing openrouter_model=configured sheets_spreadsheet=missing sheets_tab=missing sheets_credentials=missing sheets_enabled=false
DEBUG alliance.chat: Chat handler: route=manual outcome=handled
DEBUG alliance.chat: Chat model request started
DEBUG alliance.chat: Chat model request completed: outcome=fallback
DEBUG alliance.reminders: Reminder schedule queued: eligible_recipients=3
DEBUG alliance.sheets: Sheets upload started: first=false forced=false retry=true
DEBUG alliance.sheets: Sheets publish recorded: outcome=published failures=0
DEBUG alliance.sheets: Sheets publish skipped: reason=unchanged
```

Manual handler outcomes are `handled` or `rejected` (validation/access errors); they are not Telegram delivery confirmations. Model outcomes are `response` or `fallback`, before revalidating and saving the reply, not proof a response was accepted or delivered. Reminder counts describe eligible recipients when a new automatic run commits, not successful deliveries; off/no-due/already-queued polls stay silent. Sheets logs describe upload attempts, recorded success/failure counts, and unchanged-content skips on event-driven refreshes; `first` means a changed destination, `forced` a requested refresh, and `retry` prior failures. Idle chat polls are silent. Reminder errors retain a fixed ERROR message without exception details or traceback.

Keep logs private. These diagnostics omit messages, prompts, names/IDs, secrets, URLs, credential/database paths, spreadsheet identifiers and arbitrary exception text. They deliberately do not trace individual delivery attempts, group-link handling, or every internal decision; do not enable dependency request/payload logging to fill those gaps.

## Google Sheets attendance

Alliance publishes one protected **Attendance** tab from SQLite. It includes all non-cancelled events, member and invited guest display names, RSVP times and remarks, and historical rosters. Everyone with file access can see the entire matrix. The bot manages the whole tab, including its title, formatting and cell contents. Keep any separate planning records on another tab.

1. Enable the [Sheets API](https://console.cloud.google.com/apis/library/sheets.googleapis.com) and create a [service account](https://developers.google.com/workspace/guides/create-credentials). Share the spreadsheet with its email as Editor. Keep file access restricted to the intended audience. Give regular members Viewer access where possible.
2. Choose an empty grid tab. To retain a specific admin editor list, protect the entire tab in Google Sheets first and include the service account among its allowed editors. Otherwise the first successful write adds whole-tab protection for the service account. Verify permissions with a member account. Shared Drive membership determines file access independently of Telegram.
3. In `.env`, set `GOOGLE_SPREADSHEET_ID` to the identifier between `/d/` and `/edit`, and `GOOGLE_SHEET_ID` to the numeric gid, including 0. Choose one credential source. Leaving both empty disables publishing.

   - **Environment** — Set `GOOGLE_SERVICE_ACCOUNT_BASE64` to the entire service account JSON encoded as a single Base64 line. The bot decodes it in memory. Compose already reads `.env`. Treat the encoded value as a private key and keep the file readable only by the bot user. A nonempty value takes priority, including when invalid.
   - **File** — Set `GOOGLE_SERVICE_ACCOUNT_FILE` to the private JSON file path. For Docker, mount it read-only at the configured container path, readable by UID 10001.

4. Back up the database, run `uv run alembic upgrade head` (revision 014) and restart the single worker. Docker runs migrations at startup. Configure only one server to publish to each destination. The publisher checks for pending changes on startup, after committed team changes, at event cutoffs and at month boundaries. Event columns hide at their scheduled end (or start when no end is set) in the team timezone. Hidden events continue to receive updates. Rescheduling into the future makes them visible again. It skips unchanged output. A new destination must be empty or contain a previously published matrix.
5. Check the last-published time at the bottom. In private Telegram chat, admins can send **/sync** to force a fresh publish after a manual edit, restore or out-of-process database import. The bot reports the outcome. For HTTP 403 check API enablement, sharing restrictions and protected tab editors. For HTTP 404 check the spreadsheet ID and access. Failed publishes retry with backoff capped at five minutes. The owner receives a notice after five consecutive failures and on recovery.

For a live check, approve a synthetic player, create a test event, update a reply from Telegram and the Mini App, then reschedule and cancel the event. Check the totals, remarks, frozen names and dates, and removal of the old column. The matrix counts 0.5 as one limited attendee. A dash means unanswered and a dot means ineligible in that section. A player can appear under multiple historical sections, with each event counted once.

## Telegram reminders and announcements

For revision 010, run `uv run alembic upgrade head` before starting the updated worker. Rerun `uv run python -m alliance.cli setup` to receive bot membership changes. Use one server worker. Automatic reminders are enabled immediately for upcoming deadlines.

- **/announcement** lets admins compose a team broadcast in private chat. Reply to the prompt or type `/announcement Bring your jerseys tomorrow!` to preview the exact text without AI. The bot signs the preview and all outgoing copies with the sending admin’s roster name on a separate line, e.g. `- Alex`. The recipient count includes active and inactive members, admins and guests with real Telegram IDs. Pending and suspended accounts are excluded.
- For AI drafting, try “Announce tomorrow’s training venue to the whole team” and then “Make it shorter”. Check the wording and audience. Only the latest preview can be confirmed. Announcements leave the calendar unchanged.
- **Edit message** lets you replace a manual or AI draft directly. Reply to the prompt with the full new text. The bot keeps the group selection and shows a fresh preview for confirmation.
- **Include Telegram group** adds one post to the linked group. It starts off. **Confirm & Send** queues the same text for every destination. **Cancel** discards the draft. Check delivery counts under **/admin → Reminder history**.
- **/remind** opens an upcoming event picker for admins in private chat. Select an event, review the unanswered players and tap **Confirm** to send DMs. **Change to group message** switches to one general post. **Discard** cancels the draft. The slash command works without OpenRouter.
- “Remind everyone who hasn't responded to Thursday's training” opens the same preview. Ask for a roster group such as Juniors to narrow the audience, specify a send time to schedule it, or explicitly request a Telegram group post. “Notify attendees” prepares an event update for the linked announcement group. Everyone in that Telegram chat can read group posts, which omit player lists and individual responses.
- **/admin → Announcement group** lets the owner link or replace the team-wide destination. Add the bot to a test group with permission to send messages. Copy the generated command into the group from the owner's account within ten minutes. Confirm the displayed group privately. Use **Test message** and confirm to verify posting. Relink after losing access. Ordinary group messages are ignored.
- **/admin → Reminder settings** controls automatic delivery. By default the bot DMs Yes and Limited players and separately posts event details in the linked group, even with zero attendees. DMs continue without a linked group. Choose Private, Group, Private + Group or Off. **All eligible players** also includes declined and unanswered players. Active and inactive members, admins and invited guests qualify. Negative synthetic IDs never receive DMs.
- **/admin → Reminder history** shows the eight latest runs with private sent, skipped, failed and pending counts and the group result. Sent means Telegram accepted the message. A draft confirmation queues the work.

Automatic reminders run during the minute exactly 24 hours before the start, using the team timezone. Missed windows are skipped. A new start time gets its own deadline. Cancellation, rescheduling and kickoff suppress obsolete deliveries. Each attempt checks current eligibility and uses the latest event details. Replacing the group invalidates queued posts to the previous destination.

For a live smoke test use a development bot and a dedicated test group. Create an event just over 24 hours ahead, mark one development account Yes and leave another unanswered. Verify **/remind** reaches the unanswered account. At the deadline verify one attendee DM and one group post, then check history.

## Verify the beta

1. Send /start privately and use the menu. Confirm the owner identity under Roster matches chat. Have a second user register in chat. An unsigned webhook, stale launch or tampered identity must fail. Restart the process with a queued update and check for one resulting write.
2. Open /admin in chat, choose **Registration requests**, and verify the applicant’s numeric ID before approving. In the Mini App, try changing active status, gender or display name in Roster. Add groups under Manage groups, choose a team default grouping, assign players, and try the matrix filters. Only the owner can grant or remove admin privileges. Suspension blocks team access. Inactive players keep their access.
3. Create, edit and cancel events under Events. Event starts are unique local minute values, including cancelled events. For a replacement at a reserved time, edit the original before cancelling or choose another time. RSVP via Your RSVP or /events. Yes and 0.5 each count once. Limited participants are flagged. No and unanswered remain separate. Clearing removes times and remarks. To add times or a public remark in Telegram, copy the plain-text RSVP example from the event, edit the answer and details, and send it. Review the draft and tap Confirm to save. Limited (0.5) requires a remark. Tapping the Limited button prompts for one before saving and keeps existing arrival and departure times. Yes and No keep the existing remark. Change a record on another device before saving a stale form and confirm a conflict and reload. Verify refresh on return, every 15 seconds while visible, and after restarting.
4. Open an event's Guest invitations, create a single-use code and privately share the displayed /join command with a test guest. They can also enter the code in the Mini App. Confirm the guest sees only that event, attendee names and their own details. Test a second redemption and revoke access. Check sticky names and dates, inline remarks, gender totals, group filters, theme changes and edits in Telegram on phone and desktop. Matrix totals follow filters. Your RSVP remains editable outside a filter. The matrix defaults to Everyone. Details and chat also include inactive members and invited guests.
5. Send “hello” privately as an approved player. Expect a conversational reply with no attendance change. Check that /events still opens the manual menu.

## Private chat configuration

Use /start or /register to register in private chat. Enter your full name, select Male or Female, add optional aliases, and review the formatted name before submitting. /register shows the latest status and lets you resume editing. Reply directly to guided prompts and use /cancel to close an unfinished edit. The last submitted version stays in review until you resubmit. Applicants who submitted before gender was required must select it and resubmit before approval. Guests can still use /join CODE for single-event access.

Admins can ask in private Telegram chat “Who changed attendance for tomorrow’s training?”, “Who pulled out?”, “Who joined last minute?” or “Who changed their RSVP multiple times?” The bot shows recorded transitions in team time, including changes that were later reversed. Before the final 24 hours it tells you when tracking starts. Yes and Limited both count as attending for joins and withdrawals.

Admins open /admin to review submitted registrations, approve, request changes with a note, or decline. The bot sends the applicant the decision in chat. Review buttons apply only to the version shown. Approved aliases are available for player lookup in team chat. The attendance matrix uses the display name.

The configured owner can open **/admin → Manage admins** to grant admin access to an approved member or return an admin to the member role. Review the name and Telegram ID, then tap **Confirm**.

Approved members can use **/settings** in private chat to change their display name, aliases, or gender. Review the values in the draft and tap **Save changes**. The bot replies with the saved profile. Team admins can use **/admin → Manage players** and search by name, alias, or Telegram ID to edit a profile. Admin edits are logged and the player is notified privately. Admins can also edit profiles in the Mini App under **Roster**.

Members and admins can choose **/settings → Bot personality**. Guests can also use **/personality**. The check mark shows the current choice. Tapping a personality saves it immediately, independently of profile edits and pending confirmations. Group posts always use Default. Private reminders use the recipient’s choice at delivery.

Eligible private messages use natural-language chat by default. Supply `OPENROUTER_API_KEY` before starting the worker. Without a key, chat reports that it is unavailable and /events still works. The default model is `openai/gpt-6-luna`. Requests can incur charges. OpenRouter receives recent conversation text and permitted team data including names, approved aliases, groups, calendar details, attendance and requested remarks. Use synthetic data throughout.

The app keeps up to three recent exchanges and a pending preview per player, expiring after 15 minutes of inactivity. Review every proposed change and every recipient. Only the latest Confirm button applies a chat draft. A change to the visible snapshot can invalidate it. Processing a new free-text message disables the previous buttons before the model call. If a correction fails or prompts a clarification, repeat the correction or ask to review the draft again. Check the dates, status, times and recipients on the new preview before confirming.

Admins can add or remove up to 32 players from one group per chat request. Check the names and count before tapping Confirm. The preview lists players already in the requested state separately. All changes apply together and preserve other group memberships.

### Maintaining bot personalities

Revision 013 adds `player_preferences`. Deploy with the normal database upgrade and restart the worker. The chooser offers Default, 😈 Ragebait for playful sports banter, 🎀 SG XMM for casual Singlish texting, 🗿 Nonchalant for terse one-liners, 🤨 Gaslighter for sarcastic Singlish and 🤩 Excessive Emojis for maximum confetti. Nonchalant replies “ok cool” after you confirm a single plain Yes in chat. Choose Default to switch back.

1. Add a module in [alliance/personalities](alliance/personalities) defining a `Personality` from `.base`. Give it a stable `id` (1–24 lowercase ASCII letters, digits, underscores or hyphens), unique display `label` and style-only `instructions`. Supply an `examples` dictionary with a short in-character reply for each of `greeting`, `introduction`, `thanks`, `clarification` and `time`. See [SG XMM](alliance/personalities/sg_xmm.py). The shared prompt handles voice changes, factual accuracy and sensitive topics.
2. Write `templates` for the common messages checked in [the personality tests](tests/test_personalities.py), including event previews and receipts. These messages bypass the model. Other overrides are optional. Copy the keys, named placeholders and slash commands from [default.py](alliance/personalities/default.py). The registry validates these at import. Omitted entries inherit Default. Telegram’s shared slash command descriptions always use Default.
3. Import the object in [the registry](alliance/personalities/__init__.py) and include it in `registry(DEFAULT, ...)` in chooser order. Run the tests and redeploy.

To rename a personality, change its label and keep the ID. To retire it, remove its registry entry and import. Players with a retired ID automatically receive Default. Reusing the ID restores those players’ selection.

## Event model and upgrades

For a database on revision 003, stop the old worker and back up the database before upgrading. Run `uv run alembic upgrade head` from the repository root before starting the updated service. Rebuild the Mini App with `npm --prefix web run build`. Revision 004 keeps titles, dates and RSVPs. It maps titles containing scrim, tournament or cohesion to the corresponding type and defaults other titles to Training. Check the inferred types in Events. Downgrading removes the new event fields and roster history.

- Choose Training, Scrim, Tournament or Cohesion separately from the title. Times are local to the configured team timezone. An optional end must follow the start and can fall on a later date. Omitted ends remain unknown. Moving an event keeps saved answers, arrival and departure times, and remarks.
- Admins can open Events → Last-minute changes in the Mini App to review RSVP changes from exactly 24 hours before kickoff up to, but excluding, kickoff. The list counts distinct players. Event details show every transition, including first replies and clears, newest first in the team timezone. Edits to times or remarks alone are excluded. Changing the start time archives the old report and keeps existing RSVPs. Tracking begins with revision 011 and the updated service, even with reminders disabled.
- Guests cannot see cancelled events. Redeeming another invitation after revocation resets that guest's RSVP for the event and advances any existing reply revision.
- The first read or roster change after an event begins saves the eligible members, invited guests and groups before the change. The matrix, event details and Telegram use that roster for history. The roster is fixed while explicit RSVP edits can still change the answers. These are RSVP records, not check-ins.
- For events already underway or over at migration, and events created or moved into the past, the application marks the first available roster as estimated. Old membership cannot be reconstructed reliably. Make roster changes through the application so that the capture runs before each change.

## Offline verification

These commands use temporary databases and fake credentials. The Chromium fixture serves the built app on a random loopback port with a synthetic signed launch and no Telegram delivery worker. Keep it local. Browser installation requires network access once.

```sh
uv run ruff check alliance evaluation migrations tests
uv run pytest -q
npm --prefix web run build
(cd web && npx playwright install chromium)
npm --prefix web test
```

The Python suite covers identity, authorization, replay, restart, version conflicts, invitation boundaries, manual chat, fixture totals and encrypted restore. The browser suite covers widths 390, 768, 1024 and 1440, horizontal and vertical scrolling, group filtering, editing, totals, event detail and remembered navigation. Real Telegram webviews, ngrok and off-site recovery require the separate live checks above and below.

## Optional model evaluation

The [catalogue](evaluation/catalogue.py) contains 240 stories. The default [runner](evaluation/mvp.py) adds 33 supplemental cases. Each conversation uses a disposable synthetic database. These runs call OpenRouter and can incur charges. Set both `OPENROUTER_API_KEY` and `OPENROUTER_MODEL`. No Telegram worker runs.

```sh
run_dir=$(mktemp -d)
uv run python -m evaluation.mvp > "$run_dir/main.jsonl"
uv run python -m evaluation.mvp --writes > "$run_dir/writes.jsonl"
uv run python -m evaluation.mvp --audiences > "$run_dir/audiences.jsonl"
uv run python -m evaluation.mvp --large > "$run_dir/large.jsonl"
uv run python -m evaluation.replay < "$run_dir/writes.jsonl"
```

Pass individual story IDs to run a subset, for example `uv run python -m evaluation.mvp E03 E08 X17`. Inspect the replies and tool arguments alongside the expected outcomes. The `matches` field checks draft expectations only. [Offline replay](evaluation/replay.py) verifies that confirmed previews produce the displayed changes and rejects repeated taps. Neither check establishes that every natural-language answer is correct.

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

The backup takes a consistent SQLite snapshot and encrypts it with Fernet. Restore authenticates it, checks SQLite integrity and foreign keys and writes a new private file. For the untouched seed expect ok, no foreign key violations, 80 players, 12 events and 768 replies. Compare against your actual source counts if changed. Keep restored plaintext private. For a real recovery stop the worker and webhook, preserve the original file, select a verified restored copy via DATABASE_URL, migrate it and review pending deliveries, updates and sessions before restarting. An old snapshot can replay jobs or restore obsolete access.

## Operations and teardown

- Telegram deliveries use SQLite due times for retries. Repeated failures eventually drop the outgoing reply with a warning. Audit records exclude raw message bodies.
- If the app shows an ngrok Visit page, continue through it inside Telegram and reopen the menu. If authentication fails check the clock, bot token and menu origin. For a missing bundle rerun the build. For missing tables check the working directory and `uv run alembic current`. For webhook errors recheck the tunnel and secret, rerun setup and inspect the reported pending count. Avoid request dumps, debug logging and sharing signed data.
- To tear down, run `uv run python -m alliance.cli remove` while the bot credentials are available. This deletes the [webhook](https://core.telegram.org/bots/api#deletewebhook) without dropping pending updates. Stop Uvicorn and ngrok with Ctrl-C. The development menu remains configured until the next setup. Retain the private database for restart or select a fresh path for a new fixture.
