"""Run the whole project on this computer, with its own PostgreSQL in .dev/.

    uv run python scripts/demo.py                       scripted demo, no API key, fixed date
    uv run python scripts/demo.py --live --seed-slots   Claude, real date, viewing times for tomorrow
    uv run python scripts/demo.py --reset               erase this demo's records first
    uv run python scripts/demo.py --forget VD-ABC123    erase one buyer by booking reference, then exit
"""

import argparse
import os
import secrets
import sys
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path

import uvicorn
from sqlalchemy import select

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.config import LISBON, Clock, Settings
from app.db import Database, migrate
from app.main import create_app
from app.models import Booking, Conversation, Slot
from app.seed import BROKER_EMAIL, seed
from scripts.localdb import DEV, LocalPostgres

DEMO_NOW = datetime(2027, 1, 15, 10, 0, tzinfo=LISBON)


def secret_file(name: str, length: int) -> str:
    path = DEV / name
    if not path.exists():
        path.write_text(secrets.token_urlsafe(length), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


def forget(database: Database, reference: str) -> str:
    """Erase a buyer: contact details, messages, bookings and activity. The time opens again."""
    with database.begin() as ctx:
        booking = ctx.db.scalar(select(Booking).where(Booking.reference == reference))
        if booking is None:
            return f"No booking has the reference {reference}."
        ctx.db.delete(ctx.db.get(Conversation, booking.conversation_id).buyer)
    return f"The buyer behind {reference} was erased."


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--seed-slots", action="store_true")
    parser.add_argument("--reset", action="store_true")
    parser.add_argument("--forget", metavar="REFERENCE")
    parser.add_argument("--port", type=int, default=8010)
    args = parser.parse_args()

    DEV.mkdir(exist_ok=True)
    name = "viewing_desk_live_demo" if args.live else "viewing_desk_scripted_demo"
    password = secret_file("broker-password.txt", 9)
    postgres = LocalPostgres(DEV / "postgres").start()
    try:
        if args.reset:
            postgres.admin(f'DROP DATABASE IF EXISTS "{name}"')  # only ever one of the two demo databases above
        url = postgres.database(name)
        migrate(url)
        os.environ |= {"DATABASE_URL": url, "SECRET_KEY": secret_file("secret-key.txt", 32)}
        settings = Settings.from_env()  # live mode uses the real date unless DEMO_NOW is set
        settings = replace(settings, mode="live" if args.live else "scripted",
                           demo_now=settings.demo_now if args.live else DEMO_NOW,
                           public_url=f"http://127.0.0.1:{args.port}")
        clock = Clock(settings.demo_now)
        database = Database(settings, clock)
        if args.forget:
            print(forget(database, args.forget))
            return
        day: date | None = clock.today() + timedelta(days=1) if args.seed_slots or not args.live else None
        with database.begin() as ctx:
            seed(ctx.db, password, day)
            open_times = ctx.db.scalar(select(Slot.id).where(Slot.starts_at > clock.now()).limit(1))
        if not open_times:
            print("There are no future viewing times. Add --seed-slots to create some for tomorrow.")
        print(f"\n  Mode         {'Live AI (' + settings.model + ')' if args.live else 'Scripted demo'}"
              f"\n  Buyer chat   http://127.0.0.1:{args.port}/"
              f"\n  Broker desk  http://127.0.0.1:{args.port}/desk"
              f"\n  Sign in      {BROKER_EMAIL}, password in {DEV / 'broker-password.txt'}\n", flush=True)
        uvicorn.run(create_app(settings, clock), host="127.0.0.1", port=args.port, log_level="warning")
    finally:
        postgres.stop()


if __name__ == "__main__":
    main()
