"""Settings and the clock. Everything the environment can change is listed here."""

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

LISBON = ZoneInfo("Europe/Lisbon")


@dataclass(frozen=True)
class Settings:
    database_url: str
    secret_key: str
    mode: str = "scripted"  # "scripted" or "live"
    model: str = "claude-opus-5-6"
    effort: str = "low"
    demo_now: datetime | None = None
    cookie_secure: bool = False
    webhook_url: str = ""
    webhook_key: str = ""
    public_url: str = "http://127.0.0.1:8010"
    turn_seconds: float = 30
    max_tool_calls: int = 6
    offer_minutes: int = 10

    def __post_init__(self):
        if self.mode not in ("scripted", "live"):
            raise ValueError("ASSISTANT_MODE must be scripted or live.")
        if len(self.secret_key) < 16:
            raise ValueError("SECRET_KEY must have at least 16 characters.")

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ
        now = env.get("DEMO_NOW")
        return cls(
            database_url=env["DATABASE_URL"],
            secret_key=env["SECRET_KEY"],
            mode=env.get("ASSISTANT_MODE", "scripted"),
            model=env.get("CLAUDE_MODEL") or "claude-opus-5-6",
            effort=env.get("CLAUDE_EFFORT") or "low",
            demo_now=datetime.fromisoformat(now).replace(tzinfo=LISBON) if now else None,
            cookie_secure=env.get("COOKIE_SECURE") == "1",
            webhook_url=env.get("N8N_WEBHOOK_URL", ""),
            webhook_key=env.get("N8N_WEBHOOK_KEY", ""),
            public_url=env.get("PUBLIC_URL") or "http://127.0.0.1:8010",
        )


class Clock:
    """The real time, or a fixed time that tests and the scripted demo control."""

    def __init__(self, fixed: datetime | None = None):
        self.fixed = fixed

    def now(self) -> datetime:
        return (self.fixed or datetime.now(UTC)).astimezone(UTC)

    def today(self):
        return self.now().astimezone(LISBON).date()
