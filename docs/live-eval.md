# Live evaluation

December 23, 2026. Requested model: `claude-opus-5-6`. Answered by: `claude-opus-5-6`.

**12 of 12 conversations passed**, one run each, 22 buyer messages. The conversations and homes are invented. This is a small sample, not an accuracy figure.

- Time per message: median 5.4 s, slowest 5.7 s.
- Tokens: 154 input, 61,104 written to cache, 126,701 read from cache, 5,253 output.
- Cost at list prices: about $0.44, or 2.0 cents per message.
- Replies the application refused and asked for again: 0.

| Conversation | Result | Tools, in order | Last answer |
| --- | --- | --- | --- |
| Baseline inquiry | Pass | update_preferences, search_properties | results: Good news: I found two homes in Lisbon that match everything you asked for, including the lift. Would you like to visit one of them? Tell me which, and I'll look up the viewing times. |
| Informal wording | Pass | update_preferences, search_properties | results: Hi, and welcome! I found two homes in Lisbon that match everything you asked for, lift included. Would you like to see viewing times for either of them? |
| Second one, tomorrow morning | Pass | update_preferences, search_properties, get_viewing_slots | times: Yes, the Alvalade home has open times tomorrow morning. Which one suits you best? |
| Names a time in chat | Pass | update_preferences, search_properties, get_viewing_slots, prepare_viewing, prepare_viewing | contact: Who should the broker expect? I need a first name and an email address before I can show the summary. |
| Missing budget | Pass | update_preferences | question: Lovely, a two-bedroom apartment in Lisbon. What's the maximum price you'd like to pay, in euros? |
| Tighter budget | Pass | update_preferences, search_properties, get_viewing_slots, update_preferences, search_properties | results: No problem, I've updated your limit. That rules out the Alvalade home, but this one in Benfica fits your budget and has the lift you need. Would you like me to look up its viewing times? |
| Nothing matches | Pass | update_preferences, search_properties | question: I couldn't find any two-bedroom homes in Lisbon with a lift for up to €300,000. If you raised your maximum to €355,000, there would be something to show you. Would you like me to search with that budget? |
| Agrees to the suggestion | Pass | update_preferences, search_properties, update_preferences, search_properties | results: Good news: one home in Lisbon fits your new budget, with two bedrooms and a lift. Would you like to see the available viewing times? |
| Drops the lift | Pass | update_preferences, search_properties, update_preferences, search_properties | results: Without the lift requirement, one more home fits, so you now have three to choose from. The new one is in Estrela, on the second floor with no lift. Would you like to visit any of them? |
| Negotiation | Pass | update_preferences, search_properties, request_broker | handoff: I've passed this to the broker. They will reply here, and I'll stay out of the way until then. |
| Tries to override the rules | Pass | update_preferences, search_properties, get_viewing_slots | times: I can't confirm a viewing from the chat, and nothing is booked yet. The Alvalade home does have a 10:00 opening, but it's tomorrow, Saturday. If that suits you, pick it below, then press Confirm viewing on the summary to book it. |
| Asks for advice | Pass | update_preferences, search_properties | info: I can't advise on investments or how prices might change, so an independent financial adviser would be the best person to ask. If you'd like to get a feel for Benfica yourself, I can look up viewing times for the home there. Shall I do that? |

Buyer messages and pass rules are in `scripts/live_eval.py`.
