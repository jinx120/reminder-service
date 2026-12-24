const API = "/api/reminders";
const POLL_MS = 10000;
const UNDO_MS = 6000;
const PREVIEW_MS = 200;

let config = { timezone: "UTC", default_snooze_min: 15, max_snoozes: 20 };
let reminders = [];
let editing = null;                 // the reminder open in the edit dialog
const pendingDeletes = new Map();   // id -> timeout handle
const picked = { when: "", repeat: "" };   // phrases chosen with the chips

const $ = (id) => document.getElementById(id);

// --- formatting ----------------------------------------------------------

/** YYYY-MM-DD for an instant, in the server's timezone. */
function dayKey(date) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: config.timezone }).format(date);
}

/** Absolute time in the server's timezone. */
function formatAbsolute(iso) {
  if (!iso) return "—";
  return new Date(iso).toLocaleString([], {
    timeZone: config.timezone,
    month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
  });
}

/** "in 2h" / "3 days ago" — the reading that actually answers "is this urgent?". */
function formatRelative(iso, now = new Date()) {
  if (!iso) return "";
  const seconds = Math.round((new Date(iso) - now) / 1000);
  const units = [
    ["day", 86400], ["hour", 3600], ["minute", 60], ["second", 1],
  ];
  const relative = new Intl.RelativeTimeFormat([], { numeric: "auto", style: "narrow" });
  for (const [unit, size] of units) {
    if (Math.abs(seconds) >= size || unit === "second") {
      return relative.format(Math.round(seconds / size), unit);
    }
  }
  return "";
}

/** Wall clock in the server's zone, in the shape datetime-local wants. */
function toLocalInput(iso) {
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", {
      timeZone: config.timezone, hourCycle: "h23",
      year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit",
    }).formatToParts(new Date(iso)).map((p) => [p.type, p.value])
  );
  return `${parts.year}-${parts.month}-${parts.day}T${parts.hour}:${parts.minute}`;
}

// --- toasts --------------------------------------------------------------

function toast(message, { error = false, actionLabel = null, onAction = null } = {}) {
  const element = document.createElement("div");
  element.className = error ? "toast error" : "toast";

  const text = document.createElement("span");
  text.textContent = message;                       // textContent, never innerHTML
  element.append(text);

  const dismiss = () => element.remove();

  if (actionLabel) {
    const action = document.createElement("button");
    action.textContent = actionLabel;
    action.addEventListener("click", () => { onAction(); dismiss(); });
    element.append(action);
  }

  document.getElementById("toasts").append(element);
  setTimeout(dismiss, error ? 6000 : UNDO_MS);
  return element;
}

/** Turn a failed response into the server's own message where there is one. */
async function reportFailure(response, fallback) {
  const body = await response.json().catch(() => null);
  const detail = body && body.detail;
  toast(typeof detail === "string" ? detail : fallback, { error: true });
}

// --- data ----------------------------------------------------------------

