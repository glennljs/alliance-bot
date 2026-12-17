from alembic import op

revision = "006"
down_revision = "005"


def upgrade():
    op.execute(
        "ALTER TABLE registrations ADD COLUMN gender TEXT CHECK (gender IN ('Male','Female'))"
    )


def downgrade():
    op.execute("ALTER TABLE registrations DROP COLUMN gender")
