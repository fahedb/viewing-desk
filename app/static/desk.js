"use strict";
const initial = JSON.parse(document.getElementById("initial").textContent);
const thread = document.getElementById("thread");
const notice = document.getElementById("notice");
const known = new Map(initial.digests);
const query = initial.conversation ? `?conversation=${initial.conversation}` : "";
const base = `/desk/api/conversations/${initial.conversation}`;
let busy = false;

function show(state) {
  replaceIfChanged(document.getElementById("queue"), state.queue);
  const homes = document.getElementById("homes");
  if (homes) replaceIfChanged(homes, state.homes);
  if (!thread || !state.messages) return;
  const nearEnd = thread.scrollHeight - thread.scrollTop - thread.clientHeight < 120;
  document.body.dataset.mode = state.mode;
  replaceIfChanged(document.getElementById("lead-header"), state.header);
  replaceIfChanged(document.getElementById("facts"), state.facts);
  const log = document.getElementById("log");
  const following = log.scrollHeight - log.scrollTop - log.clientHeight < 60;
  replaceIfChanged(document.getElementById("events"), state.activity);
  if (following) log.scrollTop = log.scrollHeight;
  updateThread(thread, state.messages, known);
  if (nearEnd) thread.scrollTop = thread.scrollHeight;
}

async function act(url, body, done = "") {
  if (busy) return false;
  busy = true;
  notice.textContent = "";
  try {
    const data = await request(url, body);
    show(data.state);
    notice.textContent = typeof done === "function" ? done(data) : done;
    return true;
  } catch (error) {
    notice.textContent = error.message;
    return false;
  } finally { busy = false; }
}

document.addEventListener("click", async (event) => {
  const action = event.target.closest("[data-act]");
  if (action) {
    const kind = action.dataset.act;
    if (await act(`${base}/${kind}`, {})) document.getElementById(kind === "take-over" ? "reply-text" : "tab-talk")?.focus();
  }
  const sold = event.target.closest("[data-sold]");
  if (sold) askSold(sold.dataset.sold, Number(sold.dataset.visits));
});

document.getElementById("reply")?.addEventListener("submit", async (event) => {
  event.preventDefault();
  const field = document.getElementById("reply-text");
  if (field.value.trim() && await act(`${base}/reply`, { text: field.value })) {
    field.value = "";
    thread.scrollTop = thread.scrollHeight;
  }
  field.focus();
});

const dialog = document.getElementById("confirm-sold");
let sellingCode = "";
function askSold(code, visits) {
  sellingCode = code;
  document.getElementById("sold-title").textContent = `Mark ${code} as sold?`;
  document.getElementById("sold-text").textContent = visits
    ? `New viewings will be refused. ${visits} booked ${visits === 1 ? "viewing needs" : "viewings need"} your review.`
    : "New viewings will be refused. No booked viewing is affected.";
  dialog.showModal();
}
document.getElementById("sold-no").addEventListener("click", () => dialog.close());
document.getElementById("sold-yes").addEventListener("click", async () => {
  dialog.close();
  await act(`/desk/api/listings/${sellingCode}/sold${query}`, {}, (data) =>
    `${sellingCode} is marked as sold.${data.affected ? " Affected buyers are at the top of the list." : ""}`);
});

const tabs = [...document.querySelectorAll('[role="tab"]')];
function openTab(tab) {
  for (const other of tabs) {
    const chosen = other === tab;
    other.setAttribute("aria-selected", chosen);
    other.tabIndex = chosen ? 0 : -1;
    const panel = document.getElementById(other.getAttribute("aria-controls"));
    panel.hidden = !chosen;
    if (chosen && panel.id === "log") panel.scrollTop = panel.scrollHeight;
  }
}
for (const tab of tabs) {
  tab.addEventListener("click", () => openTab(tab));
  tab.addEventListener("keydown", (event) => {
    if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
    const next = tabs[(tabs.indexOf(tab) + 1) % tabs.length];
    openTab(next);
    next.focus();
  });
}

async function poll() {
  if (!busy && !document.hidden) {
    try { const { state } = await request(`/desk/api/state${query}`); if (!busy) show(state); } catch { /* the next poll tries again */ }
  }
  setTimeout(poll, 2000);
}
if (thread) thread.scrollTop = thread.scrollHeight;
poll();
