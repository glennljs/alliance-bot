"""Add optional descriptions to events."""

from alembic import op

revision = "009"
down_revision = "008"


def upgrade():
    op.execute("ALTER TABLE events ADD COLUMN description TEXT NOT NULL DEFAULT ''")


def downgrade():
    op.execute("ALTER TABLE events DROP COLUMN description")
