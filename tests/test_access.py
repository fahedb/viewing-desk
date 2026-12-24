"""Who may see and change what."""

from tests.conftest import INQUIRY, Page


def test_buyers_are_kept_apart(world):
    app = world.app()
    ana, rui = world.buyer(app=app), world.buyer(app=app)
    token = ana.to_summary(world)
    assert "ana@example.com" not in "".join(rui.messages()) and len(rui.messages()) == 1
    assert rui.confirm(token).status_code == 404
    assert rui.post(f"/api/offers/{token}/change").status_code == 404
    assert world.value("SELECT count(*) FROM bookings") == 0
    assert ana.confirm(token).json()["booked"]


def test_forged_choices_are_refused(world):
    buyer = world.buyer()
    buyer.say(INQUIRY)
    assert buyer.post("/api/homes/L104/times").status_code == 409  # over budget
    assert buyer.post("/api/homes/L105/times").status_code == 409  # sold
    assert buyer.post("/api/homes/L999/times").status_code == 409
    assert buyer.post(f"/api/slots/{world.slot('L104', '15:00')}/choose").status_code == 409  # never shown
    assert buyer.post("/api/slots/999999/choose").status_code == 409
    assert buyer.confirm("made-up-token").status_code == 404
    assert world.value("SELECT count(*) FROM offers") == 0


def test_extra_fields_are_refused(world):
    buyer = world.buyer()
    body = {"text": "hello", "client_id": "message-abcdef", "buyer_id": 1}
    assert buyer.post("/api/messages", body).status_code == 422


def test_desk_needs_a_broker(world):
    app = world.app()
    buyer = world.buyer(app=app)
    buyer.say(INQUIRY)
    assert buyer.client.get("/desk").headers["location"] == "/desk/login"
    assert buyer.client.get("/desk/api/state?conversation=1").status_code == 401
    for url in ("conversations/1/take-over", "conversations/1/resume", "conversations/1/close-task", "listings/L101/sold"):
        assert buyer.post(f"/desk/api/{url}").status_code == 401
    assert buyer.post("/desk/api/conversations/1/reply", {"text": "hi"}).status_code == 401
    assert world.value("SELECT status FROM listings WHERE code = 'L101'") == "active"


def test_wrong_password_and_too_many_attempts(world):
    from tests.conftest import csrf_in
    page = Page(world.app())
    codes = []
    for _ in range(11):
        form = csrf_in(page.client.get("/desk/login").text)
        codes.append(page.client.post("/desk/login", data={
            "email": "broker@viewingdesk.example", "password": "wrong", "csrf": form}).status_code)
    assert codes == [401] * 10 + [429]
    assert "vd_desk" not in page.client.cookies


def test_changes_need_the_csrf_token(world):
    buyer, broker = world.buyer(), world.broker()
    buyer.csrf = broker_token = "0" * 64
    assert buyer.post("/api/messages", {"text": "hello", "client_id": "message-abcdef"}).status_code == 403
    broker.csrf = broker_token
    assert broker.post("/desk/api/listings/L101/sold").status_code == 403


def test_signing_out_ends_the_session(world):
    broker = world.broker()
    cookie = broker.client.cookies["vd_desk"]
    broker.client.post("/desk/logout", data={"csrf": broker.csrf})
    broker.client.cookies.set("vd_desk", cookie)
    assert broker.client.get("/desk/api/state").status_code == 401


def test_text_is_escaped_on_both_screens(world):
    app = world.app()
    buyer = world.buyer(app=app)
    buyer.say("<script>alert(1)</script>")
    buyer.to_summary(world, name="<b>Ana</b>")
    state = world.broker(app=app).client.get("/desk/api/state?conversation=1").json()["state"]
    for html in [*buyer.messages(), state["queue"], state["facts"], *[m["html"] for m in state["messages"]]]:
        assert "<script>" not in html and "<b>Ana" not in html
    assert "script-src" not in buyer.client.get("/").headers["content-security-policy"]  # default-src 'self' covers it


def test_limits(world):
    buyer = world.buyer()
    assert buyer.post("/api/messages", {"text": "x" * 1001, "client_id": "message-abcdef"}).status_code == 422
    assert buyer.post("/api/messages", {"text": "x" * 20_000, "client_id": "message-abcdef"}).status_code == 413
    codes = [buyer.post("/api/messages", {"text": "hi", "client_id": f"message-{n:05d}"}).status_code for n in range(21)]
    assert codes == [200] * 20 + [429]
