"""Steps in a conversation that change saved state: showing homes and times, preparing a summary, booking.

The assistant's tools and the buyer's buttons call the same functions. Only confirm() creates a booking,
and only the buyer's Confirm button reaches it.

Rows are always locked in this order, so two requests cannot wait for each other:
conversation, offer, listing, slot.
"""

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import inventory
from app.config import Clock, Settings
from app.inventory import Criteria, day_label, time_label
from app.models import (
    Alert,
    AuditEvent,
    Booking,
    BrokerTask,
    Buyer,
    Conversation,
    Listing,
    Message,
    Offer,
    Preferences,
    Slot,
)


class NotAllowed(ValueError):
    """The request is refused. The message is safe to show."""


class Paused(NotAllowed):
    """A broker is handling the conversation, so nothing automatic may change it."""

    def __init__(self):
        super().__init__("The broker is handling this conversation now.")


@dataclass(frozen=True)
class Context:
    """One database transaction and the things every step needs."""

    db: Session
    settings: Settings
    clock: Clock

    @property
    def now(self) -> datetime:
        return self.clock.now()


# --- small helpers -----------------------------------------------------------------------------------------

def lock(ctx: Context, conversation_id: int, epoch: int | None = None, automatic: bool = True) -> Conversation:
    """Lock the conversation. Automatic work stops here if a broker has taken over since it started."""
    conversation = ctx.db.scalars(select(Conversation).where(Conversation.id == conversation_id)
                                  .with_for_update(key_share=True).execution_options(populate_existing=True)).one()
    if automatic and (conversation.mode != "assistant" or (epoch is not None and conversation.epoch != epoch)):
        raise Paused()
    conversation.updated_at = ctx.now
    return conversation


def say(ctx: Context, conversation: Conversation, text: str, kind: str = "text", role: str = "assistant",
        **refs) -> Message:
    message = Message(conversation_id=conversation.id, role=role, kind=kind, text=text, refs=refs,
                      created_at=ctx.now)
    ctx.db.add(message)
    ctx.db.flush()
    return message


def audit(ctx: Context, conversation_id: int | None, actor: str, event: str, status: str = "ok",
          duration_ms: int | None = None, **data) -> None:
    ctx.db.add(AuditEvent(conversation_id=conversation_id, actor=actor, event=event, status=status,
                          duration_ms=duration_ms, data=data, created_at=ctx.now))


def alert(ctx: Context, conversation: Conversation, kind: str, text: str) -> None:
    """Queue a broker alert. It carries no buyer name, email or message text."""
    if ctx.settings.webhook_url:
        link = f"{ctx.settings.public_url}/desk/{conversation.id}"
        ctx.db.add(Alert(conversation_id=conversation.id, created_at=ctx.now,
                         payload={"kind": kind, "text": text, "link": link}))


def void_offer(ctx: Context, conversation: Conversation) -> None:
    ctx.db.execute(update(Offer).where(Offer.conversation_id == conversation.id, Offer.status == "open")
                   .values(status="void"))
    conversation.selected_slot_id = None


def open_task(ctx: Context, conversation: Conversation, reason: str, summary: str) -> bool:
    """Ask for a person. A conversation has at most one open task."""
    added = ctx.db.execute(
        insert(BrokerTask).values(conversation_id=conversation.id, reason=reason, summary=summary[:400],
                                  status="open", created_at=ctx.now)
        .on_conflict_do_nothing().returning(BrokerTask.id)).first()
    if added:
        audit(ctx, conversation.id, "system", "broker task opened", reason=reason)
        alert(ctx, conversation, reason, {
            "human_request": "A buyer asked for a person.",
            "negotiation": "A buyer wants to discuss terms.",
            "ambiguity": "A buyer's request needs a person.",
            "assistant_failed": "The assistant could not finish a reply.",
            "listing_sold": "A home with a booked viewing was marked as sold.",
        }.get(reason, "A conversation needs a person."))
    return bool(added)


# --- criteria, homes and times -----------------------------------------------------------------------------

def update_preferences(ctx: Context, conversation: Conversation, changes: dict) -> bool:
    preferences = conversation.preferences or Preferences(conversation_id=conversation.id)
    conversation.preferences = preferences
    before = Criteria.of(preferences)
    for name, value in changes.items():
        setattr(preferences, name, value)
    after = Criteria.of(preferences)
    if before == after:
        return False
    conversation.criteria_version += 1
    void_offer(ctx, conversation)
    conversation.shown_slot_ids = []
    ctx.db.flush()
    selected = conversation.selected_listing_id and ctx.db.get(Listing, conversation.selected_listing_id)
    if selected and not inventory.fits(ctx.db, after, selected):
        conversation.selected_listing_id = None
    return True


def show_homes(ctx: Context, conversation: Conversation, homes: list[Listing], total: int,
               text: str | None = None) -> Message:
    conversation.shown_listing_ids = [h.id for h in homes]
    return say(ctx, conversation, text or homes_text(total, len(homes)), "results",
               listing_ids=[h.id for h in homes], total=total, criteria=conversation.criteria_version)


