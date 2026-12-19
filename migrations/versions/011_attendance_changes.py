"""Keep last-minute RSVP transitions across event reschedules."""

from alembic import op

revision = "011"
down_revision = "010"


def upgrade():
    op.execute("""CREATE TABLE attendance_changes(
        id INTEGER PRIMARY KEY,
        event INTEGER NOT NULL REFERENCES events,
        player INTEGER NOT NULL REFERENCES players,
        previous_answer TEXT NOT NULL,
        answer TEXT NOT NULL,
        changed_at INTEGER NOT NULL,
        kickoff INTEGER NOT NULL,
        archived INTEGER NOT NULL DEFAULT 0)""")
    op.execute("""CREATE INDEX current_attendance_changes
        ON attendance_changes(event, changed_at DESC, id DESC) WHERE archived=0""")


def downgrade():
    op.execute("DROP TABLE attendance_changes")
