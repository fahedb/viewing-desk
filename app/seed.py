"""Fictional homes, one broker and viewing times."""

from datetime import date, datetime, time, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import LISBON
from app.models import Broker, Listing, Slot
from app.security import hash_password

LISTINGS = [
    ("L101", "Benfica", 2, 355_000, True, "active", "Quiet street near the park, with a sunny living room."),
    ("L102", "Alvalade", 2, 395_000, True, "active", "Bright corner apartment with a balcony, close to the metro."),
    ("L103", "Estrela", 2, 375_000, False, "active", "Second floor of a traditional building near the garden."),
    ("L104", "Areeiro", 2, 415_000, True, "active", "Renovated kitchen and a separate laundry room."),
    ("L105", "Arroios", 2, 330_000, True, "sold", "Compact plan in a lively neighbourhood."),
    ("L106", "Benfica", 1, 290_000, True, "active", "One-bedroom home with a storage room."),
]
SLOTS = {"L102": ["10:00", "11:30"], "L101": ["09:00", "14:00"], "L103": ["12:00"], "L104": ["15:00"], "L106": ["16:00"]}
BROKER_EMAIL = "broker@viewingdesk.example"


def seed(db: Session, broker_password: str, viewing_day: date | None) -> None:
    broker = db.scalar(select(Broker).where(Broker.email == BROKER_EMAIL))
    if broker is None:
        broker = Broker(name="Marta", email=BROKER_EMAIL, password_hash=hash_password(broker_password))
        db.add(broker)
        for code, district, bedrooms, price, lift, status, description in LISTINGS:
            db.add(Listing(code=code, city="Lisbon", district=district, bedrooms=bedrooms, price_cents=price * 100,
                           lift=lift, status=status, description=description))
        db.flush()
    if viewing_day:
        seed_slots(db, broker, viewing_day)


def seed_slots(db: Session, broker: Broker, day: date) -> None:
    for code, times in SLOTS.items():
        listing = db.scalar(select(Listing).where(Listing.code == code))
        for value in times:
            starts = datetime.combine(day, time.fromisoformat(value), LISBON)
            if not db.scalar(select(Slot.id).where(Slot.listing_id == listing.id, Slot.starts_at == starts)):
                db.add(Slot(listing_id=listing.id, broker_id=broker.id, starts_at=starts,
                            ends_at=starts + timedelta(minutes=30)))
    db.flush()
