"""Web routes. Buyer routes check the buyer's cookie, desk routes check the broker's sign-in."""

import hmac
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select

from app import flow, inventory, views
from app.agent.contract import Adapter
from app.agent.loop import receive
from app.alerts import AlertSender
from app.config import Clock, Settings
from app.db import Database
from app.flow import Context, NotAllowed
from app.inventory import Criteria, day_label, money, time_label
from app.models import Broker, BrokerSession, Buyer, Conversation, Listing, Offer, Slot
from app.security import EMAIL, Limiter, check_password, csrf_token, hash_password, new_token, token_hash

STATIC = Path(__file__).parent / "static"
BUYER, DESK = "vd_buyer", "vd_desk"
NO_ACCOUNT = hash_password("no account has this password")  # keeps sign-in time the same for unknown emails


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class NewMessage(Input):
    client_id: str = Field(pattern=r"^[A-Za-z0-9-]{8,64}$")
    text: str = Field(min_length=1, max_length=1000)


class Contact(Input):
    first_name: str = Field(min_length=1, max_length=60)
    email: str = Field(max_length=254)

    @field_validator("email")
    @classmethod
    def looks_like_email(cls, value: str) -> str:
        if not EMAIL.fullmatch(value):
            raise ValueError("Enter an email address such as name@example.com.")
        return value


class ChangePreferences(Input):
    city: str | None = Field(None, max_length=60)
    max_price_eur: str | None = Field(None, max_length=20)
    bedrooms: int | None = Field(None, ge=0, le=20)
    lift_required: bool | None = None
    clear_district: Literal[True] | None = None


class BrokerReply(Input):
    text: str = Field(min_length=1, max_length=1500)


class Empty(Input):
    pass


def make_adapter(settings: Settings) -> Adapter:
    if settings.mode == "live":
        from app.agent.claude import ClaudeAdapter
        return ClaudeAdapter(settings.model, settings.effort)
    from app.agent.scripted import ScriptedAdapter
    return ScriptedAdapter()


