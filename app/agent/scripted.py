"""Scripted demo: fixed rules instead of a model, so the project runs without an API key.

It understands the example messages and close variations. It uses the same tools, checks and screens as live mode.
"""

import re
from collections.abc import Generator
from datetime import date, timedelta

from app.agent.contract import Brief, Call, Reply, Result, Step

NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4}
ORDINALS = {"first": 0, "second": 1, "third": 2}
DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
HELP = ("This is the scripted demo, so I only follow a few kinds of message: what you want in a home, which one you "
        "like, when you want to see it, or that you want to talk to a person.")
Script = Generator[Call | Reply, Result, None]


class ScriptedAdapter:
    def open(self, brief: Brief) -> "ScriptedSession":
        return ScriptedSession(brief)


class ScriptedSession:
    def __init__(self, brief: Brief):
        self.script = _script(brief)
        self.next = next(self.script)

    def step(self, seconds_left: float) -> Step:
        if isinstance(self.next, Reply):
            return Step(reply=self.next)
        return Step([self.next])

    def add_results(self, results: list[Result]) -> None:
        self.next = self.script.send(results[0])

    def reject(self, problem: str) -> None:
        self.next = Reply(kind="info", text=HELP)


def _script(brief: Brief) -> Script:
    text, context = brief.message, brief.context
    low = text.lower()
    count = iter(range(1, 100))

    def call(name: str, **values) -> Call:
        return Call(f"script_{next(count)}", name, values)

    if re.search(r"negotiat|deposit|discount|lower price", low):
        yield call("request_broker", reason="negotiation", summary="The buyer wants to discuss the deposit or price.")
        return
    if re.search(r"\b(person|human|broker|agent|someone)\b", low):
        yield call("request_broker", reason="human_request", summary="The buyer asked to talk to a person.")
        return
    if re.fullmatch(r"\s*(yes|ok|okay|confirm|sure|yes please)[\s.!]*", low):
        yield Reply(kind="info", text="Please use the Confirm viewing button under the summary. A message here "
                    "doesn't book anything." if context["awaiting_confirm_button"] else
                    "I'm not sure what you're agreeing to. Which home or time do you mean?")
        return

    changes = _criteria(low)
    if changes:
        result = yield call("update_preferences", evidence=text[:300], **changes)
        if result.is_error:
            yield Reply(kind="question", text="I couldn't read that. What is your maximum budget in euros?")
            return
        missing = result.content["missing"]
        if missing:
            yield Reply(kind="question", text={
                "city": "Which city are you looking in?",
                "maximum budget": "What is the most you want to spend?",
                "number of bedrooms": "How many bedrooms do you need?"}[missing[0]])
            return
        result = yield call("search_properties")
        yield _found(result.content)
        return

    home = _home(low, context)
    if home or re.search(r"\b(see|visit|view|when|times?|morning|afternoon|tomorrow)\b", low):
        code = home or context["selected_home"]
        if not code:
            yield Reply(kind="question", text="Which home would you like to see?")
            return
        values = {"listing_code": code}
        if day := _day(low, date.fromisoformat(context["today"])):
            values["day"] = day.isoformat()
        for part in ("morning", "afternoon", "evening"):
            if part in low:
                values["part_of_day"] = part
        result = yield call("get_viewing_slots", **values)
        if result.is_error:
            yield Reply(kind="info", text="That home isn't available for a viewing. Would you like to see another one?")
        elif result.content["slots"]:
            yield Reply(kind="times", text="Good choice. These times are open. Which one suits you?")
        else:
            yield Reply(kind="info", text="There is nothing open then. Would another day or time work?")
        return
    yield Reply(kind="info", text=HELP)


def _criteria(low: str) -> dict:
    found: dict = {}
    if "lisbon" in low or "lisboa" in low:
        found["city"] = "Lisbon"
    if m := re.search(r"\b(\d|one|two|three|four)[\s-]*(?:bed|bedroom)", low):
        found["bedrooms"] = NUMBERS.get(m[1]) or int(m[1])
        found["bedrooms_or_more"] = bool(re.search(r"at least|or more|minimum", low))
    if m := re.search(r"€\s*([\d.,]+)\s*(k)?|\b([\d.,]+)\s*(k|€|euros?|eur)\b", low):
        number = int(re.sub(r"[.,]", "", m[1] or m[3]))
        found["max_price_eur"] = number * 1000 if (m[2] or m[4]) == "k" else number
    if re.search(r"\b(no|without a|don't need a) (lift|elevator)\b", low):
        found["clear"] = ["lift_required"]
    elif re.search(r"\b(lift|elevator)\b", low):
        found["lift_required"] = True
    return found


def _home(low: str, context: dict) -> str | None:
    if m := re.search(r"\bl\d{3}\b", low):
        return m[0].upper()
    for word, index in ORDINALS.items():
        if re.search(rf"\b{word}\b", low) and index < len(context["shown_homes"]):
            return context["shown_homes"][index]["code"]
    return None


def _day(low: str, today: date) -> date | None:
    if "tomorrow" in low:
        return today + timedelta(days=1)
    for number, name in enumerate(DAYS):
        if name in low:
            return today + timedelta(days=(number - today.weekday()) % 7 or 7)
    return None


def _found(content: dict) -> Reply:
    if content["total"]:
        return Reply(kind="results", text="Here is what matches. Tell me which one you'd like to see."
                     if content["total"] > 1 else "One home matches. Would you like to see it?")
    suggestion = content["suggestion"]
    if not suggestion:
        return Reply(kind="info", text="Nothing on our list is close to that right now.")
    detail = f" to €{suggestion['to_eur']:,}" if "to_eur" in suggestion else ""
    return Reply(kind="question", text=f"Nothing matches all of that. Would you like to {suggestion['change']}{detail}?")