def homes_text(total: int, shown: int) -> str:
    if not total:
        return "No home on our list matches all of that right now."
    if total == 1:
        return "One home matches what you asked for."
    return f"{total} homes match what you asked for" + (f". Here are the first {shown}." if total > shown else ".")


def show_times(ctx: Context, conversation: Conversation, listing: Listing, slots: list[Slot],
               text: str | None = None) -> Message:
    void_offer(ctx, conversation)
    conversation.selected_listing_id = listing.id
    conversation.shown_slot_ids = [s.id for s in slots]
    fallback = (f"These times are open for {listing.code} in {listing.district}." if slots
                else f"There are no open viewing times for {listing.code} right now.")
    return say(ctx, conversation, text or fallback, "times", listing_id=listing.id, slot_ids=[s.id for s in slots])


def eligible(ctx: Context, conversation: Conversation, code: str) -> Listing:
    listing = ctx.db.scalar(select(Listing).where(Listing.code == code))
    if listing is None:
        raise NotAllowed("There is no home with that code.")
    if listing.status != "active":
        raise NotAllowed(f"{listing.code} is no longer available.")
    if conversation.preferences and not inventory.fits(ctx.db, Criteria.of(conversation.preferences), listing):
        raise NotAllowed(f"{listing.code} does not match the buyer's current criteria.")
    return listing


def choose_slot(ctx: Context, conversation: Conversation, slot_id: int) -> Message:
    """Move to the contact form or the summary. This never books and never holds the time."""
    if slot_id not in conversation.shown_slot_ids:
        raise NotAllowed("That time was not one of the options shown.")
    slot = ctx.db.get(Slot, slot_id)
    listing = eligible(ctx, conversation, slot.listing.code)
    if slot not in inventory.open_slots(ctx.db, listing.id, ctx.now):
        return slot_lost(ctx, conversation, listing, slot)
    void_offer(ctx, conversation)
    conversation.selected_listing_id = listing.id
    conversation.selected_slot_id = slot.id
    if not conversation.buyer.has_contact:
        return say(ctx, conversation, "Who should the broker expect? I need a first name and an email address "
                   "before I can show the summary.", "contact")
    offer = Offer(token=secrets.token_urlsafe(32), conversation_id=conversation.id, listing_id=listing.id,
                  slot_id=slot.id, criteria_version=conversation.criteria_version,
                  expires_at=ctx.now + timedelta(minutes=ctx.settings.offer_minutes))
    ctx.db.add(offer)
    ctx.db.flush()
    return say(ctx, conversation, "Please check the details. Nothing is booked until you press Confirm viewing.",
               "review", offer_id=offer.id)


def save_contact(ctx: Context, conversation: Conversation, first_name: str, email: str) -> None:
    conversation.buyer.first_name, conversation.buyer.email = first_name, email
    audit(ctx, conversation.id, "buyer", "contact details saved")
    if conversation.selected_slot_id:
        choose_slot(ctx, conversation, conversation.selected_slot_id)


def slot_lost(ctx: Context, conversation: Conversation, listing: Listing, slot: Slot) -> Message:
    others = inventory.open_slots(ctx.db, listing.id, ctx.now)
    text = "That time was just taken. " + (
        "Your details are saved, so you can pick another time." if others
        else f"{listing.code} has no other open times. I can look at the other homes with you.")
    return show_times(ctx, conversation, listing, others, text)


# --- booking -----------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class Outcome:
    booked: bool
    problem: str = ""  # taken, expired, sold, changed, cancelled


