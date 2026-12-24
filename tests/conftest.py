import os
import re
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.agent.scripted import ScriptedAdapter
from app.config import LISBON, Clock, Settings
from app.db import Database, migrate
from app.main import create_app
from app.seed import seed
from scripts.localdb import LocalPostgres

NOW = datetime(2027, 1, 15, 10, 0, tzinfo=LISBON)
PASSWORD = "test-broker-password"
INQUIRY = "I want a two-bedroom apartment in Lisbon for up to €400,000. I need a lift."


@pytest.fixture(scope="session")
def database_url(tmp_path_factory):
    """One PostgreSQL per test process, with the tables made by the real migrations."""
    server = LocalPostgres(tmp_path_factory.mktemp("pg") / "data").start()
    url = server.database(f"test_{os.environ.get('PYTEST_XDIST_WORKER', 'main')}")
    migrate(url)
    yield url
    server.stop()


class World:
    """The application plus the controls a test needs."""

    def __init__(self, url: str):
        self.clock = Clock(NOW)
        self.settings = Settings(database_url=url, secret_key="test-secret-key-123456", webhook_url="http://127.0.0.1:9/none")
        self.database = Database(self.settings, self.clock)
        self.apps: list = []

    def app(self, adapter=None, **settings):
        # The alert sender starts only with the server's lifespan, which these clients never enter.
        app = create_app(replace(self.settings, **settings), self.clock, adapter or ScriptedAdapter())
        self.apps.append(app)
        return app

    def buyer(self, adapter=None, app=None, **settings) -> "BuyerPage":
        return BuyerPage(app or self.app(adapter, **settings))

    def broker(self, app=None) -> "Page":
        page = Page(app or self.app())
        form = page.client.get("/desk/login").text
        page.client.post("/desk/login", data={"email": "broker@viewingdesk.example", "password": PASSWORD,
                                              "csrf": csrf_in(form)})
        page.csrf = csrf_in(page.client.get("/desk").text)
        return page

    def rows(self, sql: str, **values) -> list:
        from sqlalchemy import text
        with self.database.engine.begin() as db:
            result = db.execute(text(sql), values)
            return [tuple(r) for r in result] if result.returns_rows else []

    def value(self, sql: str, **values):
        return self.rows(sql, **values)[0][0]

    def tools(self) -> list[tuple[str, str]]:
        return self.rows("SELECT replace(event, 'tool: ', ''), status FROM audit_events WHERE event LIKE 'tool:%' ORDER BY id")

    def slot(self, code: str, time: str) -> int:
        # Lisbon is on UTC in January, and the bundled PostgreSQL has no list of time zones.
        return self.value("SELECT s.id FROM slots s JOIN listings l ON l.id = s.listing_id WHERE l.code = :c "
                          "AND to_char(s.starts_at AT TIME ZONE 'UTC', 'HH24:MI') = :t", c=code, t=time)


def csrf_in(html: str) -> str:
    return re.search(r'name="csrf" content="([0-9a-f]+)"', html)[1]


class Page:
    def __init__(self, app):
        self.client = TestClient(app, follow_redirects=False)
        self.csrf = ""

    def post(self, url: str, body: dict | None = None, **headers):
        return self.client.post(url, json=body or {}, headers={"X-CSRF-Token": self.csrf} | headers)


class BuyerPage(Page):
    count = 0

    def __init__(self, app):
        super().__init__(app)
        self.csrf = csrf_in(self.client.get("/").text)

    def say(self, text: str, client_id: str | None = None):
        BuyerPage.count += 1
        response = self.post("/api/messages", {"text": text, "client_id": client_id or f"message-{BuyerPage.count:06d}"})
        assert response.status_code == 200, response.text
        return self.last(response.json()["state"])

    def messages(self) -> list[str]:
        return [m["html"] for m in self.client.get("/api/state").json()["state"]["messages"]]

    def last(self, state: dict | None = None) -> str:
        return (state or self.client.get("/api/state").json()["state"])["messages"][-1]["html"]

    def contact(self, name="Ana", email="ana@example.com"):
        return self.post("/api/contact", {"first_name": name, "email": email})

    def to_summary(self, world: World, code="L102", time="10:00", name="Ana", email="ana@example.com") -> str:
        """Walk to the summary with buttons and return the offer token."""
        self.say(INQUIRY)
        assert self.post(f"/api/homes/{code}/times").status_code == 200
        assert self.post(f"/api/slots/{world.slot(code, time)}/choose").status_code == 200
        assert self.contact(name, email).status_code == 200
        return self.token()

    def token(self) -> str:
        return re.findall(r"/api/offers/([\w-]+)/confirm", self.last())[0]

    def confirm(self, token: str):
        return self.post(f"/api/offers/{token}/confirm")


@pytest.fixture
def world(database_url):
    made = World(database_url)
    with made.database.begin() as ctx:
        seed(ctx.db, PASSWORD, NOW.date().replace(day=16))
    yield made
    for app in made.apps:
        app.state.database.engine.dispose()
    made.rows("TRUNCATE " + ", ".join(r[0] for r in made.rows(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename <> 'alembic_version'"))
        + " RESTART IDENTITY CASCADE")
    made.database.engine.dispose()


ROOT = Path(__file__).resolve().parent.parent
