"""Turns saved records into what the two screens show. Prices, times and statuses are read fresh each time."""

import hashlib
from dataclasses import dataclass
from pathlib import Path

from fastapi.templating import Jinja2Templates
from jinja2 import Environment, FileSystemLoader
from sqlalchemy import func, select

from app import inventory
from app.flow import Context
from app.inventory import Criteria, day_label, money, time_label
from app.models import (
    AuditEvent,
    Booking,
    Broker,
    BrokerTask,
    Buyer,
    Conversation,
    Listing,
    Message,
    Offer,
    Slot,
)

templates = Jinja2Templates(env=Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"),
                                            autoescape=True, trim_blocks=True, lstrip_blocks=True))
templates.env.filters.update(money=money, day=lambda moment: day_label(moment).rsplit(",", 1)[0], time=time_label)
templates.env.globals["front"] = lambda listing: listing.id % 6

REASONS = {"human_request": "Asked for a person", "negotiation": "Wants to discuss terms",
           "ambiguity": "Request is unclear", "assistant_failed": "Assistant could not reply",
           "listing_sold": "Booked home was sold"}
INTERACTIVE = ("results", "times", "contact", "review", "receipt")


def fragment(name: str, **values) -> str:
    return templates.env.get_template(name).render(**values)


def digest(text: str) -> str:
    return hashlib.sha1(text.encode(), usedforsecurity=False).hexdigest()[:16]


def thread(ctx: Context, conversation: Conversation, viewer: str) -> list[dict]:
    """Every message as HTML with a digest, so the page replaces only what changed."""
    messages = ctx.db.scalars(select(Message).where(Message.conversation_id == conversation.id)
                              .order_by(Message.id)).all()
    last = {kind: m.id for m in messages for kind in ([m.kind, "any"] if m.kind in INTERACTIVE else [])}
    live = viewer == "buyer" and conversation.mode == "assistant"
    broker = ctx.db.scalar(select(Broker.name).limit(1))
    shown = []
    for m in messages:
        latest = live and m.id == last.get("any")
        details = _details(ctx, conversation, m, latest, live and m.id == last.get("results"))
        html = fragment("_message.html", m=m, viewer=viewer, broker=broker, **details)
        shown.append({"id": m.id, "digest": digest(html), "html": html})
    return shown


def _details(ctx: Context, conversation: Conversation, m: Message, latest: bool, latest_results: bool) -> dict:
    db = ctx.db
    if m.kind == "results":
        criteria = Criteria.of(conversation.preferences)
        homes = [db.get(Listing, i) for i in m.refs["listing_ids"]]
        current = m.refs["criteria"] == conversation.criteria_version
        return {"homes": [{"listing": h, "position": n, "fit": inventory.budget_fit(h, criteria) if current else None,
                           "can_choose": latest_results and current and h.status == "active"}
                          for n, h in enumerate(homes, 1)]}
    if m.kind == "times":
        listing = db.get(Listing, m.refs["listing_id"])
        open_ids = {s.id for s in inventory.open_slots(db, listing.id, ctx.now)} if latest else set()
        days: dict[str, list] = {}
        for slot in (db.get(Slot, i) for i in m.refs["slot_ids"]):
            days.setdefault(templates.env.filters["day"](slot.starts_at), []).append({"slot": slot, "open": slot.id in open_ids})
        return {"listing": listing, "days": days, "active": latest}
    if m.kind == "contact":
        return {"active": latest and not conversation.buyer.has_contact, "buyer": conversation.buyer}
    if m.kind == "review":
        offer = db.get(Offer, m.refs["offer_id"])
        state = offer.status
        if state == "open" and ctx.now >= offer.expires_at:
            state = "expired"
        return {"offer": offer, "state": state, "active": latest and state in ("open", "expired"),
                "buyer": conversation.buyer}
    if m.kind == "receipt":
        return {"booking": db.get(Booking, m.refs["booking_id"]), "buyer": conversation.buyer}
    return {}


