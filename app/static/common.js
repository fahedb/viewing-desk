"use strict";
const csrf = document.querySelector('meta[name="csrf"]').content;

async function request(url, body) {
  const options = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf },
    body: JSON.stringify(body),
  };
  const response = await fetch(url, options);
  if (response.status === 401) { location.reload(); throw new Error("Please sign in again."); }
  const data = await response.json().catch(() => ({}));
  if (!response.ok && !data.state) throw new Error(data.detail || "Something went wrong. Try again.");
  return data;
}

function element(html) {
  const holder = document.createElement("template");
  holder.innerHTML = html.trim();
  return holder.content.firstElementChild;
}

/* Replace only the messages that changed, so typed text and focus in the others survive. */
function updateThread(list, messages, known) {
  let added = false;
  for (const message of messages) {
    if (known.get(message.id) === message.digest) continue;
    const fresh = element(message.html);
    const old = list.querySelector(`[data-id="${message.id}"]`);
    if (old) old.replaceWith(fresh);
    else { list.append(fresh); added = true; }
    known.set(message.id, message.digest);
  }
  return added;
}

function replaceIfChanged(node, html) {
  if (node.dataset.html === html) return;
  node.dataset.html = html;
  node.innerHTML = html;
}
