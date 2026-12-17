from alembic import op

revision = "007"
down_revision = "006"


def upgrade():
    op.execute("ALTER TABLE players ADD COLUMN aliases TEXT NOT NULL DEFAULT '[]'")
    op.execute("""
        UPDATE players SET aliases=(SELECT aliases FROM registrations WHERE player=players.id)
        WHERE id IN (SELECT player FROM registrations WHERE status='approved')
    """)
    op.execute("""
        UPDATE players SET gender=CASE lower(trim(gender))
            WHEN 'men' THEN 'Male' WHEN 'women' THEN 'Female'
            WHEN 'male' THEN 'Male' WHEN 'female' THEN 'Female' END,
            version=version+1
        WHERE gender NOT IN ('Male','Female') AND lower(trim(gender)) IN ('men','women','male','female')
    """)


def downgrade():
    op.execute("""
        UPDATE registrations SET aliases=(SELECT aliases FROM players WHERE id=registrations.player)
        WHERE status='approved'
    """)
    op.execute("ALTER TABLE players DROP COLUMN aliases")
