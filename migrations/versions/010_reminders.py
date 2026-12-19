"""Team-wide announcement destination and durable reminder runs."""

from alembic import op

revision = "010"
down_revision = "009"


def upgrade():
    op.execute("""CREATE TABLE reminder_settings(
        id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT NOT NULL DEFAULT 'both',
        audience TEXT NOT NULL DEFAULT 'attending', version INTEGER NOT NULL DEFAULT 1,
        chat INTEGER, title TEXT, connected INTEGER NOT NULL DEFAULT 0,
        generation INTEGER NOT NULL DEFAULT 1)""")
    op.execute("INSERT INTO reminder_settings(id) VALUES(1)")
    op.execute("""CREATE TABLE group_link(
        id INTEGER PRIMARY KEY CHECK(id=1), token TEXT NOT NULL, expires INTEGER NOT NULL,
        chat INTEGER, title TEXT)""")
    op.execute("""CREATE TABLE reminder_runs(
        id INTEGER PRIMARY KEY, event INTEGER REFERENCES events, start TEXT,
        kind TEXT NOT NULL, actor INTEGER REFERENCES players, due INTEGER NOT NULL,
        mode TEXT NOT NULL, destination TEXT NOT NULL, total INTEGER NOT NULL, sent INTEGER DEFAULT 0,
        skipped INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, group_status TEXT)""")
    op.execute("""CREATE UNIQUE INDEX automatic_start ON reminder_runs(event,start)
        WHERE kind='auto'""")
    op.execute("ALTER TABLE events ADD COLUMN scheduled_at INTEGER NOT NULL DEFAULT 0")


def downgrade():
    op.execute("ALTER TABLE events DROP COLUMN scheduled_at")
    op.execute("DROP TABLE reminder_runs")
    op.execute("DROP TABLE group_link")
    op.execute("DROP TABLE reminder_settings")
