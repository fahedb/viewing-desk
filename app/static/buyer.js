"use strict";
const list = document.getElementById("thread");
const activity = document.getElementById("activity");
const criteria = document.getElementById("criteria");
const composer = document.getElementById("composer");
const input = document.getElementById("message");
const known = new Map();
let busy = false;
let failed = null; // a message that did not reach the server

function show(state, first = false) {
  const added = updateThread(list, state.messages, known);
  if (!criteria.querySelector("details[open]")) replaceIfChanged(criteria, state.criteria);
  document.body.dataset.mode = state.mode;
  document.body.classList.toggle("is-started", state.started);
  if (added || first) {
    list.querySelectorAll(".is-sending").forEach((node) => node.remove());
    scrollDown(first);
  }
}

function scrollDown(instant) {
  const last = list.lastElementChild;
  if (!last) return;
  const still = instant || matchMedia("(prefers-reduced-motion: reduce)").matches;
  // A tall answer starts at its first line; a short one sits just above the composer.
  const block = last.offsetHeight > innerHeight * 0.6 ? "start" : "end";
  (activity.textContent ? activity : last).scrollIntoView({ block, behavior: still ? "instant" : "smooth" });
}

function setBusy(value, text = "") {
  busy = value;
  document.body.classList.toggle("is-busy", value);
  composer.querySelector("button").disabled = value;
  activity.textContent = text;
}

async function act(url, body, waiting = "One moment…") {
  if (busy) return;
  setBusy(true, waiting);
  try {
    const { state } = await request(url, body);
    setBusy(false);
    show(state);
  } catch (error) {
    setBusy(false, error.message);
  }
}

async function send(text, id = crypto.randomUUID()) {
  if (busy || !text.trim()) return;
  failed = null;
  setBusy(true, "Checking our homes…");
  list.querySelectorAll(".is-sending").forEach((node) => node.remove());
  const waiting = element('<li class="message from-buyer is-sending"><p class="words"></p></li>');
  waiting.querySelector(".words").textContent = text;
  if (document.body.dataset.mode === "broker") activity.textContent = "Sending…";
  document.body.classList.add("is-started");
  list.append(waiting);
  scrollDown();
  try {
    const { state } = await request("/api/messages", { client_id: id, text });
    waiting.remove();
    setBusy(false);
    show(state);
  } catch (error) {
    setBusy(false, `Your message was not sent. ${error.message} `);
    failed = { text, id }; // the same ID, so a retry never creates a second message
    const retry = element('<button type="button" class="secondary">Try again</button>');
    retry.addEventListener("click", () => send(failed.text, failed.id));
    activity.append(retry);
  }
  input.focus({ preventScroll: true });
}

composer.addEventListener("submit", (event) => {
  event.preventDefault();
  if (busy) return;
  const text = input.value;
  input.value = "";
  resize();
  send(text);
});
input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); composer.requestSubmit(); }
});
function resize() { input.style.height = "auto"; input.style.height = `${Math.min(input.scrollHeight, 140)}px`; }
input.addEventListener("input", resize);

document.addEventListener("click", (event) => {
  const example = event.target.closest(".example");
  if (example) return void send(example.textContent);
  const button = event.target.closest("[data-post]");
  if (button) act(button.dataset.post, {});
  for (const open of criteria.querySelectorAll("details[open]")) if (!open.contains(event.target)) open.open = false;
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") criteria.querySelectorAll("details[open]").forEach((node) => { node.open = false; node.querySelector("summary").focus(); });
});

document.addEventListener("submit", async (event) => {
  const form = event.target.closest("[data-form]");
  if (!form) return;
  event.preventDefault();
  if (busy) return;
  const problem = form.querySelector(".field-error");
  problem.textContent = "";
  setBusy(true, "One moment…");
  try {
    const { state } = await request(form.dataset.form, Object.fromEntries(new FormData(form)));
    setBusy(false);
    form.closest("details")?.removeAttribute("open");
    show(state);
  } catch (error) {
    setBusy(false);
    problem.textContent = error.message;
    form.querySelector("input:not([type=hidden]), select")?.focus();
  }
});

async function poll() {
  if (!busy && !document.hidden) {
    try { const { state } = await request("/api/state"); if (!busy) show(state); } catch { /* the next poll tries again */ }
  }
  setTimeout(poll, 2000);
}

const initial = JSON.parse(document.getElementById("initial").textContent);
for (const [id, digest] of initial.digests) known.set(id, digest);
document.body.dataset.mode = initial.mode;
document.body.classList.toggle("is-started", initial.started);
scrollDown(true);
setTimeout(poll, 2000);
