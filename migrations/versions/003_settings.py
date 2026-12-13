from alembic import op

revision = "003"
down_revision = "002"


def upgrade():
    op.execute(
        "CREATE TABLE settings(id INTEGER PRIMARY KEY, grouping TEXT NOT NULL, version INTEGER NOT NULL)"
    )
    op.execute("INSERT INTO settings VALUES(1,'gender',1)")


def downgrade():
    op.execute("DROP TABLE settings")
