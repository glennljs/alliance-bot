# Alliance Bot

Greenfield plan for one ultimate frisbee community of about 80 members, including 50 active players. Keep the application and SQLite database on the existing physical server.

## Local MVP

Build a working local beta using a dedicated Telegram development bot and ngrok webhooks. The first milestone is a private chat and Mini App sharing one verified identity. The release goal is a complete attendance workflow with optional natural language input. Keep the current spreadsheet in use until planners validate the matrix. No production rollout or spreadsheet import in this phase.

Replace the attendance spreadsheet while preserving the view training planners rely on. Members use private Telegram chat for quick updates and a mobile-first Telegram Mini App for the shared matrix. Both interfaces read and update the same records. No group chat integration for now.

- **Access.** Identify users by Telegram ID. Admins approve members and alone can invite guests. Guests can RSVP and see who's attending only for their invited events. All approved members can see team attendance and remarks.
- **Roster.** Track active status separately from permissions. Always support gender breakdowns. Let admins define additional groups such as divisions and change how the roster is grouped without code changes.
- **Events.** Admins create, view, edit and cancel irregular sessions, usually one or two months ahead. No RSVP deadline or fixed planning horizon.
- **RSVPs.** Members update their own availability. Start with Yes and No, keeping unanswered separate. Capture optional arrival, departure, remarks and limited participation. The team's “0.5” shorthand means attending with limitations. Track planned attendance only.
- **Matrix.** Show players in rows and dates in columns, with visible remarks, gender subtotals and overall totals. Keep names and dates visible while scrolling. Let planners compare several sessions, filter by group and inspect one event in detail.

## Application architecture

Use a modular monolith with one Python backend, one SQLite database and a separate Mini App frontend in the same repository and deployment. Organize both by feature.

- **Module ownership.** Each module owns its data, rules and operations. It registers the API routes, Telegram handlers, AI tools, permissions and settings it needs. All interfaces call the same services for validation, authorization and writes.
- **Shared core.** Centralize identity, permission checks, configuration, database access, audit history, notifications and scheduling. Keep delivery jobs in SQLite so they survive restarts. Defer cross-feature workflows such as attendance-based expense splitting. No event bus or plugin loader for now.
- **Admin configuration.** Incrementally support custom player attributes, groups, roles and selected feature settings. Store community settings in SQLite and keep infrastructure secrets outside the repository. Defer general workflow and form builders.
- **Permissions.** Keep roles separate from roster groups. Roles grant capabilities. Services also check access to each affected record, including guest invitations and expense participation.
- **AI administration.** Allow routine administrative actions through the assistant as they are added, subject to the same permissions and beta confirmations. Initially reserve sensitive changes such as granting privileges for explicit admin screens.

## Mini App architecture

- **Access.** Launch inside Telegram on phones and laptops. No standalone browser login for now. Keep Telegram identity, navigation and theme handling in a shared frontend adapter.
- **Workflows.** Every essential operation must be available in the Mini App without AI. Keep conversational assistance in private Telegram chat.
- **Design.** Use Alliance branding with Telegram-aware light and dark themes and native navigation conventions. Build a custom touch-friendly attendance grid. Evaluate TanStack Table as an optional foundation.

### Provisional defaults for the first design review

Open the matrix on an approved member's first visit and remember their last main screen thereafter. Authorized links open the requested screen directly. Guests land on their invited events.

Design for phones first. Keep names and dates visible as the grid scrolls. Show more dates and inline remarks when the Telegram window is wide enough. Revisit the landing screen and layout after comparing phone and laptop views with planners.

## AI architecture

Members talk to one assistant across features. Each module supplies its own tools, instructions and context. Start with one configurable general-purpose model through OpenRouter. GPT-5.4 Mini is a candidate for the baseline, pending evaluation on team language and real workflows.

### Request flow

1. Handle buttons, confirmations and Mini App actions directly in Python. Keep these paths usable without AI.
2. For free text, use a replaceable router. The default strategy selects context and allowed tools using permissions, enabled modules and conversation state. Keep recent references and separate pending actions in SQLite. No extra classification call is needed.
3. Let the model request reads or propose changes. Resolve nicknames, dates and groups against current team data. Clarify ambiguity. Aim for one inference for routine requests. Python owns permissions, calculations and validation.
4. During beta, require confirmation for every AI-proposed change. Render the preview from the stored proposal, including affected events and visible remarks. On confirmation, recheck access and current data, then apply the approved action once without another model call. If the proposal needs to change, show a fresh preview.

### Evaluation and optional routing

Record model, operation, latency, cost and outcomes such as corrections and reversals. Minimize stored personal content. Test representative team shorthand, multi-turn corrections and cross-feature requests before changing model or confirmation policies.

Defer the Decisions API client, model-based routing and shadow evaluation. If baseline results reveal a problem, trial a decision model in the background without affecting user actions. Compare its judgments with reviewed outcomes and measure cost and latency before enabling any live routing or verification. The platform can run indefinitely without decision models.

## Later release

Add personal shared expenses, splits, balances, settlements and transaction history. Restrict records to participants. Ask who paid when unclear, calculate shares in integer cents and confirm before posting. Team funds, membership fees and payment processing are outside scope.