def create_app(settings: Settings | None = None, clock: Clock | None = None, adapter: Adapter | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    clock = clock or Clock(settings.demo_now)
    database = Database(settings, clock)
    adapter = adapter or make_adapter(settings)
    limiter = Limiter()
    sender = AlertSender(database) if settings.webhook_url else None

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if sender:
            sender.start()
        yield
        if sender:
            sender.stop()
        database.engine.dispose()

    app = FastAPI(title="Viewing Desk", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.database, app.state.settings = database, settings
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    version = views.digest("".join(p.read_text(encoding="utf-8") for p in sorted(STATIC.iterdir())))

    # --- protection for every route ---

    @app.middleware("http")
    async def protect(request: Request, call_next):
        size = request.headers.get("content-length", "0")
        if request.method == "POST" and (not size.isdigit() or int(size) > 16_384
                                         or "transfer-encoding" in request.headers):
            return JSONResponse({"detail": "That request is too large."}, 413)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'; object-src 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith("/static"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(NotAllowed)
    async def not_allowed(_: Request, exc: NotAllowed):
        return JSONResponse({"detail": str(exc)}, 409)

    @app.exception_handler(LookupError)
    async def not_found(_: Request, __: LookupError):
        return JSONResponse({"detail": "That was not found."}, 404)

    def check_csrf(sent: str, session: str) -> None:
        if not hmac.compare_digest(sent.encode(), csrf_token(settings.secret_key, session).encode()):
            raise HTTPException(403, "This page is out of date. Reload it and try again.")

    def limit(key: str, count: int, seconds: float = 60) -> None:
        if not limiter.allow(key, count, seconds):
            raise HTTPException(429, "Too many requests. Wait a minute and try again.")

    def set_cookie(response, name: str, value: str, days: float) -> None:
        response.set_cookie(name, value, max_age=int(days * 86400), httponly=True, samesite="lax",
                            secure=settings.cookie_secure)

    # --- buyer ---

    def find_buyer(request: Request) -> tuple[str, int]:
        """The session token and its conversation. The browser never sends a conversation or buyer ID."""
        token = request.cookies.get(BUYER, "")
        with database.begin() as ctx:
            conversation_id = ctx.db.scalar(select(Conversation.id).join(Buyer).where(
                Buyer.token_hash == token_hash(token)))
        if not token or conversation_id is None:
            raise HTTPException(401, "Your session ended. Reload the page to start again.")
        return token, conversation_id

    def buyer(request: Request) -> int:
        return find_buyer(request)[1]

    def acting_buyer(request: Request) -> int:
        token, conversation_id = find_buyer(request)
        check_csrf(request.headers.get("x-csrf-token", ""), token)
        limit(f"act:{conversation_id}", 60)
        return conversation_id

    ReadingBuyer, ActingBuyer = Annotated[int, Depends(buyer)], Annotated[int, Depends(acting_buyer)]

    def buyer_state(conversation_id: int) -> dict:
        with database.begin() as ctx:
            return {"state": views.buyer_state(ctx, ctx.db.get(Conversation, conversation_id))}

    def button(conversation_id: int, words: str | None, action) -> dict:
        """Run a buyer's button press after any assistant turn that is still running."""
        with database.turn_lock(conversation_id), database.begin() as ctx:
            conversation = flow.lock(ctx, conversation_id)
            if words:
                flow.say(ctx, conversation, words, role="buyer")
            action(ctx, conversation)
        return buyer_state(conversation_id)

    @app.get("/")
    def home(request: Request):
        token = request.cookies.get(BUYER, "")
        with database.begin() as ctx:
            conversation = token and ctx.db.scalar(select(Conversation).join(Buyer).where(
                Buyer.token_hash == token_hash(token)))
            if not conversation:
                limit(f"new:{request.client.host}", 120)
                token = new_token()
                conversation = flow.new_conversation(ctx, token_hash(token))
            state = views.buyer_state(ctx, conversation)
        initial = {"digests": [[m["id"], m["digest"]] for m in state["messages"]], "mode": state["mode"],
                   "started": state["started"]}
        response = views.templates.TemplateResponse(request, "buyer.html", {
            "state": state, "initial": initial, "mode": settings.mode, "version": version, "now": clock.now(),
            "csrf": csrf_token(settings.secret_key, token)})
        set_cookie(response, BUYER, token, 30)
        return response

    @app.get("/api/state")
    def read_state(conversation_id: ReadingBuyer):
        return buyer_state(conversation_id)

    @app.post("/api/messages")
    def send_message(body: NewMessage, conversation_id: ActingBuyer):
        limit(f"message:{conversation_id}", 20)
        receive(database, adapter, conversation_id, body.client_id, body.text)
        return buyer_state(conversation_id)

    @app.post("/api/homes/{code}/times")
    def see_times(code: str, _: Empty, conversation_id: ActingBuyer):
        def action(ctx: Context, conversation: Conversation) -> None:
            listing = flow.eligible(ctx, conversation, code)
            flow.show_times(ctx, conversation, listing, inventory.open_slots(ctx.db, listing.id, ctx.now))
        return button(conversation_id, f"Show me the viewing times for {code[:10]}.", action)

    @app.post("/api/slots/{slot_id}/choose")
    def choose_time(slot_id: int, _: Empty, conversation_id: ActingBuyer):
        def action(ctx: Context, conversation: Conversation) -> None:
            if slot_id not in conversation.shown_slot_ids:
                raise NotAllowed("That time is no longer one of the options. Pick one from the latest list.")
            slot = ctx.db.get(Slot, slot_id)
            flow.say(ctx, conversation, f"{time_label(slot.starts_at)} on {day_label(slot.starts_at)}.", role="buyer")
            flow.choose_slot(ctx, conversation, slot_id)
        return button(conversation_id, None, action)

    @app.post("/api/contact")
    def contact(body: Contact, conversation_id: ActingBuyer):
        return button(conversation_id, None, lambda ctx, c: flow.save_contact(ctx, c, body.first_name, body.email))

    @app.post("/api/preferences")
    def change_preferences(body: ChangePreferences, conversation_id: ActingBuyer):
        changes, words = read_changes(body)

        def action(ctx: Context, conversation: Conversation) -> None:
            if "city" in changes and not ctx.db.scalar(select(Listing.id).where(Listing.city == changes["city"]).limit(1)):
                raise NotAllowed("We have no homes in that city.")
            if not flow.update_preferences(ctx, conversation, changes):
                return
            flow.say(ctx, conversation, words, role="buyer")
            flow.audit(ctx, conversation.id, "buyer", "criteria edited", fields=sorted(changes))
            criteria = Criteria.of(conversation.preferences)
            if criteria.missing():
                flow.say(ctx, conversation, f"Saved. To search, I still need your {' and '.join(criteria.missing())}.",
                         "question")
                return
            homes, total = inventory.search(ctx.db, criteria)
            flow.show_homes(ctx, conversation, homes, total)
        return button(conversation_id, None, action)

    @app.post("/api/offers/{token}/confirm")
    def confirm(token: str, _: Empty, conversation_id: ActingBuyer):
        with database.begin() as ctx:
            outcome = flow.confirm(ctx, conversation_id, token)
        return JSONResponse(buyer_state(conversation_id) | {"booked": outcome.booked, "problem": outcome.problem},
                            200 if outcome.booked else 409)

    @app.post("/api/offers/{token}/change")
    def change_time(token: str, _: Empty, conversation_id: ActingBuyer):
        def action(ctx: Context, conversation: Conversation) -> None:
            offer = ctx.db.scalar(select(Offer).where(Offer.token == token, Offer.conversation_id == conversation.id))
            if offer is None:
                raise LookupError
            if offer.status != "open":
                raise NotAllowed("That summary is no longer current.")
            listing = flow.eligible(ctx, conversation, offer.listing.code)
            flow.show_times(ctx, conversation, listing, inventory.open_slots(ctx.db, listing.id, ctx.now))
        return button(conversation_id, "I'd like a different time.", action)

    # --- broker desk ---

    def find_broker(request: Request) -> tuple[str, Broker] | None:
        token = request.cookies.get(DESK, "")
        if not token:
            return None
        with database.begin() as ctx:
            broker = ctx.db.scalar(select(Broker).join(BrokerSession).where(
                BrokerSession.token_hash == token_hash(token), BrokerSession.expires_at > real_now()))
            if broker:
                ctx.db.expunge(broker)
        return (token, broker) if broker else None

    def broker(request: Request) -> Broker:
        found = find_broker(request)
        if not found:
            raise HTTPException(401, "Please sign in.")
        return found[1]

    def acting_broker(request: Request) -> Broker:
        found = find_broker(request)
        if not found:
            raise HTTPException(401, "Please sign in.")
        check_csrf(request.headers.get("x-csrf-token", ""), found[0])
        return found[1]

    ReadingBroker, ActingBroker = Annotated[Broker, Depends(broker)], Annotated[Broker, Depends(acting_broker)]

    def desk_state(conversation_id: int | None) -> dict:
        with database.begin() as ctx:
            return {"state": views.desk_state(ctx, conversation_id)}

    def login_page(request: Request, error: str = "", status: int = 200):
        token = new_token()
        response = views.templates.TemplateResponse(request, "login.html", {
            "csrf": csrf_token(settings.secret_key, token), "version": version, "error": error}, status_code=status)
        set_cookie(response, "vd_login", token, 0.05)
        return response

    @app.get("/desk/login")
    def login_form(request: Request):
        return RedirectResponse("/desk", 303) if find_broker(request) else login_page(request)

    @app.post("/desk/login")
    def login(request: Request, email: Annotated[str, Form(max_length=254)],
              password: Annotated[str, Form(max_length=200)], csrf: Annotated[str, Form(max_length=64)]):
        check_csrf(csrf, request.cookies.get("vd_login", ""))
        if not limiter.allow(f"login:{request.client.host}", 10, 300):
            return login_page(request, "Too many attempts. Wait five minutes and try again.", 429)
        with database.begin() as ctx:
            found = ctx.db.scalar(select(Broker).where(Broker.email == email.strip().lower()))
            if not check_password(password, found.password_hash if found else NO_ACCOUNT) or not found:
                return login_page(request, "That email and password don't match.", 401)
            token = new_token()
            ctx.db.add(BrokerSession(token_hash=token_hash(token), broker_id=found.id,
                                     expires_at=real_now() + timedelta(hours=12)))
        response = RedirectResponse("/desk", 303)
        set_cookie(response, DESK, token, 0.5)
        return response

    @app.post("/desk/logout")
    def logout(request: Request, csrf: Annotated[str, Form(max_length=64)]):
        if found := find_broker(request):
            check_csrf(csrf, found[0])
            with database.begin() as ctx:
                ctx.db.delete(ctx.db.get(BrokerSession, token_hash(found[0])))
        response = RedirectResponse("/desk/login", 303)
        response.delete_cookie(DESK)
        return response

    @app.get("/desk")
    @app.get("/desk/{conversation_id}")
    def desk(request: Request, conversation_id: int | None = None):
        found = find_broker(request)
        if not found:
            return RedirectResponse("/desk/login", 303)
        state = desk_state(conversation_id)["state"]
        if conversation_id and "messages" not in state:
            return RedirectResponse("/desk", 303)
        initial = {"digests": [[m["id"], m["digest"]] for m in state.get("messages", [])], "conversation": conversation_id}
        return views.templates.TemplateResponse(request, "desk.html", {
            "state": state, "initial": initial, "conversation_id": conversation_id, "broker": found[1],
            "mode": settings.mode, "version": version, "now": clock.now(),
            "csrf": csrf_token(settings.secret_key, found[0])})

    @app.get("/desk/api/state")
    def read_desk(_: ReadingBroker, conversation: int | None = None):
        return desk_state(conversation)

    def act_on(conversation_id: int, action) -> dict:
        with database.begin() as ctx:
            if ctx.db.get(Conversation, conversation_id) is None:
                raise LookupError
            action(ctx, flow.lock(ctx, conversation_id, automatic=False))
        return desk_state(conversation_id)

    @app.post("/desk/api/conversations/{conversation_id}/take-over")
    def take_over(conversation_id: int, _: Empty, who: ActingBroker):
        return act_on(conversation_id, lambda ctx, c: flow.take_over(ctx, c, who.name))

    @app.post("/desk/api/conversations/{conversation_id}/reply")
    def reply(conversation_id: int, body: BrokerReply, _: ActingBroker):
        return act_on(conversation_id, lambda ctx, c: flow.broker_reply(ctx, c, body.text))

    @app.post("/desk/api/conversations/{conversation_id}/resume")
    def resume(conversation_id: int, _: Empty, __: ActingBroker):
        return act_on(conversation_id, flow.resume)

    @app.post("/desk/api/conversations/{conversation_id}/close-task")
    def close_task(conversation_id: int, _: Empty, __: ActingBroker):
        return act_on(conversation_id, flow.close_task)

    @app.post("/desk/api/listings/{code}/sold")
    def sold(code: str, _: Empty, __: ActingBroker, conversation: int | None = None):
        with database.begin() as ctx:
            affected = flow.mark_sold(ctx, code)
        return desk_state(conversation) | {"affected": affected}

    return app


def real_now():
    """Sign-ins expire in real time, even when the demo clock stands still."""
    return Clock().now()


def read_changes(body: ChangePreferences) -> tuple[dict, str]:
    if body.max_price_eur is not None:
        digits = body.max_price_eur.replace("€", "").replace(",", "").replace(".", "").replace(" ", "")
        if not digits.isdecimal() or not 10_000 <= int(digits) <= 50_000_000:
            raise NotAllowed("Enter a price in whole euros, such as 400000.")
        return {"max_price_cents": int(digits) * 100}, f"My maximum is {money(int(digits) * 100)}."
    if body.bedrooms is not None:
        return ({"bedrooms": body.bedrooms, "bedrooms_or_more": False},
                f"I need {body.bedrooms} bedroom{'' if body.bedrooms == 1 else 's'}.")
    if body.lift_required is not None:
        return ({"lift_required": body.lift_required},
                "I need a lift." if body.lift_required else "A lift doesn't matter.")
    if body.clear_district:
        return {"district": None}, "Look in every district."
    if body.city:
        return {"city": body.city}, f"I'm looking in {body.city}."
    raise NotAllowed("Nothing to change.")
