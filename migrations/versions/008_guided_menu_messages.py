from alembic import op

revision = "008"
down_revision = "007"


def upgrade():
    op.execute("ALTER TABLE guided_flows ADD COLUMN menu_message INTEGER")


def downgrade():
    op.execute("ALTER TABLE guided_flows DROP COLUMN menu_message")
