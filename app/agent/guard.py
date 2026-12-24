"""Checks the assistant's text against the records before a buyer sees it.

Every price, home code and time in the text must come from a tool result, the saved state or the buyer's own
message, and the text may not claim that something was booked or sent.
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from app.inventory import time_label
from app.models import Listing, Slot

CODE = re.compile(r"\bL\d{3}\b", re.IGNORECASE)
AMOUNT = re.compile(r"(?:€|EUR)\s*(\d[\d.,\s]*\d|\d)\s*(k\b)?|(\d[\d.,\s]*\d|\d)\s*(k\b|€|euros?\b|EUR\b)", re.IGNORECASE)
LARGE = re.compile(r"\b\d{1,3}(?:[.,]\d{3})+\b|\b\d{5,}\b")
CLOCK = re.compile(r"\b([01]?\d|2[0-3])[:.]([0-5]\d)(?!\d)\s*([ap]\.?m\b)?|\b(1[0-2]|[1-9])\s*([ap]\.?m\b)", re.IGNORECASE)
DONE = re.compile(
    r"\b(?:is|are|was|been|you're|it's|that's|now|all)\s+(?:now\s+|all\s+|already\s+|successfully\s+)*"
    r"(?:booked|confirmed|reserved|held|scheduled)\b", re.IGNORECASE)
CLAIM = re.compile(
    r"\b(?:I|we)(?:'ve| have|'ll have)?\s+(?:just\s+|now\s+|already\s+)*"
    r"(?:booked|confirmed|reserved|scheduled|held|emailed|sent|called|texted|notified)\b", re.IGNORECASE)
CONDITION = re.compile(r"\b(?:until|once|when|before|after|if|unless|not|never|nothing|no|isn't|aren't|hasn't)\b"
                       r"|n't\b", re.IGNORECASE)


@dataclass
class Facts:
    codes: set[str] = field(default_factory=set)
    amounts: set[int] = field(default_factory=set)
    times: set[str] = field(default_factory=set)
    has_booking: bool = False

    @classmethod
    def start(cls, context: dict, buyer_text: str) -> "Facts":
        facts = cls(codes_in(buyer_text), amounts_in(buyer_text), times_in(buyer_text), bool(context["booked_viewings"]))
        budget = context["criteria"]["max_price_eur"]
        if budget:
            facts.amounts.add(budget)
        for home in context["shown_homes"]:
            facts.codes.add(home["code"])
            facts.amounts.add(home["price_eur"])
        for entry in context["shown_times"] + context["booked_viewings"]:
            facts.codes.add(entry["home"])
            facts.times.add(entry["time"])
        return facts

    def add_homes(self, homes: Iterable[Listing], limit_cents: int | None = None) -> None:
        for home in homes:
            self.codes.add(home.code)
            self.amounts.add(home.price_cents // 100)
            if limit_cents:
                self.amounts |= {limit_cents // 100, (limit_cents - home.price_cents) // 100}

    def add_slots(self, slots: Iterable[Slot]) -> None:
        self.times |= {time_label(s.starts_at) for s in slots}


def codes_in(text: str) -> set[str]:
    return {m.upper() for m in CODE.findall(text)}


def amounts_in(text: str) -> set[int]:
    found = set()
    for m in AMOUNT.finditer(text):
        digits = re.sub(r"\D", "", m[1] or m[3])
        found.add(int(digits) * (1000 if (m[2] or m[4] or "").lower() == "k" else 1))
    return found | {int(re.sub(r"\D", "", m)) for m in LARGE.findall(text)}


def times_in(text: str) -> set[str]:
    found = set()
    for m in CLOCK.finditer(text):
        hour, minute, half = int(m[1] or m[4]), m[2] or "00", (m[3] or m[5] or "").lower()
        if half:
            hour = hour % 12 + (12 if half.startswith("p") else 0)
        found.add(f"{hour:02d}:{minute}")
    return found


def problem_with(text: str, facts: Facts) -> str | None:
    if not text.strip() or len(text) > 700:
        return "Write one to three short sentences."
    if codes_in(text) - facts.codes:
        return "It names a home that no tool returned."
    if amounts_in(text) - facts.amounts:
        return "It states an amount that no tool returned."
    if times_in(text) - facts.times:
        return "It states a time that no tool returned."
    if CLAIM.search(text):
        return "It claims an action that you can't take."
    if not facts.has_booking:
        for m in DONE.finditer(text):
            sentence_start = max(text.rfind(c, 0, m.start()) for c in ".!?\n") + 1
            if not CONDITION.search(text[sentence_start:m.start()]):
                return "It says a viewing is booked, but nothing is booked yet."
    return None
