"""The buyer journey and the takeover in a real browser. Uses the installed Chrome, or Playwright's Chromium."""

import socket
import threading
import time

import pytest
import uvicorn
from playwright.sync_api import Error, expect, sync_playwright

from tests.conftest import INQUIRY, PASSWORD

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        try:
            opened = playwright.chromium.launch(channel="chrome")
        except Error:
            opened = playwright.chromium.launch()
        yield opened
        opened.close()


@pytest.fixture
def address(world):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(world.app(webhook_url=""), host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def visit(browser, address):
    """Open the site as a separate person. Any script error fails the test."""
    contexts, problems = [], []

    def open_page(path="/", width=390, height=844):
        context = browser.new_context(viewport={"width": width, "height": height})
        contexts.append(context)
        page = context.new_page()
        page.set_default_timeout(8000)
        page.on("pageerror", lambda error: problems.append(str(error)))
        page.goto(address + path)
        return page

    yield open_page
    for context in contexts:
        context.close()
    assert problems == []


def send(page, text):
    page.get_by_label("Your message").fill(text)
    page.keyboard.press("Enter")


def sign_in(page):
    page.get_by_label("Email address").fill("broker@viewingdesk.example")
    page.get_by_label("Password").fill(PASSWORD)
    page.keyboard.press("Enter")
    expect(page.get_by_role("link", name="Broker desk")).to_be_visible()


def to_summary(page, name):
    send(page, INQUIRY)
    expect(page.locator(".home")).to_have_count(2)
    send(page, "The second one. Can I see it tomorrow morning?")
    page.get_by_role("button", name="10:00").click()
    page.get_by_label("First name").fill(name)
    page.get_by_label("Email address").fill(f"{name.lower()}@example.com")
    page.keyboard.press("Enter")
    expect(page.get_by_role("button", name="Confirm viewing")).to_be_visible()


def no_sideways_scroll(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def test_lost_time_rebooking_and_human_takeover(visit):
    ana, rui = visit(), visit(width=1440, height=900)
    expect(ana.get_by_text("Scripted demo", exact=True)).to_be_visible()
    to_summary(ana, "Ana")
    to_summary(rui, "Rui")
    rui.get_by_role("button", name="Confirm viewing").click()
    expect(rui.get_by_text("Your viewing is confirmed.")).to_be_visible()

    ana.get_by_role("button", name="Confirm viewing").click()
    expect(ana.get_by_text("That time was just taken")).to_be_visible()
    no_sideways_scroll(ana)
    ana.get_by_role("button", name="11:30").click()
    ana.get_by_role("button", name="Confirm viewing").dblclick()
    expect(ana.locator(".receipt")).to_have_count(1)
    reference = ana.locator(".reference strong").inner_text()
    ana.reload()
    expect(ana.locator(".reference strong")).to_have_text(reference)

    send(ana, "Can I negotiate the deposit with a person?")
    expect(ana.get_by_text("I've passed this to the broker")).to_be_visible()
    desk = visit("/desk", 1440, 900)
    sign_in(desk)
    expect(desk.locator(".leads li")).to_have_count(2)
    desk.locator(".needs-you").click()
    expect(desk.locator("#facts")).to_contain_text(reference)
    desk.get_by_label("Reply to the buyer").fill("Hello Ana, let's talk on Saturday.")
    desk.get_by_role("button", name="Send reply").click()
    expect(ana.get_by_text("Hello Ana, let's talk on Saturday.")).to_be_visible()  # without a refresh
    desk.get_by_role("tab", name="Activity").click()
    expect(desk.get_by_text("Checked viewing times")).to_be_visible()
    expect(desk.get_by_text("tool: get_viewing_slots")).to_be_hidden()
    desk.get_by_label("Show technical details").check()
    expect(desk.get_by_text("tool: get_viewing_slots")).to_be_visible()
    no_sideways_scroll(desk)
    desk.get_by_role("tab", name="Conversation").click()
    desk.get_by_role("button", name="Return to assistant").click()
    expect(ana.get_by_text("The assistant is back")).to_be_visible()

    desk.get_by_role("link", name="Homes").click()
    desk.get_by_role("button", name="Mark L102 sold").click()
    expect(desk.get_by_role("dialog")).to_contain_text("2 booked viewings need your review")
    desk.get_by_role("button", name="Mark as sold").click()
    expect(ana.get_by_text("This home was marked as sold")).to_be_visible()


def test_editing_criteria_and_phone_layouts(visit):
    page = visit()
    no_sideways_scroll(page)
    send(page, INQUIRY)
    expect(page.locator(".home")).to_have_count(2)
    page.get_by_text("Up to €400,000", exact=True).click()
    page.get_by_label("Maximum price in euros").fill("cheap")
    page.keyboard.press("Enter")
    expect(page.locator("details[open] .field-error")).to_contain_text("whole euros")
    page.get_by_label("Maximum price in euros").fill("360000")
    page.keyboard.press("Enter")
    expect(page.get_by_text("One home matches")).to_be_visible()
    expect(page.get_by_text("Up to €360,000", exact=True)).to_be_visible()
    no_sideways_scroll(page)

    desk = visit("/desk")
    sign_in(desk)
    no_sideways_scroll(desk)
    desk.locator(".leads a").click()
    expect(desk.locator("#queue")).to_be_hidden()
    desk.get_by_role("button", name="Take over").click()
    expect(desk.get_by_label("Reply to the buyer")).to_be_focused()
    no_sideways_scroll(desk)
    desk.get_by_role("link", name="All conversations").click()
    expect(desk.locator("#queue")).to_be_visible()


def test_lost_connection_offers_a_safe_retry(visit, world):
    page = visit()
    page.route("**/api/messages", lambda route: route.abort())
    send(page, INQUIRY)
    expect(page.get_by_text("Your message was not sent")).to_be_visible()
    page.unroute("**/api/messages")
    page.get_by_role("button", name="Try again").click()
    expect(page.locator(".home")).to_have_count(2)
    assert world.value("SELECT count(*) FROM messages WHERE role = 'buyer'") == 1
