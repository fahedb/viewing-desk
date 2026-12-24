"""Reads homes and viewing times. Every fact shown to a buyer comes from here."""

from dataclasses import dataclass, replace
from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.config import LISBON
from app.models import Booking, Listing, Preferences, Slot

PARTS = {"any": (0, 24), "morning": (0, 12), "afternoon": (12, 18), "evening": (18, 24)}


@dataclass(frozen=True)
class Criteria:
    city: str | None = None
    district: str | None = None
    max_price_cents: int | None = None
    bedrooms: int | None = None
    bedrooms_or_more: bool = False
    lift_required: bool = False

    @classmethod
    def of(cls, p: Preferences) -> "Criteria":
        return cls(p.city, p.district, p.max_price_cents, p.bedrooms, p.bedrooms_or_more, p.lift_required)

    def missing(self) -> list[str]:
        needed = {"city": self.city, "maximum budget": self.max_price_cents, "number of bedrooms": self.bedrooms}
        return [name for name, value in needed.items() if value is None]

    def conditions(self) -> list:
        rules = [Listing.status == "active"]
        if self.city:
            rules.append(func.lower(Listing.city) == self.city.lower())
        if self.district:
            rules.append(func.lower(Listing.district) == self.district.lower())
        if self.max_price_cents is not None:
            rules.append(Listing.price_cents <= self.max_price_cents)
        if self.bedrooms is not None:
            rules.append(Listing.bedrooms >= self.bedrooms if self.bedrooms_or_more
                         else Listing.bedrooms == self.bedrooms)
        if self.lift_required:
            rules.append(Listing.lift.is_(True))
        return rules


def search(db: Session, criteria: Criteria, limit: int = 3) -> tuple[list[Listing], int]:
    rules = criteria.conditions()
    homes = db.scalars(select(Listing).where(*rules).order_by(Listing.price_cents, Listing.code).limit(limit)).all()
    return list(homes), db.scalar(select(func.count()).select_from(Listing).where(*rules))


def fits(db: Session, criteria: Criteria, listing: Listing) -> bool:
    return db.scalar(select(func.count()).select_from(Listing)
                     .where(*criteria.conditions(), Listing.id == listing.id)) == 1


def refinement(db: Session, criteria: Criteria) -> dict | None:
    """The first single change that would find a home. The buyer decides whether to make it."""
    without_limit, _ = search(db, replace(criteria, max_price_cents=None), 1)
    if without_limit:
        return {"change": "raise the maximum budget", "to_eur": without_limit[0].price_cents // 100}
    if criteria.lift_required and search(db, replace(criteria, lift_required=False), 1)[1]:
        return {"change": "accept homes without a lift"}
    if criteria.district and search(db, replace(criteria, district=None), 1)[1]:
        return {"change": f"look in all of {criteria.city}, not only {criteria.district}"}
    if criteria.bedrooms is not None:
        others = db.scalars(select(Listing.bedrooms).where(*replace(criteria, bedrooms=None).conditions())
                            .order_by(func.abs(Listing.bedrooms - criteria.bedrooms)).limit(1)).first()
        if others is not None:
            return {"change": "change the number of bedrooms", "to_bedrooms": others}
    return None


def reason(listing: Listing, criteria: Criteria) -> str:
    parts = [f"{listing.bedrooms} bedroom{'' if listing.bedrooms == 1 else 's'}"]
    if criteria.lift_required and listing.lift:
        parts.append("has the lift you need")
    if fit := budget_fit(listing, criteria):
        parts.append(fit[0].lower() + fit[1:])
    return ", ".join(parts)


def budget_fit(listing: Listing, criteria: Criteria) -> str | None:
    if criteria.max_price_cents is None:
        return None
    gap = criteria.max_price_cents - listing.price_cents
    return f"{money(gap)} under your limit" if gap > 0 else "Exactly at your limit"


def open_slots(db: Session, listing_id: int, now: datetime, day: date | None = None,
               part: str = "any") -> list[Slot]:
    """Future times for this home that do not clash with any of the broker's booked viewings."""
    booking = aliased(Booking)
    taken = select(booking.id).where(
        booking.status == "booked", booking.broker_id == Slot.broker_id,
        booking.starts_at < Slot.ends_at, booking.ends_at > Slot.starts_at)
    slots = db.scalars(select(Slot).join(Listing).where(
        Slot.listing_id == listing_id, Listing.status == "active", Slot.starts_at > now, ~taken.exists()
    ).order_by(Slot.starts_at)).all()
    first, last = PARTS[part]
    return [s for s in slots
            if (day is None or local(s.starts_at).date() == day) and first <= local(s.starts_at).hour < last]


def local(moment: datetime) -> datetime:
    return moment.astimezone(LISBON)


def money(cents: int) -> str:
    return f"€{cents // 100:,}"


def day_label(moment: datetime) -> str:
    moment = local(moment)
    return f"{moment:%A, %B} {moment.day}, {moment.year}"


def time_label(moment: datetime) -> str:
    return f"{local(moment):%H:%M}"
