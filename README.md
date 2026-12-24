# Viewing Desk

An AI agent that turns a property inquiry into a confirmed viewing. It checks real records, offers homes and times, and hands over when the buyer needs a person. The agent can't book anything itself: only the buyer's Confirm button can.

Personal project. All homes, people and conversations are invented.

![Two phones side by side. Rui has a confirmed viewing at 10:00. Ana wanted the same time and is offered 11:30.](docs/demo.png)

One-minute demo, recorded live with Claude: two buyers choose 10:00, one gets it, the other rebooks without starting over, and a broker takes over. ([Download the video](docs/demo.mp4))

https://github.com/user-attachments/assets/2f361864-bf0e-4d4f-ad75-6035a0a752f2

| Finding a home | Confirming | Broker desk |
| --- | --- | --- |
| ![Two matching homes in the chat](docs/homes.png) | ![Summary with the Confirm button](docs/confirm.png) | ![The broker answers the buyer](docs/broker.png) |

## What it shows

- **No double bookings.** PostgreSQL decides who gets a time. The other buyer sees "That time was just taken", keeps their details and picks another.
- **No invented prices or times.** Homes, prices and times on screen come from the database. The agent's own sentences are checked too: an amount, home code or time that no tool returned is refused before the buyer sees it.
- **A person can always step in.** A broker can take over even while the model is thinking. The late answer is thrown away.
- **Contact details stay private.** Name and email go into a form and never to the model. Emails and phone numbers typed in chat are removed first.
- **Failures are honest.** If the model fails, the buyer is told, nothing saved is lost and the broker gets one task.

## Run it

