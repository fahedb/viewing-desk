"""One assistant turn: a limited number of tool calls, a time limit, then one reply or an honest failure."""

import logging
import time

from app import flow
from app.agent.contract import Adapter, Brief, ModelFailed
from app.agent.guard import Facts
from app.agent.tools import Toolbox, snapshot
from app.db import Database
from app.flow import Paused
from app.models import Message
from app.security import redact

log = logging.getLogger("viewing_desk")
HISTORY = 12  # recent messages sent to the model


def receive(database: Database, adapter: Adapter, conversation_id: int, client_id: str, text: str) -> None:
    """Save the buyer's message once and answer it. A repeated client_id never starts a second turn."""
    with database.begin() as ctx:
        conversation = flow.lock(ctx, conversation_id, automatic=False)
        message = ctx.db.query(Message).filter_by(conversation_id=conversation_id, client_message_id=client_id).first()
        if message is None:
            message = flow.say(ctx, conversation, text, role="buyer")
            message.client_message_id = client_id
            message.turn_status = "pending" if conversation.mode == "assistant" else "done"
            flow.audit(ctx, conversation_id, "buyer", "message received", turn=message.id)
            if conversation.mode == "broker":
                flow.alert(ctx, conversation, "buyer_message", "A buyer wrote in a conversation you are handling.")
        message_id = message.id
        if message.turn_status != "pending":
            return
    with database.turn_lock(conversation_id):
        _answer(database, adapter, conversation_id, message_id)


def _answer(database: Database, adapter: Adapter, conversation_id: int, message_id: int) -> None:
    with database.begin() as ctx:
        conversation = flow.lock(ctx, conversation_id, automatic=False)
        message = ctx.db.get(Message, message_id)
        if message.turn_status != "pending":
            return  # another request with the same ID finished it while this one waited
        if conversation.mode == "broker":
            message.turn_status = "done"
            return
        epoch, name = conversation.epoch, conversation.buyer.first_name
        recent = ctx.db.query(Message).filter(Message.conversation_id == conversation_id, Message.id < message_id,
                                              Message.role != "system").order_by(Message.id.desc()).limit(HISTORY).all()
        context = snapshot(ctx, conversation)
        brief = Brief(context, [(m.role, redact(m.text, name)) for m in reversed(recent)], redact(message.text, name))

    toolbox = Toolbox(database, conversation_id, epoch, message_id, brief.message, Facts.start(context, brief.message))
    try:
        try:
            _run(toolbox, adapter, brief, database.settings.turn_seconds, database.settings.max_tool_calls)
        except ModelFailed as exc:
            toolbox.give_up(str(exc))
        except Paused:
            raise
        except Exception:
            log.exception("A turn failed unexpectedly (message %s).", message_id)
            toolbox.give_up("internal_error")
    except Paused:
        with database.begin() as ctx:
            ctx.db.get(Message, message_id).turn_status = "done"
            flow.audit(ctx, conversation_id, "assistant", "turn stopped", "stopped", turn=message_id,
                       reason="broker took over")


def _run(toolbox: Toolbox, adapter: Adapter, brief: Brief, seconds: float, max_calls: int) -> None:
    deadline = time.monotonic() + seconds
    session = adapter.open(brief)
    used = refused = 0
    while True:
        started = time.monotonic()
        if started >= deadline:
            raise ModelFailed("time_limit")
        step = session.step(deadline - started)
        toolbox.log_model(step, int((time.monotonic() - started) * 1000))
        if time.monotonic() >= deadline:
            raise ModelFailed("time_limit")
        if step.calls:
            results = []
            for call in step.calls:
                if used >= max_calls:
                    raise ModelFailed("tool_limit")
                used += 1
                results.append(toolbox.run(call))
                if toolbox.finished:
                    return
            session.add_results(results)
            continue
        problem = toolbox.publish(step.reply) if step.reply else "It did not match the required format."
        if problem is None:
            return
        refused += 1
        with toolbox.database.begin() as ctx:
            flow.audit(ctx, toolbox.conversation_id, "assistant", "reply refused", "refused", turn=toolbox.message_id,
                       reason=problem)
        if refused > 1:
            if toolbox.publish_own_words():
                return
            raise ModelFailed("reply_refused")
        session.reject(problem)
