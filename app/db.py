from contextlib import contextmanager
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.config import Clock, Settings
from app.flow import Context

ROOT = Path(__file__).resolve().parent.parent


def migrate(url: str) -> None:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", (ROOT / "migrations").as_posix())
    config.attributes["url"] = url
    command.upgrade(config, "head")


class Database:
    def __init__(self, settings: Settings, clock: Clock):
        self.settings, self.clock = settings, clock
        self.engine = create_engine(settings.database_url, pool_size=10, max_overflow=30, pool_pre_ping=True)

    @contextmanager
    def begin(self):
        """One transaction. It commits at the end, or rolls back on an error."""
        with Session(self.engine) as session, session.begin():
            yield Context(session, self.settings, self.clock)

    @contextmanager
    def turn_lock(self, conversation_id: int):
        """Let one assistant turn run at a time per conversation. PostgreSQL frees it if the process dies."""
        with self.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            connection.execute(text("SELECT pg_advisory_lock(7031, :id)"), {"id": conversation_id})
            try:
                yield
            finally:
                connection.execute(text("SELECT pg_advisory_unlock(7031, :id)"), {"id": conversation_id})
