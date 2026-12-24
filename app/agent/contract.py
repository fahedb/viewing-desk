"""What the assistant may ask for, and what it may answer. Shared by the Claude and scripted adapters."""

from dataclasses import dataclass, field
from datetime import date
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class GetContext(Strict):
    pass


class UpdatePreferences(Strict):
    evidence: str = Field(min_length=1, max_length=300, description=(
        "The exact words from the buyer's latest message that support this change."))
    city: str | None = Field(None, max_length=60)
    district: str | None = Field(None, max_length=60)
    max_price_eur: int | None = Field(None, description="Maximum price in whole euros.")
    bedrooms: int | None = None
    bedrooms_or_more: bool | None = Field(None, description="True only if the buyer asked for a minimum.")
    lift_required: bool | None = None
    clear: list[Literal["district", "lift_required"]] | None = Field(
        None, description="Requirements the buyer has dropped.")


class SearchProperties(Strict):
    pass


class GetViewingSlots(Strict):
    listing_code: str = Field(max_length=10)
    day: date | None = Field(None, description="Local date, YYYY-MM-DD. Leave out for every open day.")
    part_of_day: Literal["any", "morning", "afternoon", "evening"] = "any"


class PrepareViewing(Strict):
    listing_code: str = Field(max_length=10)
    slot_id: int = Field(description="An ID returned by get_viewing_slots.")


class RequestBroker(Strict):
    reason: Literal["human_request", "negotiation", "ambiguity"]
    summary: str = Field(min_length=1, max_length=300, description=(
        "One factual sentence for the broker. No contact details."))


@dataclass(frozen=True)
class Tool:
    model: type[Strict]
    description: str


TOOLS: dict[str, Tool] = {
    "get_context": Tool(GetContext, (
        "Read this buyer's saved criteria, the homes and times shown last, the selected home and any booking.")),
    "update_preferences": Tool(UpdatePreferences, (
        "Save criteria the buyer stated in their latest message. Send only what changed; everything else is kept.")),
    "search_properties": Tool(SearchProperties, (
        "Find active homes that match the saved criteria. Needs a city, a maximum budget and a number of bedrooms. "
        "Returns at most three homes, cheapest first, and the total. If nothing matches, it returns one change "
        "you can suggest.")),
    "get_viewing_slots": Tool(GetViewingSlots, "Get the open viewing times for one home."),
    "prepare_viewing": Tool(PrepareViewing, (
        "Show the buyer a summary for one offered time, or a contact form if details are missing. This ends your "
        "turn. It does not book: only the buyer's Confirm viewing button does.")),
    "request_broker": Tool(RequestBroker, (
        "Hand the conversation to the human broker. This ends your turn and pauses you until the broker returns "
        "the conversation.")),
}


class Reply(Strict):
    """The assistant's final answer. Cards and times are added by the application from its own records."""

    kind: Literal["question", "results", "times", "info"] = Field(description=(
        "results: show the homes from this turn's search. times: show the times from this turn's lookup. "
        "question: ask the buyer one thing. info: anything else."))
    text: str = Field(description="One to three short sentences of plain text.")


@dataclass(frozen=True)
class Call:
    id: str
    name: str
    input: dict


@dataclass(frozen=True)
class Result:
    call_id: str
    content: dict
    is_error: bool = False


@dataclass(frozen=True)
class Step:
    """One model answer: tool calls, or a final reply."""

    calls: list[Call] = field(default_factory=list)
    reply: Reply | None = None
    usage: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Brief:
    """Everything the model gets at the start of a turn. Contact details are already removed."""

    context: dict
    history: list[tuple[str, str]]  # (role, text), oldest first, without the latest message
    message: str


class ModelFailed(RuntimeError):
    """The model gave no usable answer. The message is a short code that is safe to log."""


class Session(Protocol):
    def step(self, seconds_left: float) -> Step: ...
    def add_results(self, results: list[Result]) -> None: ...
    def reject(self, problem: str) -> None: ...


class Adapter(Protocol):
    def open(self, brief: Brief) -> Session: ...
