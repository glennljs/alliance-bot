"""Track committed changes to the shared attendance matrix."""

from alembic import op

revision = "014"
down_revision = "013"

tables = (
    "players",
    "events",
    "rsvps",
    "groups",
    "memberships",
    "settings",
    "invites",
    "event_rosters",
)
operations = ("insert", "update", "delete")


def upgrade():
    op.execute("""CREATE TABLE sheet_sync(
        id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL DEFAULT 0,
        published INTEGER, destination TEXT, content_hash TEXT, published_at TEXT,
        failures INTEGER NOT NULL DEFAULT 0)""")
    op.execute("INSERT INTO sheet_sync(id) VALUES(1)")
    op.execute("""CREATE TABLE sheet_requests(
        player INTEGER PRIMARY KEY REFERENCES players(id), revision INTEGER NOT NULL)""")
    for table in tables:
        for operation in operations:
            op.execute(f"""CREATE TRIGGER sheet_{table}_{operation}
                AFTER {operation} ON {table} BEGIN
                UPDATE sheet_sync SET revision=revision+1 WHERE id=1;
                END""")


def downgrade():
    for table in tables:
        for operation in operations:
            op.execute(f"DROP TRIGGER sheet_{table}_{operation}")
    op.execute("DROP TABLE sheet_requests")
    op.execute("DROP TABLE sheet_sync")
