from alembic import op

revision = "002"
down_revision = "001"


def upgrade():
    op.execute(
        "CREATE TABLE requests(player INTEGER REFERENCES players, key TEXT, PRIMARY KEY(player,key))"
    )


def downgrade():
    op.execute("DROP TABLE requests")
