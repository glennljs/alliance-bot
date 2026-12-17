from alembic import op

revision = "005"
down_revision = "004"


def upgrade():
    op.execute(
        "ALTER TABLE players ADD COLUMN registration_required INTEGER NOT NULL DEFAULT 0"
    )
    op.execute(
        "UPDATE players SET registration_required=1 WHERE role IN ('pending','guest')"
    )
    op.execute("""
        CREATE TABLE registrations (
            player INTEGER PRIMARY KEY REFERENCES players(id) ON DELETE CASCADE,
            name TEXT NOT NULL,
            aliases TEXT NOT NULL,
            status TEXT NOT NULL CHECK (status IN ('submitted','changes','declined','approved')),
            version INTEGER NOT NULL,
            note TEXT NOT NULL DEFAULT ''
        )
    """)
    op.execute("""
        CREATE TABLE guided_flows (
            player INTEGER PRIMARY KEY REFERENCES players(id) ON DELETE CASCADE,
            token TEXT NOT NULL,
            step TEXT NOT NULL,
            data TEXT NOT NULL,
            prompt_message INTEGER
        )
    """)


def downgrade():
    op.execute("DROP TABLE guided_flows")
    op.execute("DROP TABLE registrations")
    op.execute("ALTER TABLE players DROP COLUMN registration_required")
