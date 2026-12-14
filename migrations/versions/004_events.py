"""Typed events, optional local ends and event-time attendance rosters."""

from datetime import datetime

from alembic import op

from alliance.core import Storage

revision = "004"
down_revision = "003"


def upgrade():
    op.execute("""ALTER TABLE events ADD COLUMN event_type TEXT NOT NULL DEFAULT 'Training'
        CHECK(event_type IN ('Training','Scrim','Tournament','Cohesion'))""")
    op.execute(
        "ALTER TABLE events ADD COLUMN end TEXT CHECK(end IS NULL OR end > start)"
    )
    op.execute("""UPDATE events SET event_type=CASE
        WHEN lower(title) LIKE '%scrim%' THEN 'Scrim'
        WHEN lower(title) LIKE '%tournament%' THEN 'Tournament'
        WHEN lower(title) LIKE '%cohesion%' THEN 'Cohesion'
        ELSE 'Training' END""")
    op.execute("""CREATE TABLE event_rosters(
        event INTEGER PRIMARY KEY REFERENCES events, roster TEXT, estimated INTEGER NOT NULL)""")
    # No membership timeline exists before this migration.
    op.get_bind().exec_driver_sql(
        "INSERT INTO event_rosters SELECT id,NULL,1 FROM events WHERE start<=?",
        (datetime.now(Storage().zone).isoformat(timespec="minutes"),),
    )


def downgrade():
    op.execute("DROP TABLE event_rosters")
    op.execute("ALTER TABLE events DROP COLUMN end")
    op.execute("ALTER TABLE events DROP COLUMN event_type")
