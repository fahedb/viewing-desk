"""Database tables. migrations/ creates them, and a test checks that the two agree."""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, ExcludeConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

Time = DateTime(timezone=True)


class Base(DeclarativeBase):
    pass


class Broker(Base):
    __tablename__ = "brokers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    email: Mapped[str] = mapped_column(String(254), unique=True)
    password_hash: Mapped[str] = mapped_column(String(200))


class BrokerSession(Base):
    __tablename__ = "broker_sessions"
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    broker_id: Mapped[int] = mapped_column(ForeignKey("brokers.id"))
    expires_at: Mapped[datetime] = mapped_column(Time)


class Buyer(Base):
    __tablename__ = "buyers"
    id: Mapped[int] = mapped_column(primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    first_name: Mapped[str | None] = mapped_column(String(60))
    email: Mapped[str | None] = mapped_column(String(254))
    created_at: Mapped[datetime] = mapped_column(Time)

    @property
    def has_contact(self) -> bool:
        return bool(self.first_name and self.email)


class Listing(Base):
    __tablename__ = "listings"
    __table_args__ = (CheckConstraint("status IN ('active', 'sold')", name="listings_status"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(10), unique=True)
    city: Mapped[str] = mapped_column(String(60))
    district: Mapped[str] = mapped_column(String(60))
    bedrooms: Mapped[int]
    price_cents: Mapped[int] = mapped_column(BigInteger)
    lift: Mapped[bool]
    status: Mapped[str] = mapped_column(String(10))
    description: Mapped[str] = mapped_column(String(500))


class Slot(Base):
    __tablename__ = "slots"
    __table_args__ = (UniqueConstraint("listing_id", "starts_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    broker_id: Mapped[int] = mapped_column(ForeignKey("brokers.id"))
    starts_at: Mapped[datetime] = mapped_column(Time)
    ends_at: Mapped[datetime] = mapped_column(Time)
    listing: Mapped[Listing] = relationship()


class Conversation(Base):
    __tablename__ = "conversations"
    __table_args__ = (CheckConstraint("mode IN ('assistant', 'broker')", name="conversations_mode"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    buyer_id: Mapped[int] = mapped_column(ForeignKey("buyers.id", ondelete="CASCADE"), unique=True)
    mode: Mapped[str] = mapped_column(String(10), default="assistant")
    # Goes up whenever the broker takes over or resumes. A turn that started under an older number may not write.
    epoch: Mapped[int] = mapped_column(default=0)
    # Goes up whenever the buyer's criteria change. Offers made under an older number are void.
    criteria_version: Mapped[int] = mapped_column(default=0)
    shown_listing_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), default=list)
    shown_slot_ids: Mapped[list[int]] = mapped_column(ARRAY(BigInteger), default=list)
    selected_listing_id: Mapped[int | None] = mapped_column(ForeignKey("listings.id"))
    selected_slot_id: Mapped[int | None] = mapped_column(ForeignKey("slots.id"))
    created_at: Mapped[datetime] = mapped_column(Time)
    updated_at: Mapped[datetime] = mapped_column(Time)
    buyer: Mapped[Buyer] = relationship()
    preferences: Mapped["Preferences"] = relationship(cascade="all, delete-orphan")


class Preferences(Base):
    __tablename__ = "preferences"
    conversation_id: Mapped[int] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), primary_key=True)
    city: Mapped[str | None] = mapped_column(String(60))
    district: Mapped[str | None] = mapped_column(String(60))
    max_price_cents: Mapped[int | None] = mapped_column(BigInteger)
    bedrooms: Mapped[int | None]
    bedrooms_or_more: Mapped[bool] = mapped_column(default=False)
    lift_required: Mapped[bool] = mapped_column(default=False)


class Message(Base):
    __tablename__ = "messages"
    __table_args__ = (UniqueConstraint("conversation_id", "client_message_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(10))  # buyer, assistant, broker, system
    kind: Mapped[str] = mapped_column(String(12), default="text")
    text: Mapped[str] = mapped_column(String(2000))
    refs: Mapped[dict] = mapped_column(JSONB, default=dict)  # record IDs only; details are read when shown
    client_message_id: Mapped[str | None] = mapped_column(String(64))
    turn_status: Mapped[str | None] = mapped_column(String(10))  # pending, done, failed
    created_at: Mapped[datetime] = mapped_column(Time)


class Offer(Base):
    """A booking summary waiting for the buyer's Confirm button. It does not hold the time."""

    __tablename__ = "offers"
    __table_args__ = (
        CheckConstraint("status IN ('open', 'accepted', 'void')", name="offers_status"),
        Index("offers_one_open", "conversation_id", unique=True, postgresql_where=text("status = 'open'")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    token: Mapped[str] = mapped_column(String(43), unique=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    slot_id: Mapped[int] = mapped_column(ForeignKey("slots.id"))
    criteria_version: Mapped[int]
    status: Mapped[str] = mapped_column(String(10), default="open")
    expires_at: Mapped[datetime] = mapped_column(Time)
    listing: Mapped[Listing] = relationship()
    slot: Mapped[Slot] = relationship()


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("status IN ('booked', 'cancelled')", name="bookings_status"),
        Index("bookings_one_per_slot", "slot_id", unique=True, postgresql_where=text("status = 'booked'")),
        # One broker cannot be in two places. The int4range trick avoids needing the btree_gist extension.
        ExcludeConstraint(
            (text("int4range(broker_id, broker_id, '[]')"), "&&"),
            (text("tstzrange(starts_at, ends_at)"), "&&"),
            where=text("status = 'booked'"), using="gist", name="bookings_no_overlap"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    reference: Mapped[str] = mapped_column(String(12), unique=True)
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id", ondelete="CASCADE"), unique=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    listing_id: Mapped[int] = mapped_column(ForeignKey("listings.id"))
    slot_id: Mapped[int] = mapped_column(ForeignKey("slots.id"))
    broker_id: Mapped[int] = mapped_column(ForeignKey("brokers.id"))
    starts_at: Mapped[datetime] = mapped_column(Time)
    ends_at: Mapped[datetime] = mapped_column(Time)
    status: Mapped[str] = mapped_column(String(10), default="booked")
    created_at: Mapped[datetime] = mapped_column(Time)
    listing: Mapped[Listing] = relationship()


class BrokerTask(Base):
    __tablename__ = "broker_tasks"
    __table_args__ = (
        Index("broker_tasks_one_open", "conversation_id", unique=True, postgresql_where=text("status = 'open'")),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    reason: Mapped[str] = mapped_column(String(20))
    summary: Mapped[str] = mapped_column(String(400))
    status: Mapped[str] = mapped_column(String(10), default="open")
    created_at: Mapped[datetime] = mapped_column(Time)


class AuditEvent(Base):
    """What happened, without message text, contact details or model reasoning."""

    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int | None] = mapped_column(
        ForeignKey("conversations.id", ondelete="CASCADE"), index=True)
    actor: Mapped[str] = mapped_column(String(10))
    event: Mapped[str] = mapped_column(String(60))
    status: Mapped[str] = mapped_column(String(10), default="ok")
    duration_ms: Mapped[int | None]
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(Time)


class Alert(Base):
    """A broker alert waiting to be sent to n8n. Saved in the same transaction as the event it reports."""

    __tablename__ = "alerts"
    id: Mapped[int] = mapped_column(primary_key=True)
    conversation_id: Mapped[int] = mapped_column(ForeignKey("conversations.id", ondelete="CASCADE"))
    payload: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending, sent, failed
    attempts: Mapped[int] = mapped_column(default=0)
    created_at: Mapped[datetime] = mapped_column(Time)