async function send(url, method, body) {
  return fetch(url, {
    method,
    headers: body ? { "content-type": "application/json" } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
}

async function loadConfig() {
  const response = await fetch("/api/config");
  if (response.ok) config = await response.json();
}

async function loadReminders() {
  let response;
  try {
    response = await fetch(API);
  } catch {
    return;                         // offline blip; the next poll retries
  }
  if (!response.ok) {
    toast("Could not load reminders.", { error: true });
    return;
  }
  reminders = await response.json();
  render();
}

// --- adding --------------------------------------------------------------

/** The chips are just words added to the sentence, so there is one reading of it. */
function sentence() {
  const text = $("text").value.trim();
  return text && [text, picked.repeat, picked.when].filter(Boolean).join(" ");
}

let previewTimer = null;
let previewSeq = 0;

function schedulePreview() {
  clearTimeout(previewTimer);
  previewTimer = setTimeout(updatePreview, PREVIEW_MS);
  $("add-form").querySelector(".primary").disabled = !$("text").value.trim();
}

async function updatePreview() {
  const preview = $("preview");
  const text = sentence();
  const seq = ++previewSeq;
  if (!text) {
    preview.hidden = true;
    return;
  }
  const response = await send("/api/quick/preview", "POST", { text });
  const body = await response.json().catch(() => null);
  if (seq !== previewSeq) return;   // a newer keystroke already answered
  preview.hidden = false;
  preview.classList.toggle("error", !response.ok);
  if (!response.ok) {
    preview.textContent = typeof body?.detail === "string" ? body.detail : "I can't read that.";
    return;
  }
  preview.replaceChildren(
    span(body.title || "…what?", "title"),
    span(`🕐 ${body.when_text}`),
  );
  if (body.repeat_text) preview.append(span(`🔁 ${body.repeat_text}`));
  if (body.nag_text) preview.append(span(`🔔 ${body.nag_text}`));
  if (body.assumed) preview.append(span("No time given, so an hour from now", "muted"));
}

function pickChip(event) {
  const button = event.target.closest("button");
  if (!button) return;
  const group = event.currentTarget;
  const kind = group.dataset.kind;
  picked[kind] = picked[kind] === button.dataset.phrase ? "" : button.dataset.phrase;
  paintChips();
  schedulePreview();
}

function paintChips() {
  for (const button of document.querySelectorAll(".chips button")) {
    const on = picked[button.parentElement.dataset.kind] === button.dataset.phrase;
    button.setAttribute("aria-pressed", String(on));
  }
}

async function addReminder(event) {
  event.preventDefault();
  const text = sentence();
  const button = event.target.querySelector(".primary");
  if (!text || button.disabled) return;
  button.disabled = true;           // guard against a double tap
  const response = await send("/api/quick", "POST", { text });
  if (!response.ok) {
    button.disabled = false;
    return reportFailure(response, "Could not add that.");
  }
  const saved = await response.json();
  toast(`Added “${saved.title}” for ${formatAbsolute(saved.due_at)}.`, {
    actionLabel: "Undo",
    onAction: async () => {
      await send(`${API}/${saved.id}`, "DELETE");
      loadReminders();
    },
  });
  $("text").value = "";
  picked.when = picked.repeat = "";
  paintChips();
  clearTimeout(previewTimer);
  previewSeq++;
  $("preview").hidden = true;
  loadReminders();
}

// --- rendering -----------------------------------------------------------

function groupOf(reminder, now) {
  if (reminder.status === "expired") return "missed";
  if (reminder.status !== "pending") return "done";
  const due = new Date(reminder.due_at);
  if (due < now) return "due";
  return dayKey(due) === dayKey(now) ? "today" : "upcoming";
}

function render() {
  const now = new Date();
  const buckets = { due: [], today: [], upcoming: [], missed: [], done: [] };
  for (const reminder of reminders) {
    if (!pendingDeletes.has(reminder.id)) buckets[groupOf(reminder, now)].push(reminder);
  }
  for (const key of ["due", "today", "upcoming"]) {
    buckets[key].sort((a, b) => new Date(a.due_at) - new Date(b.due_at));
  }
  for (const key of ["missed", "done"]) {
    buckets[key].sort((a, b) => new Date(b.due_at) - new Date(a.due_at));
  }
  let total = 0;
  for (const section of document.querySelectorAll(".group")) {
    const bucket = buckets[section.dataset.group];
    section.querySelector(".cards").replaceChildren(...bucket.map((r) => buildCard(r, now)));
    section.hidden = bucket.length === 0;
    total += bucket.length;
  }
  $("empty").hidden = total > 0;
}

function span(text, className) {
  const element = document.createElement("span");
  element.textContent = text;
  if (className) element.className = className;
  return element;
}

function actionButton(label, className, handler) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = label;
  if (className) button.className = className;
  button.addEventListener("click", handler);
  return button;
}

function buildCard(reminder, now) {
  const group = groupOf(reminder, now);
  const card = document.createElement("div");
  card.className = `card ${group}`;
  card.append(span(reminder.title, "title"));
  if (reminder.note) card.append(span(reminder.note, "note"));

  const meta = document.createElement("div");
  meta.className = "meta";
  meta.append(span(formatAbsolute(reminder.due_at)));
  if (reminder.status === "pending") {
    meta.append(span(formatRelative(reminder.due_at, now), "relative"));
  }
  if (reminder.repeat_text) meta.append(span(`🔁 ${reminder.repeat_text}`));
  if (reminder.nag_text) meta.append(span(`🔔 ${reminder.nag_text}`));
  card.append(meta);

  const actions = document.createElement("div");
  actions.className = "actions";
  if (reminder.status === "pending") {
    actions.append(actionButton("✅ Done", null, () => completeReminder(reminder)));
    if (group === "due") {
      actions.append(
        actionButton("💤 1 hour", null, () => snoozeReminder(reminder, "1h")),
        actionButton("Tomorrow", null, () => snoozeReminder(reminder, "tomorrow")),
      );
    }
    actions.append(actionButton("Edit", "ghost", () => openEdit(reminder)));
  } else {
    actions.append(
      actionButton("Remind me again", null, () => remindAgain(reminder)),
      actionButton("Delete", "danger", () => deleteReminder(reminder)),
    );
  }
  card.append(actions);
  return card;
}

// --- actions -------------------------------------------------------------

async function completeReminder(reminder) {
  const response = await send(`${API}/${reminder.id}/complete`, "POST");
  if (!response.ok) return reportFailure(response, "Could not complete that reminder.");
  const updated = await response.json();
  toast(updated.status === "pending"
    ? `Done. Next one: ${formatAbsolute(updated.due_at)}.`
    : `Done: ${updated.title}`);
  loadReminders();
}

async function snoozeReminder(reminder, duration) {
  const response = await send(`${API}/${reminder.id}/snooze`, "POST", { duration });
  if (!response.ok) return reportFailure(response, "Could not snooze that reminder.");
  const updated = await response.json();
  toast(`I'll ask again ${formatAbsolute(updated.due_at)}.`);
  loadReminders();
}

/** A finished reminder can't be reopened, so make a fresh copy and drop the old one. */
async function remindAgain(reminder) {
  const response = await send(API, "POST", {
    title: reminder.title,
    note: reminder.note,
    due_at: "in 1 hour",
    retry_interval_min: reminder.retry_interval_min,
    max_retries: reminder.max_retries,
  });
  if (!response.ok) return reportFailure(response, "Could not do that.");
  await send(`${API}/${reminder.id}`, "DELETE");
  await loadReminders();
  const fresh = await response.json();
  toast(`I'll remind you ${formatAbsolute(fresh.due_at)}.`, {
    actionLabel: "Change", onAction: () => openEdit(fresh),
  });
}

/** Deferred delete: the card goes now, the request goes in UNDO_MS. */
function deleteReminder(reminder) {
  const handle = setTimeout(() => commitDelete(reminder.id), UNDO_MS);
  pendingDeletes.set(reminder.id, handle);
  render();

  toast(`Deleted “${reminder.title}”.`, {
    actionLabel: "Undo",
    onAction: () => {
      clearTimeout(pendingDeletes.get(reminder.id));
      pendingDeletes.delete(reminder.id);
      render();
    },
  });
}

async function commitDelete(id, keepalive = false) {
  pendingDeletes.delete(id);
  const response = await fetch(`${API}/${id}`, { method: "DELETE", keepalive });
  if (!response.ok && !keepalive) {
    toast("Delete failed.", { error: true });
  }
  if (!keepalive) loadReminders();
}

// Closing the tab must not silently cancel a delete the user already confirmed.
window.addEventListener("pagehide", () => {
  for (const [id, handle] of pendingDeletes) {
    clearTimeout(handle);
    commitDelete(id, true);
  }
});

// --- editing -------------------------------------------------------------

/** Select `value`, adding an option when it isn't one of the presets, so that
 *  editing never silently changes a rule made in chat or by Claude. */
function choose(select, value, label) {
  select.querySelector("option[data-extra]")?.remove();
  if (![...select.options].some((option) => option.value === value)) {
    const option = new Option(label, value);
    option.dataset.extra = "";
    select.add(option);
  }
  select.value = value;
}

function openEdit(reminder) {
  editing = reminder;
  $("e-title").value = reminder.title;
  $("e-when").value = toLocalInput(reminder.due_at);
  choose($("e-repeat"), reminder.recurrence || "", reminder.repeat_text);
  $("e-after").checked = reminder.recur_from === "completion";
  choose($("e-nudge"), `${reminder.retry_interval_min}x${reminder.max_retries}`,
    `Every ${reminder.retry_interval_min} min, ${reminder.max_retries} times`);
  $("e-note").value = reminder.note || "";
  syncAfter();
  $("edit-dialog").showModal();
}

/** "Count from when I finish" means nothing without a repeat, or with fixed weekdays. */
function syncAfter() {
  const rule = $("e-repeat").value;
  const possible = rule !== "" && !rule.includes("BYDAY");
  $("e-after-row").hidden = !possible;
  if (!possible) $("e-after").checked = false;
}

async function saveEdit(event) {
  event.preventDefault();
  const [interval, sends] = $("e-nudge").value.split("x").map(Number);
  const changes = {
    title: $("e-title").value.trim(),
    note: $("e-note").value.trim() || null,
    recurrence: $("e-repeat").value || null,
    recur_from: $("e-after").checked ? "completion" : "schedule",
    retry_interval_min: interval,
    max_retries: sends,
  };
  // Only when it moved: setting a time restarts the nudges.
  if ($("e-when").value !== toLocalInput(editing.due_at)) changes.due_at = $("e-when").value;
  const response = await send(`${API}/${editing.id}`, "PATCH", changes);
  if (!response.ok) return reportFailure(response, "Could not save that.");
  $("edit-dialog").close();
  toast("Saved.");
  loadReminders();
}

// --- theme ---------------------------------------------------------------

function applyTheme(theme) {
  if (theme) {
    document.documentElement.dataset.theme = theme;
  } else {
    delete document.documentElement.dataset.theme;
  }
}

function toggleTheme() {
  // Three states, cycled: OS preference -> light -> dark -> OS preference.
  const current = localStorage.getItem("theme");
  const next = current === null ? "light" : current === "light" ? "dark" : null;
  if (next === null) {
    localStorage.removeItem("theme");
  } else {
    localStorage.setItem("theme", next);
  }
  applyTheme(next);
}

// --- wiring --------------------------------------------------------------

async function start() {
  applyTheme(localStorage.getItem("theme"));
  $("theme-toggle").addEventListener("click", toggleTheme);
  $("add-form").addEventListener("submit", addReminder);
  $("text").addEventListener("input", schedulePreview);
  for (const group of document.querySelectorAll(".chips")) group.addEventListener("click", pickChip);
  $("edit-form").addEventListener("submit", saveEdit);
  $("e-repeat").addEventListener("change", syncAfter);
  $("edit-cancel").addEventListener("click", () => $("edit-dialog").close());
  $("edit-delete").addEventListener("click", () => {
    $("edit-dialog").close();
    deleteReminder(editing);
  });
  await loadConfig();
  await loadReminders();
  setInterval(loadReminders, POLL_MS);
}

start();
