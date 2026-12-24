"""Sends queued broker alerts to n8n, which passes them on to Telegram."""

import json
import logging
import threading
import urllib.error
import urllib.request

from sqlalchemy import select

from app.db import Database
from app.models import Alert

log = logging.getLogger("viewing_desk")
ATTEMPTS = 20
RETRY_SECONDS = 30  # so an alert survives about ten minutes without n8n


class AlertSender(threading.Thread):
    def __init__(self, database: Database, pause: float = 2):
        super().__init__(name="alerts", daemon=True)
        self.database, self.pause = database, pause
        self.stopping = threading.Event()

    def run(self) -> None:
        delivered: bool | None = True
        while not self.stopping.wait(RETRY_SECONDS if delivered is False else self.pause):
            try:
                while delivered := self.send_next():
                    pass
            except Exception:
                log.exception("Alerts could not be read.")

    def stop(self) -> None:
        self.stopping.set()
        self.join(timeout=10)

    def send_next(self) -> bool | None:
        """Send the oldest waiting alert. Returns whether it was delivered, or None if none is waiting."""
        with self.database.begin() as ctx:
            alert = ctx.db.scalar(select(Alert).where(Alert.status == "pending").order_by(Alert.id).limit(1)
                                  .with_for_update(skip_locked=True))
            if alert is None:
                return None
            alert.attempts += 1
            sent = self.post({"id": alert.id, **alert.payload})
            alert.status = "sent" if sent else "failed" if alert.attempts >= ATTEMPTS else "pending"
            return sent

    def post(self, payload: dict) -> bool:
        settings = self.database.settings
        request = urllib.request.Request(settings.webhook_url, json.dumps(payload).encode(), method="POST", headers={
            "Content-Type": "application/json", "X-Webhook-Key": settings.webhook_key})
        try:
            with urllib.request.urlopen(request, timeout=10):
                return True
        except (urllib.error.URLError, OSError) as exc:
            log.warning("An alert was not delivered: %s", getattr(exc, "code", type(exc).__name__))
            return False
