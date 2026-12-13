from alembic import op

revision = "001"
down_revision = None

tables = {
    "players": """id INTEGER PRIMARY KEY, tg INTEGER UNIQUE NOT NULL, name TEXT NOT NULL,
role TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, gender TEXT NOT NULL DEFAULT 'Unspecified',
version INTEGER NOT NULL DEFAULT 1""",
    "groups": "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE COLLATE NOCASE NOT NULL",
    "memberships": "player INTEGER REFERENCES players, group_id INTEGER REFERENCES groups ON DELETE CASCADE, PRIMARY KEY(player,group_id)",
    "events": """id INTEGER PRIMARY KEY, title TEXT NOT NULL, start TEXT NOT NULL UNIQUE,
location TEXT NOT NULL, cancelled INTEGER DEFAULT 0, version INTEGER DEFAULT 1""",
    "invites": """id INTEGER PRIMARY KEY, event INTEGER REFERENCES events, digest TEXT UNIQUE,
player INTEGER REFERENCES players, revoked INTEGER DEFAULT 0""",
    "rsvps": """event INTEGER REFERENCES events, player INTEGER REFERENCES players, answer TEXT,
arrival TEXT, departure TEXT, remark TEXT, version INTEGER, PRIMARY KEY(event,player)""",
    "sessions": "digest TEXT PRIMARY KEY, player INTEGER REFERENCES players, expires INTEGER",
    "audit": "id INTEGER PRIMARY KEY, actor INTEGER, action TEXT, subject INTEGER, at INTEGER",
    "updates": "id INTEGER PRIMARY KEY, payload TEXT, attempts INTEGER DEFAULT 0, due INTEGER DEFAULT 0",
    "deliveries": "id INTEGER PRIMARY KEY, tg INTEGER, body TEXT, attempts INTEGER DEFAULT 0, due INTEGER DEFAULT 0",
    "proposals": "id INTEGER PRIMARY KEY, player INTEGER REFERENCES players, actions TEXT, expires INTEGER, status TEXT",
    "recent": "player INTEGER PRIMARY KEY REFERENCES players, context TEXT, expires INTEGER",
    "metrics": "id INTEGER PRIMARY KEY, model TEXT, operation TEXT, latency_ms INTEGER, cost REAL, outcome TEXT, at INTEGER",
}


def upgrade():
    for table, columns in tables.items():
        op.execute(f"CREATE TABLE {table} ({columns})")


def downgrade():
    for table in reversed(tables):
        op.execute(f"DROP TABLE {table}")
