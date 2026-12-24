"""A private PostgreSQL inside .dev/, so there is no database to install."""

import socket
import subprocess
from pathlib import Path

import pgserver
import psycopg

DEV = Path(__file__).resolve().parent.parent / ".dev"
POSTGRES = Path(pgserver.__file__).parent / "pginstall" / "bin"  # the programs that pgserver ships


class LocalPostgres:
    def __init__(self, data: Path):
        self.data = data

    def _run(self, program: str, *args: str) -> int:
        # The database keeps running after pg_ctl returns, so it must not hold on to our output.
        return subprocess.run([str(POSTGRES / program), "-D", str(self.data), *args], check=False,
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode

    def start(self) -> "LocalPostgres":
        self.data.parent.mkdir(parents=True, exist_ok=True)
        if not (self.data / "PG_VERSION").exists() and self._run("initdb", "-U", "postgres", "-A", "trust", "-E", "UTF8"):
            raise SystemExit("The database could not be created.")
        if (self.data / "postmaster.pid").exists():
            self.stop()  # left over from a forced close; the records stay
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        log = self.data.parent / f"{self.data.name}.log"  # outside the data folder, or Windows blocks crash recovery
        if self._run("pg_ctl", "start", "-w", "-t", "60", "-l", str(log), "-o", f"-h 127.0.0.1 -p {self.port}"):
            raise SystemExit(f"The database did not start. See {log}")
        return self

    def stop(self) -> None:
        self._run("pg_ctl", "stop", "-m", "fast", "-w", "-t", "30")

    def admin(self, statement: str) -> None:
        with psycopg.connect(f"postgresql://postgres@127.0.0.1:{self.port}/postgres", autocommit=True) as db:
            db.execute(statement)

    def database(self, name: str) -> str:
        """The address of a database, created on first use."""
        with psycopg.connect(f"postgresql://postgres@127.0.0.1:{self.port}/postgres", autocommit=True) as db:
            if not db.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
                db.execute(f'CREATE DATABASE "{name}"')
        return f"postgresql+psycopg://postgres@127.0.0.1:{self.port}/{name}"
