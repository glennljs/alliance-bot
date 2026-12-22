"""Keep personal chat preferences independent of roster versions."""

from alembic import op

revision = "013"
down_revision = "012"


def upgrade():
    op.execute("""CREATE TABLE player_preferences(
        player INTEGER PRIMARY KEY REFERENCES players(id) ON DELETE CASCADE,
        personality TEXT NOT NULL)""")


def downgrade():
    op.execute("DROP TABLE player_preferences")
