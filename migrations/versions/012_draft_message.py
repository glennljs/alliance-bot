"""Remember the last delivered conversational confirmation across revisions."""

from alembic import op

revision = "012"
down_revision = "011"


def upgrade():
    op.execute("ALTER TABLE recent ADD COLUMN draft_message INTEGER")


def downgrade():
    op.execute("ALTER TABLE recent DROP COLUMN draft_message")
