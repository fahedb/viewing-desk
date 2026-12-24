"""Runs the assistant's tool calls and publishes its reply.

The model only proposes. Each call is checked against the contract, runs in its own transaction, and first
confirms that no broker has taken over since the turn began. No tool can create a booking.
"""

import time
from collections.abc import Callable

from pydantic import ValidationError

from app import flow, inventory
from app.agent.contract import TOOLS, Call, Reply, Result, Step
from app.agent.guard import Facts, problem_with
from app.config import LISBON
from app.db import Database
from app.flow import Context, NotAllowed
from app.inventory import Criteria
from app.models import Booking, Conversation, Listing, Message, Offer, Slot
from app.security import redact


def describe(listing: Listing) -> dict:
    return {"code": listing.code, "city": listing.city, "district": listing.district, "bedrooms": listing.bedrooms,
            "price_eur": listing.price_cents // 100, "lift": listing.lift, "status": listing.status}


def describe_slot(slot: Slot | Booking) -> dict:
    return {"day": inventory.day_label(slot.starts_at), "time": inventory.time_label(slot.starts_at)}


def snapshot(ctx: Context, conversation: Conversation) -> dict:
    """What the assistant knows about this buyer. It says whether contact details exist, never what they are."""
    criteria = Criteria.of(conversation.preferences)
    homes = [ctx.db.get(Listing, i) for i in conversation.shown_listing_ids]
    slots = [ctx.db.get(Slot, i) for i in conversation.shown_slot_ids]
    selected = conversation.selected_listing_id and ctx.db.get(Listing, conversation.selected_listing_id)
    bookings = ctx.db.query(Booking).filter_by(conversation_id=conversation.id, status="booked").all()
    offer = ctx.db.query(Offer).filter_by(conversation_id=conversation.id, status="open").first()
    now = ctx.now.astimezone(LISBON)
    return {
        "today": now.date().isoformat(), "weekday": f"{now:%A}", "local_time": f"{now:%H:%M}",
        "criteria": {"city": criteria.city, "district": criteria.district,
                     "max_price_eur": criteria.max_price_cents and criteria.max_price_cents // 100,
                     "bedrooms": criteria.bedrooms, "bedrooms_or_more": criteria.bedrooms_or_more,
                     "lift_required": criteria.lift_required},
        "missing": criteria.missing(),
        "shown_homes": [{"position": n, **describe(h)} for n, h in enumerate(homes, 1)],
        "shown_times": [{"slot_id": s.id, "home": s.listing.code, **describe_slot(s)} for s in slots],
        "selected_home": selected.code if selected else None,
        "awaiting_confirm_button": bool(offer and offer.expires_at > ctx.now),
        "contact_details_saved": conversation.buyer.has_contact,
        "booked_viewings": [{"home": b.listing.code, "reference": b.reference, **describe_slot(b)} for b in bookings],
    }


class Toolbox:
    def __init__(self, database: Database, conversation_id: int, epoch: int, message_id: int, buyer_text: str,
                 facts: Facts):
        self.database, self.conversation_id, self.epoch = database, conversation_id, epoch
        self.message_id, self.buyer_text, self.facts = message_id, buyer_text, facts
        self.found: tuple[list[int], int] | None = None  # homes from this turn's search, and the total
        self.times: tuple[int, list[int]] | None = None  # home and times from this turn's lookup
        self.finished = False

    def run(self, call: Call) -> Result:
        started = time.perf_counter()
        data: dict = {}
        try:
            if call.name not in TOOLS:
                raise NotAllowed("There is no such tool.")
            values = TOOLS[call.name].model.model_validate(call.input)
            action: Callable = getattr(self, call.name)
            with self.database.begin() as ctx:
                conversation = flow.lock(ctx, self.conversation_id, self.epoch)
                content, data = action(ctx, conversation, values)
                if self.finished:
                    self._finish(ctx)
        except ValidationError as exc:
            fields = ", ".join(sorted({".".join(map(str, e["loc"])) or "input" for e in exc.errors()}))
            result = Result(call.id, {"error": f"Invalid input: {fields}."}, True)
        except flow.Paused:
            self._log(call.name, "stopped", started, {"reason": "broker took over"})
            raise
        except NotAllowed as exc:
            result = Result(call.id, {"error": str(exc)}, True)
        else:
            result = Result(call.id, content)
        self._log(call.name if call.name in TOOLS else "unknown tool", "refused" if result.is_error else "ok", started,
                  {"error": result.content["error"]} if result.is_error else data)
        return result

    def _log(self, name: str, status: str, started: float, data: dict) -> None:
        with self.database.begin() as ctx:
            flow.audit(ctx, self.conversation_id, "assistant", f"tool: {name}", status,
                       int((time.perf_counter() - started) * 1000), turn=self.message_id, **data)

    def _finish(self, ctx: Context, status: str = "done") -> None:
        ctx.db.get(Message, self.message_id).turn_status = status

    # --- tools. Each returns what the model sees, and what the activity log keeps. ---

    def get_context(self, ctx: Context, conversation: Conversation, _) -> tuple[dict, dict]:
        return snapshot(ctx, conversation), {}

    def update_preferences(self, ctx: Context, conversation: Conversation, values) -> tuple[dict, dict]:
        if squash(values.evidence) not in squash(self.buyer_text):
            raise NotAllowed("The evidence must be copied from the buyer's latest message.")
        changes = values.model_dump(exclude_none=True, exclude={"evidence", "clear", "max_price_eur"})
        if values.max_price_eur is not None:
            if not 10_000 <= values.max_price_eur <= 50_000_000:
                raise NotAllowed("That budget is outside the range for a home purchase. Ask the buyer to clarify.")
            changes["max_price_cents"] = values.max_price_eur * 100
        if values.bedrooms is not None:
            if not 0 <= values.bedrooms <= 20:
                raise NotAllowed("That number of bedrooms is not realistic. Ask the buyer to clarify.")
            changes.setdefault("bedrooms_or_more", False)
        for name in values.clear or []:
            changes[name] = None if name == "district" else False
        changed = flow.update_preferences(ctx, conversation, changes)
        if changed:
            self.found = self.times = None
        saved = snapshot(ctx, conversation)
        return ({"changed": changed, "criteria": saved["criteria"], "missing": saved["missing"]},
                {"fields": sorted(changes), "changed": changed})

    def search_properties(self, ctx: Context, conversation: Conversation, _) -> tuple[dict, dict]:
        criteria = Criteria.of(conversation.preferences)
        if criteria.missing():
            raise NotAllowed(f"Ask the buyer first. Missing: {', '.join(criteria.missing())}.")
        homes, total = inventory.search(ctx.db, criteria)
        self.found = ([h.id for h in homes], total)
        self.facts.add_homes(homes, criteria.max_price_cents)
        content = {"total": total, "homes": [
            {"position": n, **describe(h), "why_it_fits": inventory.reason(h, criteria), "description": h.description}
            for n, h in enumerate(homes, 1)]}
        if not total:
            content["suggestion"] = suggestion = inventory.refinement(ctx.db, criteria)
            if suggestion and "to_eur" in suggestion:
                self.facts.amounts.add(suggestion["to_eur"])
        return content, {"listings": [h.code for h in homes], "total": total}

    def get_viewing_slots(self, ctx: Context, conversation: Conversation, values) -> tuple[dict, dict]:
        listing = flow.eligible(ctx, conversation, values.listing_code.upper())
        self.facts.add_homes([listing])
        slots = inventory.open_slots(ctx.db, listing.id, ctx.now, values.day, values.part_of_day)
        content = {"home": listing.code, "slots": [{"slot_id": s.id, **describe_slot(s)} for s in slots]}
        if not slots:
            others = inventory.open_slots(ctx.db, listing.id, ctx.now)
            self.facts.add_slots(others)
            content["other_open_times"] = [describe_slot(s) for s in others[:4]]
        self.facts.add_slots(slots)
        self.times = (listing.id, [s.id for s in slots]) if slots else None
        conversation.selected_listing_id = listing.id
        return content, {"listings": [listing.code], "slots": [s.id for s in slots]}

    def prepare_viewing(self, ctx: Context, conversation: Conversation, values) -> tuple[dict, dict]:
        slot = ctx.db.get(Slot, values.slot_id)
        if slot is None or slot.listing.code != values.listing_code.upper():
            raise NotAllowed("That time does not belong to that home.")
        if self.times and slot.id in self.times[1]:  # looked up this turn; the buyer named the time directly
            conversation.shown_slot_ids = self.times[1]
        shown = flow.choose_slot(ctx, conversation, slot.id)
        self.finished = True
        return {"shown": shown.kind}, {"listings": [slot.listing.code], "slots": [slot.id], "shown": shown.kind}

    def request_broker(self, ctx: Context, conversation: Conversation, values) -> tuple[dict, dict]:
        flow.hand_over(ctx, conversation, values.reason, redact(values.summary, conversation.buyer.first_name))
        self.finished = True
        return {"handed_over": True}, {"reason": values.reason}

    # --- the final reply ---

    def publish(self, reply: Reply) -> str | None:
        """Show the reply, or return why it can't be shown."""
        if reply.kind == "results" and not (self.found and self.found[0]):
            return "There are no homes from a search in this turn to show."
        if reply.kind == "times" and not self.times:
            return "There are no viewing times from a lookup in this turn to show."
        if problem := problem_with(reply.text, self.facts):
            return problem
        self._show(reply.kind, reply.text)
        return None

    def publish_own_words(self) -> bool:
        """Show this turn's records with the application's wording, after the model's text was refused twice."""
        kind = "times" if self.times else "results" if self.found and self.found[0] else None
        if kind:
            self._show(kind, None)
        return bool(kind)

    def _show(self, kind: str, text: str | None) -> None:
        with self.database.begin() as ctx:
            conversation = flow.lock(ctx, self.conversation_id, self.epoch)
            if kind == "results":
                flow.show_homes(ctx, conversation, [ctx.db.get(Listing, i) for i in self.found[0]], self.found[1], text)
            elif kind == "times":
                flow.show_times(ctx, conversation, ctx.db.get(Listing, self.times[0]),
                                [ctx.db.get(Slot, i) for i in self.times[1]], text)
            else:
                flow.say(ctx, conversation, text, kind)
            self._finish(ctx)

    def log_model(self, step: Step, duration_ms: int) -> None:
        with self.database.begin() as ctx:
            flow.audit(ctx, self.conversation_id, "assistant", "model answer" if step.usage else "script step", "ok", duration_ms,
                       turn=self.message_id, tool_calls=len(step.calls), **step.usage)

    def give_up(self, reason: str) -> None:
        """Keep what was saved, tell the buyer honestly and ask for a person once."""
        with self.database.begin() as ctx:
            conversation = flow.lock(ctx, self.conversation_id, self.epoch)
            flow.open_task(ctx, conversation, "assistant_failed", "The assistant could not finish a reply to this buyer.")
            flow.say(ctx, conversation, "Sorry, I couldn't finish that. What you told me is saved, and I've asked the "
                     "broker to look at this conversation. You can also try again.", "fallback")
            flow.audit(ctx, self.conversation_id, "assistant", "turn failed", "failed", turn=self.message_id,
                       reason=reason)
            self._finish(ctx, "failed")


def squash(text: str) -> str:
    return " ".join(text.lower().replace("’", "'").split()).strip(" .!?\"'")
