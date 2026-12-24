from alembic import context
from sqlalchemy import create_engine

from app.models import Base

url = context.config.attributes.get("url")
if url is None:
    import os
    url = os.environ["DATABASE_URL"]

engine = create_engine(url)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
engine.dispose()