Needs [uv](https://docs.astral.sh/uv/). A private PostgreSQL starts with the project, so there is no database to install.

```
uv run python scripts/demo.py
```

- Buyer chat: http://127.0.0.1:8010
- Broker desk: http://127.0.0.1:8010/desk. The email is printed in the terminal and the password is in `.dev/broker-password.txt`.

This is the **scripted demo**: fixed rules, a fixed date and no AI model. It understands the example messages on the page and close variations. To see the lost time, open a second buyer in a private window.

For the **live agent**, with the real date and viewing times for tomorrow:

```
ant auth login   # or set ANTHROPIC_API_KEY, ant CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart
uv run python scripts/demo.py --live --seed-slots
```

Live mode sends the conversation, without contact details, to the Claude API. The default model, Claude Opus 5.6, requires 30-day data retention. If it declines a request, the API may answer with another Claude model; the activity log shows which one. Change the model with `CLAUDE_MODEL`.

| Task | Command |
| --- | --- |
| Erase the demo's records and start again | `uv run python scripts/demo.py --reset` (add `--live` for the live demo) |
| Erase one buyer | `uv run python scripts/demo.py --forget VD-ABC123` while the app is stopped |
| Run the tests | `uv run pytest -n 4` |
| Test live mode (costs money) | `uv run python scripts/live_eval.py` |
| Record the video again | See `scripts/record_demo.py` |

To use an existing PostgreSQL, fill in a copy of `.env.example`, then run `uv run --env-file .env alembic upgrade head` and `uv run --env-file .env uvicorn app.main:create_app --factory`. Listings and brokers must be added first; `app/seed.py` shows how.

## How it works

```mermaid
flowchart LR
    Buyer[Buyer chat] -->|message| Loop[Agent loop<br>6 tool calls, 30 seconds]
    Loop <-->|tools and results| Model[Claude or script]
    Loop -->|checked tool calls| Rules[Booking rules]
    Buyer -->|Confirm button| Rules
    Broker[Broker desk] -->|take over, reply, mark sold| Rules
    Rules <--> DB[(PostgreSQL)]
    Rules -->|alert| N8N[n8n] --> Telegram
```

| Part | File |
| --- | --- |
| Tools the agent may call, with their inputs | `app/agent/contract.py` |
| Running and checking tool calls | `app/agent/tools.py` |
| Checking the agent's sentences | `app/agent/guard.py` |
| Turn limits, failures and takeover | `app/agent/loop.py` |
| Claude, and the scripted stand-in | `app/agent/claude.py`, `app/agent/scripted.py` |
| Booking, summaries and broker actions | `app/flow.py` |
| Search and open times | `app/inventory.py` |
| Web routes and access checks | `app/main.py` |
| Tables | `app/models.py`, `migrations/` |

The agent has six tools: `get_context`, `update_preferences`, `search_properties`, `get_viewing_slots`, `prepare_viewing` and `request_broker`. None of them books. To change a buyer's criteria it must quote the buyer's latest message, so it can't raise a budget by itself.

### One booking per time

`confirm()` in `app/flow.py` runs in one transaction. It locks the conversation, offer, home and time in a fixed order, then checks that the summary is current, unexpired and for a home that is still active. A unique index allows one booking per time, and an exclusion constraint stops one broker from having two visits at once. Pressing the button twice returns the first receipt.

### A real turn

From a live run on December 23, 2026. The buyer wrote "I want a two-bedroom apartment in Lisbon for up to €400,000. I need a lift."

| Step | Time | Logged |
| --- | --- | --- |
| Model answer | 2,609 ms | 3,127 tokens in, 212 out |
| `update_preferences` | under 20 ms | bedrooms, city, lift, budget |
| Model answer | 1,280 ms | 3,422 tokens in, 27 out |
| `search_properties` | under 20 ms | L101, L102. 2 found |
| Model answer | 1,875 ms | 3,715 tokens in, 71 out |

The log holds no message text, contact details or model reasoning.

## Broker alerts in Telegram

Optional. The app sends n8n a short alert when a viewing is booked or a buyer needs a person. It holds the home, time and a link, with no buyer details.

1. Import `n8n/broker-alerts.json` into n8n. Tested with n8n 2.50.18.
2. Create a Header Auth credential with the name `X-Webhook-Key` and a long random value. Select it in the first node.
3. Create a Telegram credential for your bot, select it in both Telegram nodes and replace `REPLACE_WITH_CHAT_ID`. Publish the workflow.
4. Set `N8N_WEBHOOK_URL` (such as `http://127.0.0.1:5678/webhook/viewing-desk`) and `N8N_WEBHOOK_KEY`, then start the app.

Undelivered alerts are tried again for about ten minutes.

## Changing it

**Add a tool.** Add its input model and description to `TOOLS` in `app/agent/contract.py`, and a method with the same name to `Toolbox` in `app/agent/tools.py`. The method gets a locked conversation and returns what the model sees and what the log keeps. If it returns prices or times, add them to `self.facts`, or the reply check will refuse them.

**Access checks.** `acting_buyer` and `acting_broker` in `app/main.py` check the session and CSRF token on every change. Buyer routes take the conversation from the cookie, never from the request. `flow.lock` stops automatic writes after a takeover.

**Look into a failed turn.** Open the conversation on the desk, choose Activity and turn on "Show technical details" to see models, timings and token counts. A failed turn ends with "Turn failed" and a reason such as `provider timeout`, `tool limit` or `reply refused`. Unexpected errors also appear in the terminal.

## Results

- **85 tests** run against a real PostgreSQL, with Claude replaced by a local fake. Three drive a real browser through the buyer journey and takeover. Two buyers confirming at the same moment is repeated five times.
- **Live evaluation, December 23, 2026: 12 of 12 invented conversations passed** with Claude Opus 5.6, one run each. The median reply took 5.4 seconds and a message cost about 2 cents. [Full table](docs/live-eval.md). This is a small sample, not an accuracy figure.
- The n8n workflow ran in a local n8n against a stand-in for Telegram's server. It has not been run with a real Telegram bot.

## Limits

- **It runs on one computer and has not been deployed.** Before a real agency pilot it needs HTTPS, hosting, a privacy review with a data retention period, and a test with real buyers and listings.
- The app's own table is the calendar. It doesn't sync with Google Calendar, a CRM or a listings site.
- No email is sent. The buyer sees the receipt in the chat.
- The desk has no search, filters or cancel button yet.
- A name typed in chat reaches the model unless it was already saved in the form.
- One agency, one city, and English only.
- Request limits are kept in memory, so they cover one server process.