## Local technical baseline

| Area | Starting choices |
| --- | --- |
| Bot and API | aiogram 3 via a FastAPI webhook, Uvicorn, Pydantic and pydantic-settings |
| Storage | SQLite on local disk, SQLAlchemy 2, aiosqlite and Alembic migrations |
| Mini App | React, TypeScript, Vite, Tailwind CSS and TanStack Query. |
| AI | HTTPX, OpenRouter tool calling and lightweight orchestration. No agent framework required for MVP. |
| Operations | uv, npm and one ngrok HTTPS tunnel. Defer containers and permanent hosting decisions. |

Validate Telegram Mini App sign-in data on the server and enforce access on every request. Prevent duplicate writes, keep an audit history and test recovery from encrypted off-site backups. Minimize personal data sent to AI providers.

## Developer handoff

### Local setup contract

1. Use a separate development bot from BotFather. Configure `TELEGRAM_BOT_TOKEN`, `TELEGRAM_WEBHOOK_SECRET`, `OWNER_TELEGRAM_ID`, `PUBLIC_BASE_URL` and `DATABASE_URL` locally. Bootstrap only the configured numeric owner ID. Default to `Asia/Singapore`. Keep `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` optional for core development.
2. Build the frontend and serve it from FastAPI on `127.0.0.1:8000`. Use `/app/` for the Mini App, `/api/` for authenticated application routes, `POST /telegram/webhook` for Telegram and `GET /healthz` for minimal health status. Keep dev tooling, secrets and SQLite files outside the public paths.
3. Authenticate the [ngrok agent](https://ngrok.com/docs/getting-started) locally and run `ngrok http 8000`. Set `PUBLIC_BASE_URL` to the assigned HTTPS origin. Serve both interfaces through this tunnel. The [free plan](https://ngrok.com/docs/pricing-limits/free-plan-limits) may show a Visit page for Mini App browser traffic. Test the launch inside Telegram.
4. Supply a repeatable setup command that registers [setWebhook](https://core.telegram.org/bots/api#setwebhook) with the webhook URL and a separate random `secret_token`, sets [setChatMenuButton](https://core.telegram.org/bots/api#setchatmenubutton) to the Mini App URL and checks `getWebhookInfo`. Rerun if the origin changes. Never run Telegram long polling alongside the webhook. Document how to remove the development webhook without dropping pending updates.
5. Reject missing or incorrect `X-Telegram-Bot-Api-Secret-Token` headers. Persist accepted updates in SQLite with a unique `update_id` before returning 2xx. Process asynchronously, resume unfinished work after restart and make writes idempotent. Keep AI calls outside database transactions. Avoid logging tokens, raw updates and signed launch data.
6. Independently [validate Telegram Mini App initData](https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app) and its freshness before issuing a short-lived server session. Recheck membership on each request. Never trust a client-supplied user ID or grant access based on a link alone.

### Build order and acceptance checks

Use these reversible beta defaults until planner feedback changes them. A limited participant counts once toward headcount and is flagged separately. Admins manage events but cannot overwrite other members' RSVPs. Guest invitations are single-use, revocable and scoped to one event. Guests can see attendee names but no other players' remarks.

| Milestone | Demonstrate before moving on |
| --- | --- |
| 1. Local connection | Run migrations on a clean database. Send /start through the real webhook and open the Mini App from the bot menu as the same Telegram user. Reject forged webhooks and tampered or stale launch data. Replaying an update or restarting mid-processing creates no duplicate writes. |
| 2. Access and roster | Owner approves a pending member, changes active status and manages groups. Verify pending and suspended users cannot read team data, including via direct API requests. |
| 3. Attendance | Admin creates, edits and cancels events. Members update only their own RSVP in chat and the Mini App. Keep one RSVP per member and event. Refresh after edits, on return and every 15 seconds while visible. Reject stale edits and reload the latest record. Verify changes survive restart. |
| 4. Guests and planner review | Invite a guest, verify limited access and test revocation. Seed synthetic data for 80 members, 50 active, multiple divisions and two months of irregular events. Verify totals against fixtures, including limited participants and unanswered cells. Test scrolling, remarks, filters and editing on phone and Telegram Desktop. |
| 5. AI beta | Test a single RSVP, bulk change, attendance query, ambiguous date, “0.5”, follow-up correction and cancellation. No write before confirmation. Reject expired, stale or repeated confirmations. Test with a fake provider offline and smoke-test OpenRouter with synthetic data. Manual flows still work when AI is down. |

### Delivery requirements

- Provide a README with exact install, migrate, seed, run, webhook setup, verification, troubleshooting and teardown commands. Include dependency lockfiles, a placeholder-only environment template and ignore local secrets, databases and backups.
- Provide automated service and API tests that run without external credentials. Document live Telegram checks separately and report any that remain unverified. Use synthetic data until the access checks and backup restoration pass.
- Deliver each milestone as a runnable increment. Defer automated reminders, advanced role and attribute editors, expense workflows and production infrastructure until after the attendance beta.