def confirm(ctx: Context, conversation_id: int, token: str) -> Outcome:
    """Book the offered time once. Repeating the same request returns the first result."""
    db = ctx.db
    conversation = lock(ctx, conversation_id, automatic=False)
    offer = db.scalar(select(Offer).where(Offer.token == token, Offer.conversation_id == conversation_id)
                      .with_for_update())
    if offer is None:
        raise LookupError("No such offer.")
    existing = db.scalar(select(Booking).where(Booking.offer_id == offer.id))
    if existing:
        return Outcome(existing.status == "booked", "" if existing.status == "booked" else "cancelled")
    if conversation.mode != "assistant":
        raise Paused()
    if offer.status != "open" or offer.criteria_version != conversation.criteria_version:
        return Outcome(False, "changed")

    listing = db.scalar(select(Listing).where(Listing.id == offer.listing_id).with_for_update())
    slot = db.scalar(select(Slot).where(Slot.id == offer.slot_id).with_for_update())
    if listing.status != "active":
        void_offer(ctx, conversation)
        conversation.selected_listing_id = None
        homes, total = inventory.search(db, Criteria.of(conversation.preferences)) \
            if conversation.preferences and not Criteria.of(conversation.preferences).missing() else ([], 0)
        text = f"{listing.code} was just marked as sold, so nothing was booked." + (
            " These homes still match." if homes else "")
        show_homes(ctx, conversation, homes, total, text)
        audit(ctx, conversation.id, "buyer", "viewing refused", "refused", reason="sold", listing=listing.code)
        return Outcome(False, "sold")
    if ctx.now >= offer.expires_at:
        show_times(ctx, conversation, listing, inventory.open_slots(db, listing.id, ctx.now),
                   "That summary expired, so nothing was booked. Please pick a time again.")
        audit(ctx, conversation.id, "buyer", "viewing refused", "refused", reason="expired", listing=listing.code)
        return Outcome(False, "expired")
    if not conversation.buyer.has_contact:
        raise NotAllowed("A first name and an email address are needed first.")

    booking = None
    if slot in inventory.open_slots(db, listing.id, ctx.now):
        try:
            with db.begin_nested():  # the database has the last word on double bookings
                booking = Booking(reference=new_reference(), offer_id=offer.id, conversation_id=conversation.id,
                                  listing_id=listing.id, slot_id=slot.id, broker_id=slot.broker_id,
                                  starts_at=slot.starts_at, ends_at=slot.ends_at, created_at=ctx.now)
                db.add(booking)
        except IntegrityError:
            booking = None
    if booking is None:
        slot_lost(ctx, conversation, listing, slot)
        audit(ctx, conversation.id, "buyer", "viewing refused", "refused", reason="taken", listing=listing.code)
        return Outcome(False, "taken")

    offer.status = "accepted"
    conversation.selected_slot_id = None
    say(ctx, conversation, "Your viewing is confirmed.", "receipt", booking_id=booking.id)
    audit(ctx, conversation.id, "buyer", "viewing booked", listing=listing.code, reference=booking.reference)
    alert(ctx, conversation, "viewing_booked",
          f"Viewing {booking.reference}: {listing.code}, {day_label(slot.starts_at)} at {time_label(slot.starts_at)}.")
    return Outcome(True)


def new_reference() -> str:
    return "VD-" + "".join(secrets.choice("ABCDEFGHJKMNPQRSTUVWXYZ23456789") for _ in range(6))


# --- broker actions ---------------------------------------------------------------------------------------

def hand_over(ctx: Context, conversation: Conversation, reason: str, summary: str) -> None:
    """The assistant or a rule asks for a person and stops replying."""
    open_task(ctx, conversation, reason, summary)
    void_offer(ctx, conversation)
    conversation.mode = "broker"
    conversation.epoch += 1
    say(ctx, conversation, "I've passed this to the broker. They will reply here, and I'll stay out of the way "
        "until then.", "handoff")


def take_over(ctx: Context, conversation: Conversation, broker_name: str) -> None:
    if conversation.mode != "broker":
        conversation.mode = "broker"
        conversation.epoch += 1
        void_offer(ctx, conversation)
        say(ctx, conversation, f"{broker_name} joined the conversation.", "notice", "system")
        audit(ctx, conversation.id, "broker", "took over")


def broker_reply(ctx: Context, conversation: Conversation, text: str) -> None:
    if conversation.mode != "broker":
        raise NotAllowed("Take over the conversation before replying.")
    say(ctx, conversation, text, role="broker")
    audit(ctx, conversation.id, "broker", "replied")


def close_task(ctx: Context, conversation: Conversation) -> None:
    closed = ctx.db.execute(update(BrokerTask).where(
        BrokerTask.conversation_id == conversation.id, BrokerTask.status == "open").values(status="done")).rowcount
    if closed:
        audit(ctx, conversation.id, "broker", "task closed")


def resume(ctx: Context, conversation: Conversation) -> None:
    if conversation.mode != "assistant":
        close_task(ctx, conversation)
        conversation.mode = "assistant"
        conversation.epoch += 1
        say(ctx, conversation, "The assistant is back. You can keep writing here.", "notice", "system")
        audit(ctx, conversation.id, "broker", "resumed the assistant")


def mark_sold(ctx: Context, code: str) -> int:
    """Stop new bookings for a home and put its booked viewings in front of the broker."""
    listing = ctx.db.scalar(select(Listing).where(Listing.code == code).with_for_update())
    if listing is None:
        raise LookupError("No such listing.")
    if listing.status == "sold":
        return 0
    listing.status = "sold"
    audit(ctx, None, "broker", "marked as sold", listing=code)
    # The listing lock means a booking either finished before this point and is found here, or will be refused.
    affected = ctx.db.scalars(select(Conversation).join(Booking, Booking.conversation_id == Conversation.id).where(
        Booking.listing_id == listing.id, Booking.status == "booked", Booking.starts_at > ctx.now).distinct()).all()
    for conversation in affected:
        open_task(ctx, conversation, "listing_sold", f"{code} was marked as sold and this buyer has a viewing booked.")
    return len(affected)


def new_conversation(ctx: Context, token_hash: str) -> Conversation:
    buyer = Buyer(token_hash=token_hash, created_at=ctx.now)
    ctx.db.add(buyer)
    ctx.db.flush()
    conversation = Conversation(buyer_id=buyer.id, created_at=ctx.now, updated_at=ctx.now)
    conversation.preferences = Preferences()
    ctx.db.add(conversation)
    ctx.db.flush()
    say(ctx, conversation, "Hello! Tell me what kind of home you're looking for in Lisbon, and I'll check what we "
        "have and when you can see it.")
    return conversation


