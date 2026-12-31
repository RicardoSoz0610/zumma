from alembic import context
from sqlalchemy import create_engine

from app.common.config import get_settings
from app.common.tables import metadata

engine = create_engine(get_settings().database_url)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=metadata)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
