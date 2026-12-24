"""Bookings, races and state, against a real PostgreSQL."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.exc import IntegrityError

from tests.conftest import INQUIRY, NOW, ROOT

ACTIVE = "SELECT count(*) FROM bookings WHERE status = 'booked'"


def test_migrations_match_the_models(database_url):
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", (ROOT / "migrations").as_posix())
    config.attributes["url"] = database_url
    command.check(config)


def test_booking_and_repeated_confirmation(world):
    buyer = world.buyer()
    token = buyer.to_summary(world)
    assert "isn't held until you confirm" in buyer.last() and world.value(ACTIVE) == 0
    first, second = buyer.confirm(token), buyer.confirm(token)
    assert first.json()["booked"] and second.json()["booked"]
    assert world.value(ACTIVE) == 1
    assert sum("Your viewing is confirmed" in m for m in buyer.messages()) == 1
    assert "Saturday, January 16" in buyer.last() and "10:00 to 10:30" in buyer.last()


@pytest.mark.parametrize("attempt", range(5))
def test_two_buyers_confirm_the_same_time_at_once(world, attempt):
    app = world.app()
    ana, rui = world.buyer(app=app), world.buyer(app=app)
    tokens = [ana.to_summary(world), rui.to_summary(world, name="Rui", email="rui@example.com")]
    gate = threading.Barrier(2)

    def press(buyer, token):
        gate.wait()
        return buyer.confirm(token)

    with ThreadPoolExecutor(2) as pool:
        answers = list(pool.map(press, [ana, rui], tokens))
    assert sorted(a.status_code for a in answers) == [200, 409]
    assert world.value(ACTIVE) == 1
    loser, name, winner = (rui, "Rui", "ana") if answers[0].status_code == 200 else (ana, "Ana", "rui")
    page = "".join(loser.messages())
    assert "That time was just taken" in loser.last() and "11:30" in loser.last()
    assert winner not in page.lower(), "the other buyer must stay unknown"
    # The losing buyer keeps their details and goes straight to a new summary.
    assert loser.post(f"/api/slots/{world.slot('L102', '11:30')}/choose").status_code == 200
    assert name in loser.last()
    assert loser.confirm(loser.token()).json()["booked"]
    assert world.value(ACTIVE) == 2


def test_double_click_at_once_books_once(world):
    buyer = world.buyer()
    token = buyer.to_summary(world)
    with ThreadPoolExecutor(4) as pool:
        answers = list(pool.map(lambda _: buyer.confirm(token), range(4)))
    assert all(a.json()["booked"] for a in answers)
    assert world.value("SELECT count(*) FROM bookings") == 1
    assert sum("Your viewing is confirmed" in m for m in buyer.messages()) == 1


def test_database_itself_refuses_a_double_booking_and_an_overlap(world):
    buyer = world.buyer()
    buyer.confirm(buyer.to_summary(world))
    copy = ("INSERT INTO bookings (reference, offer_id, conversation_id, listing_id, slot_id, broker_id, starts_at, "
            "ends_at, status, created_at) SELECT 'VD-COPY', offer_id + 1, conversation_id, listing_id, {slot}, broker_id, "
            "starts_at + interval '{shift} minutes', ends_at + interval '{shift} minutes', 'booked', created_at FROM bookings")
    world.rows("INSERT INTO offers (token, conversation_id, listing_id, slot_id, criteria_version, status, expires_at) "
               "SELECT 'other', conversation_id, listing_id, slot_id, 0, 'void', expires_at FROM offers")
    with pytest.raises(IntegrityError, match="bookings_one_per_slot|bookings_no_overlap"):
        world.rows(copy.format(slot="slot_id", shift=0))
    with pytest.raises(IntegrityError, match="bookings_no_overlap"):
        world.rows(copy.format(slot=world.slot("L101", "14:00"), shift=15))
    world.rows(copy.format(slot=world.slot("L101", "14:00"), shift=30))  # back to back is fine


def test_expired_summary(world):
    buyer = world.buyer()
    token = buyer.to_summary(world)
    world.clock.fixed = NOW + timedelta(minutes=10)
    assert "This summary expired" in buyer.last()
    answer = buyer.confirm(token)
    assert answer.status_code == 409 and answer.json()["problem"] == "expired"
    assert world.value(ACTIVE) == 0 and "pick a time again" in buyer.last()


def test_past_times_are_hidden_and_refused(world):
    buyer = world.buyer()
    token = buyer.to_summary(world)
    world.rows("UPDATE offers SET expires_at = expires_at + interval '2 days'")
    world.clock.fixed = NOW + timedelta(days=1, minutes=30)  # Saturday 10:30
    assert buyer.confirm(token).json()["problem"] == "taken"
    assert "11:30" in buyer.last() and "10:00" not in buyer.last()


def test_sold_before_confirmation(world):
    buyer = world.buyer()
    token = buyer.to_summary(world)
    assert world.broker().post("/desk/api/listings/L102/sold").json()["affected"] == 0
    answer = buyer.confirm(token)
    assert answer.status_code == 409 and answer.json()["problem"] == "sold"
    assert world.value(ACTIVE) == 0
    assert "L102 was just marked as sold" in buyer.last() and "L101" in buyer.last()


def test_sale_flags_booked_visits(world):
    buyer = world.buyer()
    buyer.confirm(buyer.to_summary(world))
    broker = world.broker()
    answer = broker.post("/desk/api/listings/L102/sold").json()
    assert answer["affected"] == 1 and "Booked home was sold" in answer["state"]["queue"]
    assert world.value(ACTIVE) == 1, "the visit stays until the broker decides"
    assert "marked as sold" in buyer.last()
    assert broker.post("/desk/api/listings/L102/sold").json()["affected"] == 0
    assert world.value("SELECT count(*) FROM broker_tasks") == 1


def test_sale_and_confirmation_at_once_never_leave_an_unseen_visit(world):
    app = world.app()
    buyer, broker = world.buyer(app=app), world.broker(app=app)
    token = buyer.to_summary(world)
    gate = threading.Barrier(2)
    with ThreadPoolExecutor(2) as pool:
        sale = pool.submit(lambda: (gate.wait(), broker.post("/desk/api/listings/L102/sold"))[1])
        booking = pool.submit(lambda: (gate.wait(), buyer.confirm(token))[1])
    assert sale.result().status_code == 200
    assert world.value(ACTIVE) == world.value("SELECT count(*) FROM broker_tasks") == int(booking.result().json()["booked"])


def test_replay_after_cancellation_never_books_again(world):
    buyer = world.buyer()
    token = buyer.to_summary(world)
    buyer.confirm(token)
    world.rows("UPDATE bookings SET status = 'cancelled'")
    answer = buyer.confirm(token)
    assert answer.status_code == 409 and answer.json()["problem"] == "cancelled"
    assert world.rows("SELECT status FROM bookings") == [("cancelled",)]
    # The time is free again for someone else.
    rui = world.buyer()
    assert rui.confirm(rui.to_summary(world, name="Rui", email="rui@example.com")).json()["booked"]


def test_changing_criteria_voids_the_summary(world):
    buyer = world.buyer()
    token = buyer.to_summary(world)
    old_slot = world.slot("L102", "10:00")
    answer = buyer.post("/api/preferences", {"max_price_eur": "360,000"})
    assert "L101" in buyer.last(answer.json()["state"]) and "L102" not in buyer.last()
    assert buyer.confirm(token).json()["problem"] == "changed"
    assert buyer.post(f"/api/slots/{old_slot}/choose").status_code == 409
    assert buyer.post("/api/homes/L102/times").status_code == 409
    assert world.value(ACTIVE) == 0


def test_change_time_voids_the_old_summary(world):
    buyer = world.buyer()
    token = buyer.to_summary(world)
    assert buyer.post(f"/api/offers/{token}/change").status_code == 200
    assert buyer.confirm(token).json()["problem"] == "changed"
    assert world.value(ACTIVE) == 0


def test_contact_is_required_and_checked(world):
    buyer = world.buyer()
    buyer.say(INQUIRY)
    buyer.post("/api/homes/L102/times")
    buyer.post(f"/api/slots/{world.slot('L102', '10:00')}/choose")
    assert "First name" in buyer.last() and "Confirm viewing" not in "".join(buyer.messages())
    assert buyer.contact(email="not-an-email").status_code == 422
    assert buyer.contact(name=" ").status_code == 422
    assert world.value("SELECT count(*) FROM offers") == 0
    buyer.contact()
    assert "Confirm viewing" in buyer.last()


def test_erasing_a_buyer(world):
    from scripts.demo import forget
    buyer = world.buyer()
    buyer.confirm(buyer.to_summary(world))
    assert "was erased" in forget(world.database, world.value("SELECT reference FROM bookings"))
    for table in ("buyers", "conversations", "messages", "preferences", "offers", "bookings", "audit_events", "alerts"):
        assert world.value(f"SELECT count(*) FROM {table}") == 0
    assert buyer.client.get("/api/state").status_code == 401
