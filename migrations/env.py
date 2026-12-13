from alembic import context
from sqlalchemy import create_engine

from alliance.core import Storage

with create_engine(Storage().sync_url).begin() as conn:
    context.configure(connection=conn)
    context.run_migrations()