def buyer_state(ctx: Context, conversation: Conversation) -> dict:
    messages = thread(ctx, conversation, "buyer")
    cities = ctx.db.scalars(select(Listing.city).distinct().order_by(Listing.city)).all()
    criteria = fragment("_criteria.html", c=Criteria.of(conversation.preferences), cities=cities,
                        locked=conversation.mode != "assistant")
    asked = ctx.db.scalar(select(func.count()).select_from(Message).where(
        Message.conversation_id == conversation.id, Message.role == "buyer"))
    return {"messages": messages, "criteria": criteria, "mode": conversation.mode, "started": asked > 0}


# --- broker desk -------------------------------------------------------------------------------------------

@dataclass
class Lead:
    conversation: Conversation
    buyer: Buyer
    criteria: Criteria
    task: BrokerTask | None
    bookings: list[Booking]
    last: str

    @property
    def name(self) -> str:
        return self.buyer.first_name or f"Visitor {self.conversation.id}"

    @property
    def progress(self) -> str:
        if self.bookings:
            return "Viewing booked"
        if self.conversation.selected_listing_id:
            return "Choosing a time"
        return "Looking at homes" if self.conversation.shown_listing_ids else "New inquiry"


def leads(ctx: Context) -> list[Lead]:
    """Conversations where the buyer wrote something. Those waiting for a person come first."""
    db = ctx.db
    last = dict(db.execute(select(Message.conversation_id, func.max(Message.id)).where(Message.role == "buyer")
                           .group_by(Message.conversation_id)).all())
    texts = dict(db.execute(select(Message.conversation_id, Message.text).where(Message.id.in_(last.values()))).all())
    tasks = {t.conversation_id: t for t in db.scalars(select(BrokerTask).where(BrokerTask.status == "open"))}
    bookings: dict[int, list] = {}
    for b in db.scalars(select(Booking).where(Booking.status == "booked").order_by(Booking.starts_at)):
        bookings.setdefault(b.conversation_id, []).append(b)
    found = [Lead(c, c.buyer, Criteria.of(c.preferences), tasks.get(c.id), bookings.get(c.id, []), texts[c.id])
             for c in db.scalars(select(Conversation).where(Conversation.id.in_(last)))]
    return sorted(found, key=lambda lead: (lead.task is None, -last[lead.conversation.id]))


def desk_state(ctx: Context, conversation_id: int | None) -> dict:
    db = ctx.db
    everyone = leads(ctx)
    counts = {"waiting": sum(1 for lead in everyone if lead.task),
              "upcoming": sum(1 for lead in everyone for b in lead.bookings if b.starts_at > ctx.now),
              "all": len(everyone)}
    state = {"queue": fragment("_queue.html", leads=everyone, counts=counts, current=conversation_id, reasons=REASONS)}
    listings = db.scalars(select(Listing).order_by(Listing.code)).all()
    visits = dict(db.execute(select(Booking.listing_id, func.count()).where(
        Booking.status == "booked", Booking.starts_at > ctx.now).group_by(Booking.listing_id)).all())
    state["homes"] = fragment("_homes.html", listings=listings, visits=visits)
    lead = next((lead for lead in everyone if lead.conversation.id == conversation_id), None)
    if lead is None:
        return state
    events = db.scalars(select(AuditEvent).where(AuditEvent.conversation_id == conversation_id)
                        .order_by(AuditEvent.id)).all()
    selected = lead.conversation.selected_listing_id and db.get(Listing, lead.conversation.selected_listing_id)
    return state | {
        "messages": thread(ctx, lead.conversation, "broker"),
        "mode": lead.conversation.mode,
        "header": fragment("_lead_header.html", lead=lead, reasons=REASONS),
        "facts": fragment("_facts.html", lead=lead, selected=selected),
        "activity": fragment("_activity.html", events=events),
    }
