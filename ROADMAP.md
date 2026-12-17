# Alliance Bot roadmap

## Highest priorities

1. **Admin `/reminder` command.** Let an admin select a specific event and send a Telegram RSVP reminder to everyone eligible who still has no recorded response. The existing one-off chat reminder provides a starting point for the slash command.
2. **Automatic 24-hour attendee reminder.** Send a Telegram reminder 24 hours before an event starts, tagging everyone currently marked Yes or Limited. Include the event name, time, venue, and any saved instructions. The destination for the tagged message still needs a decision.
3. **Attendance change history for admins.** Show who made each RSVP change, whose attendance changed, when it changed, and the old and new values. Let admins review changes by event and identify last-minute edits relative to the start time. The existing audit log supplies basic action records.
4. **Google Sheets sync and Excel export.** Sync the attendance matrix with Google Sheets and offer an `.xlsx` export. Decide the sync direction and how spreadsheet edits should be handled before implementation.
5. **Google Calendar sync.** Sync Alliance events with Google Calendar, including reschedules and cancellations. Decide the sync direction and target calendar before implementation.

## Beta verification

- Complete planner review of the attendance matrix, the live Telegram walkthrough on phone and desktop, and the off-site recovery drill. The [beta checklist](README.md#verify-the-beta) and [recovery drill](README.md#encrypted-off-site-recovery-drill) describe the checks.

## Later backlog

- **Event rules** — RSVP deadlines, recurring series management, visibility controls, and required reasons for declining.
- **Announcements** — Custom announcements and team-wide broadcasts.
- **Organizer controls** — Admin RSVP corrections, bulk RSVP editing in the Mini App, check-ins, undo, and expanded `/admin` controls.
- **Expenses and planning** — Shared expenses, balances and settlements, attendance-based splits, attendance analytics, scrimmage team generation, and tournament availability planning.
- **Rollout and access** — Spreadsheet imports, broader Telegram group integration, standalone browser login, and production deployment.
