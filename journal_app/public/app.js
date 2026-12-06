// Entries are queued on the phone first and then sent, so nothing is lost without signal or
// when the Access login has expired: the queue is retried every time the page opens.
//
// Everything is drawn with text nodes (`el` below, `textContent`): data never becomes HTML.

import { countText } from "./strength.js";
import { renderStrength, unloggedCardLine } from "./strength_tab.js";
import { addDays, localDate, todayModel } from "./today.js";

const QUEUE_KEY = "journal.queue.v1";
const SHOWN_ANYWAY_KEY = "today.shownAnyway"; // + the date; lasts for this browser session
// The last snapshot loaded, so the Strength tab runs without signal once the page is open (M15).
const SNAPSHOT_KEY = "snapshot.last.v1";
// The last list of recent entries this phone loaded: offline, today's check-in still sets the
// strength session's dose, and the Today tab still knows the check-in is in (S19).
const RECENT_KEY = "recent.last.v1";
const MAX_BACKDATE_DAYS = 60; // matches the Worker's validation

let questions = null;
let kind = "morning";
let recentEntries = [];
let memoryQueue = []; // fallback when localStorage is unavailable
let snapshot = null; // the PC's latest, once the Today tab has loaded it
const memoryShownAnyway = new Set();

const $ = (selector) => document.querySelector(selector);

function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.className = value;
    else node.setAttribute(key, value);
  }
  for (const child of children) node.append(child);
  return node;
}

function readQueue() {
  try {
    return JSON.parse(localStorage.getItem(QUEUE_KEY) ?? "[]");
  } catch {
    return memoryQueue;
  }
}

function writeQueue(queue) {
  memoryQueue = queue;
  try {
    localStorage.setItem(QUEUE_KEY, JSON.stringify(queue));
  } catch {
    // keep the in-memory copy
  }
}

function showStatus(message, ok = false) {
  const status = $("#status");
  status.textContent = message;
  status.className = ok ? "ok" : "";
  status.hidden = !message;
}

async function api(path, options = {}) {
  // redirect: "manual" turns Access's redirect to its login page into a recognisable response.
  const response = await fetch(path, { credentials: "same-origin", redirect: "manual", ...options });
  if (response.type === "opaqueredirect" || response.status === 401 || response.status === 403) {
    const err = new Error("login required");
    err.loginRequired = true;
    throw err;
  }
  return response;
}

function form() {
  return questions.forms[kind];
}

// --- form ------------------------------------------------------------------------------

function scaleField(field) {
  const buttons = el("div", { class: "scale" });
  for (let value = field.min; value <= field.max; value++) {
    buttons.append(
      el(
        "label",
        {},
        el("input", { type: "radio", name: field.id, value: String(value) }),
        el("span", {}, String(value)),
      ),
    );
  }
  const anchors = Object.entries(field.anchors)
    .map(([value, text]) => `${value} = ${text}`)
    .join(" · ");
  return el(
    "fieldset",
    { "data-field": field.id },
    el("legend", {}, field.label),
    el("p", { class: "hint" }, anchors),
    buttons,
  );
}

function choiceField(field) {
  const choices = el("div", { class: "choices" });
  for (const option of field.options) {
    choices.append(
      el(
        "label",
        {},
        el("input", { type: "radio", name: field.id, value: option.code }),
        el("span", {}, option.text),
      ),
    );
  }
  return el("fieldset", { "data-field": field.id }, el("legend", {}, field.label), choices);
}

function textField(field) {
  return el(
    "label",
    { class: "field", "data-field": field.id },
    el("span", { class: "label" }, `${field.label} (optional)`),
    el("p", { class: "hint" }, field.spec),
    el("textarea", { name: field.id, maxlength: String(field.max_length) }),
  );
}

const RENDERERS = { scale: scaleField, choice: choiceField, text: textField };

function renderForm() {
  $("#instructions").textContent = form().instructions;
  const container = $("#fields");
  container.replaceChildren(...form().fields.map((field) => RENDERERS[field.type](field)));
  const today = localDate();
  const dateInput = $("#entry-date");
  dateInput.max = today;
  dateInput.min = addDays(today, -MAX_BACKDATE_DAYS);
  dateInput.value = today;
  updateDateNote();
}

function updateDateNote() {
  const date = $("#entry-date").value;
  const exists =
    kind === "morning" && recentEntries.some((e) => e.kind === "morning" && e.entry_date === date);
  $("#date-note").textContent = exists
    ? "A morning entry for this date exists; saving replaces it."
    : "";
}

function collectAnswers() {
  const formEl = $("#entry");
  const answers = {};
  const missing = [];
  for (const field of form().fields) {
    let value = null;
    if (field.type === "text") {
      value = formEl.elements[field.id].value.trim() || null;
    } else {
      const checked = formEl.querySelector(`input[name="${field.id}"]:checked`);
      if (checked) value = field.type === "scale" ? Number(checked.value) : checked.value;
    }
    if (value !== null) answers[field.id] = value;
    else if (field.required) missing.push(field.id);
  }
  return { answers, missing };
}

function markMissing(missing) {
  for (const node of document.querySelectorAll("[data-field]")) {
    node.classList.remove("invalid");
    node.querySelector(".error")?.remove();
  }
  for (const id of missing) {
    const node = document.querySelector(`[data-field="${id}"]`);
    node.classList.add("invalid");
    node.append(el("p", { class: "error" }, "Required"));
  }
  if (missing.length) document.querySelector(`[data-field="${missing[0]}"]`).scrollIntoView();
}

async function onSubmit(event) {
  event.preventDefault();
  const { answers, missing } = collectAnswers();
  markMissing(missing);
  const entryDate = $("#entry-date").value;
  if (missing.length || !entryDate) return;
  const now = new Date();
  const entry = {
    id: crypto.randomUUID(),
    kind,
    entry_date: entryDate,
    submitted_at_utc: now.toISOString(),
    utc_offset_min: -now.getTimezoneOffset(),
    questions_version: questions.version,
    answers,
  };
  writeQueue([...readQueue(), entry]);
  renderForm();
  window.scrollTo(0, 0);
  await flushQueue();
  await loadRecent();
  if (entry.kind === "morning") await selectTab("today"); // the check-in is in: show the day
}

// --- sending and recent entries -----------------------------------------------------------

async function flushQueue() {
  const queue = readQueue();
  if (!queue.length) return;
  const remaining = [];
  const rejected = [];
  let problem = null;
  for (const entry of queue) {
    if (problem) {
      remaining.push(entry);
      continue;
    }
    try {
      const response = await api("/api/entries", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(entry),
      });
      if (response.ok) continue;
      if (response.status >= 500) {
        problem = "server";
        remaining.push(entry);
      } else {
        const body = await response.json().catch(() => ({}));
        rejected.push(`${entry.entry_date} ${entry.kind}: ${(body.details ?? [body.error]).join("; ")}`);
      }
    } catch (err) {
      problem = err.loginRequired ? "login" : "offline";
      remaining.push(entry);
    }
  }
  writeQueue(remaining);
  if (rejected.length) showStatus(`Not saved (rejected by the server): ${rejected.join(" | ")}`);
  else if (problem === "login") {
    showStatus("Login expired. Your entry is kept on this phone: reload the page to log in.");
  } else if (problem) {
    showStatus("No connection. Your entry is kept on this phone and sent when the page reopens.");
  } else showStatus("Saved.", true);
}

function summary(entry) {
  if (entry.kind === "morning") return `Morning · recovery ${entry.answers.recovery}`;
  if (entry.kind === "strength" && entry.answers.type === "micro") {
    const items = entry.answers.items ?? [];
    const sets = items.reduce((n, item) => n + (item.sets ?? []).length, 0);
    return `Micro-session · ${countText(items.length, "item", "items")} · ${countText(sets, "set", "sets")}`;
  }
  if (entry.kind === "strength") {
    const sets = (entry.answers.lifts ?? []).reduce((n, lift) => n + lift.sets.length, 0);
    return `Strength · session ${entry.answers.session} · ${countText(sets, "set", "sets")} (${entry.answers.mode})`;
  }
  const sport = questions.forms.session.fields
    .find((f) => f.id === "sport")
    .options.find((o) => o.code === entry.answers.sport);
  return `${sport ? sport.text : entry.answers.sport} · RPE ${entry.answers.session_rpe}`;
}

async function deleteEntry(entry) {
  if (!confirm(`Delete ${entry.entry_date}: ${summary(entry)}?`)) return;
  try {
    const response = await api(`/api/entries/${entry.id}/delete`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}",
    });
    showStatus(response.ok ? "Deleted." : "Could not delete.", response.ok);
  } catch (err) {
    showStatus(err.loginRequired ? "Login expired: reload the page." : "No connection.");
  }
  await loadRecent();
}

function renderRecent() {
  const pending = readQueue().map((entry) =>
    el(
      "li",
      {},
      el(
        "div",
        {},
        el("div", { class: "summary" }, summary(entry)),
        el("div", { class: "meta" }, `${entry.entry_date} · waiting to be sent`),
      ),
    ),
  );
  const saved = recentEntries.map((entry) => {
    const button = el("button", { type: "button" }, "Delete");
    button.addEventListener("click", () => deleteEntry(entry));
    return el(
      "li",
      {},
      el(
        "div",
        {},
        el("div", { class: "summary" }, summary(entry)),
        el("div", { class: "meta" }, entry.entry_date),
      ),
      button,
    );
  });
  const items = [...pending, ...saved];
  $("#recent").replaceChildren(...(items.length ? items : [el("li", {}, "None yet.")]));
}

async function loadRecent() {
  let loaded = false;
  try {
    const response = await api("/api/recent");
    if (response.ok) {
      recentEntries = (await response.json()).entries;
      loaded = true;
      try {
        localStorage.setItem(RECENT_KEY, JSON.stringify(recentEntries));
      } catch {
        // the in-memory list is enough for this visit
      }
    }
  } catch {
    // no signal, or the login expired: flushQueue already reported the problem
  }
  // Not loaded: keep the last list; without one (a reload with no signal), the one this phone kept.
  if (!loaded && !recentEntries.length) {
    try {
      recentEntries = JSON.parse(localStorage.getItem(RECENT_KEY) ?? "[]");
    } catch {
      recentEntries = [];
    }
  }
  renderRecent();
  updateDateNote();
}

// --- Today ---------------------------------------------------------------------------------

function shownAnyway(day) {
  try {
    return sessionStorage.getItem(`${SHOWN_ANYWAY_KEY}.${day}`) === "1";
  } catch {
    return memoryShownAnyway.has(day);
  }
}

function setShownAnyway(day) {
  memoryShownAnyway.add(day);
  try {
    sessionStorage.setItem(`${SHOWN_ANYWAY_KEY}.${day}`, "1");
  } catch {
    // keep the in-memory copy
  }
}

// This phone's morning entry for the day, sent or still queued: the check-in exists.
function checkInFor(day) {
  const mornings = [...readQueue(), ...recentEntries].filter(
    (entry) => entry.kind === "morning" && entry.entry_date === day,
  );
  mornings.sort((a, b) => b.submitted_at_utc.localeCompare(a.submitted_at_utc));
  return mornings[0] ?? null;
}

function rowNode(row) {
  const node = el(
    "div",
    { class: row.header ? "row header" : "row" },
    el("span", { class: "label" }, row.label),
    el("span", { class: "value" }, row.value ?? "-"),
  );
  if (row.aside) node.append(el("span", { class: "aside" }, row.aside));
  if (row.sub) node.append(el("span", { class: "sub" }, row.sub));
  return node;
}

function cardNode(card) {
  const node = el("section", { class: "card" }, el("h2", {}, card.title));
  for (const row of card.rows) node.append(rowNode(row));
  for (const line of card.lines) node.append(el("p", { class: "hint" }, line));
  return node;
}

function gateNode(gate, day) {
  const actions = gate.actions.map((action) => {
    const button = el("button", { type: "button", class: action.primary ? "primary" : "plain" }, action.label);
    button.addEventListener("click", () => {
      if (action.action === "check-in") selectTab("morning");
      else {
        setShownAnyway(day);
        renderToday();
      }
    });
    return button;
  });
  return el(
    "section",
    { class: "card" },
    el("h2", {}, gate.title),
    el("p", {}, gate.text),
    ...actions,
    el("p", { class: "hint" }, gate.note),
    el("p", { class: "hint" }, gate.totals),
  );
}

// The referee's card (M9): a block per line (Running, Climbing, Strength), then what the PC could
// not see and the footer. Text only, like every other card.
function refereeNode(referee) {
  const node = el("section", { class: "card referee" }, el("h2", {}, referee.title));
  for (const section of referee.sections) {
    const block = el(
      "div",
      { class: "referee-line" },
      el("span", { class: "label" }, section.label),
      el("p", {}, section.text),
    );
    for (const line of section.lines) block.append(el("p", { class: "hint" }, line));
    node.append(block);
  }
  if (referee.checkInButton) {
    const button = el("button", { type: "button", class: "primary" }, "Go to check-in");
    button.addEventListener("click", () => selectTab("morning"));
    node.append(button);
  }
  for (const line of [...referee.lines, ...referee.footer]) node.append(el("p", { class: "hint" }, line));
  return node;
}

function daysNode(days) {
  const list = el("ul", { class: "days" });
  for (const item of days.items) {
    const entry = el("li", {}, el("div", { class: "summary" }, item.title));
    for (const line of item.lines) entry.append(el("div", { class: "meta" }, line));
    list.append(entry);
  }
  return el("details", { class: "card" }, el("summary", {}, days.title), list);
}

function renderToday() {
  const day = localDate();
  const model = todayModel({
    snapshot,
    phoneToday: day,
    now: new Date(),
    checkIn: checkInFor(day),
    shownAnyway: shownAnyway(day),
    questions,
  });
  const nodes = [el("p", { class: "meta" }, model.header)];
  if (model.banner) nodes.push(el("p", { class: "banner" }, model.banner));
  const unlogged = unloggedCardLine();
  if (unlogged) nodes.push(el("p", { class: "banner" }, unlogged));
  for (const notice of model.notices) nodes.push(el("p", { class: "banner" }, notice));
  if (model.empty) nodes.push(el("p", {}, model.empty));
  if (model.dataLine) nodes.push(el("p", { class: "hint" }, model.dataLine));
  if (model.gate) nodes.push(gateNode(model.gate, day));
  if (model.referee) nodes.push(refereeNode(model.referee));
  for (const card of model.cards) nodes.push(cardNode(card));
  if (model.days) nodes.push(daysNode(model.days));
  if (model.footer) nodes.push(el("p", { class: "hint" }, model.footer));
  $("#today").replaceChildren(...nodes);
}

async function loadSnapshot() {
  try {
    const response = await api("/api/snapshot");
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    snapshot = (await response.json()).snapshot;
    try {
      localStorage.setItem(SNAPSHOT_KEY, JSON.stringify(snapshot));
    } catch {
      // the in-memory copy is enough for this visit
    }
  } catch (err) {
    if (!snapshot) {
      try {
        snapshot = JSON.parse(localStorage.getItem(SNAPSHOT_KEY) ?? "null");
      } catch {
        snapshot = null;
      }
    }
    showStatus(
      err.loginRequired
        ? "Login expired: reload the page. The last numbers this phone loaded are shown."
        : "No connection: the last numbers this phone loaded are shown.",
    );
  }
}

// --- Strength (M15) --------------------------------------------------------------------------

// A finished strength session joins the journal's queue like every entry.
async function queueEntry(entryKind, entryDate, answers) {
  const now = new Date();
  const entry = {
    id: crypto.randomUUID(),
    kind: entryKind,
    entry_date: entryDate,
    submitted_at_utc: now.toISOString(),
    utc_offset_min: -now.getTimezoneOffset(),
    questions_version: questions.version,
    answers,
  };
  writeQueue([...readQueue(), entry]);
  await flushQueue();
  await loadRecent();
}

function renderStrengthTab() {
  renderStrength($("#strength"), {
    el,
    snapshot,
    localDate,
    checkInFor,
    entries: () => [...readQueue(), ...recentEntries],
    selectTab,
    queueEntry,
    rerender: renderStrengthTab,
  });
}

// --- tabs and start ------------------------------------------------------------------------

async function selectTab(name) {
  for (const tab of document.querySelectorAll("nav button")) {
    tab.setAttribute("aria-selected", String(tab.dataset.tab === name));
  }
  const today = name === "today";
  const strength = name === "strength";
  $("#journal").hidden = today || strength;
  $("#today").hidden = !today;
  $("#strength").hidden = !strength;
  history.replaceState(null, "", today || strength ? `#${name}` : location.pathname);
  if (!today && !strength) {
    kind = name;
    renderForm();
    return;
  }
  const target = today ? $("#today") : $("#strength");
  target.replaceChildren(el("p", { class: "hint" }, "Loading…"));
  await Promise.all([loadSnapshot(), loadRecent()]);
  if (today) renderToday();
  else renderStrengthTab();
}

async function start() {
  // An offline copy of the page (sw.js), so it can open without signal too (M15).
  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
  try {
    const response = await api("/questions.json");
    questions = await response.json();
  } catch (err) {
    showStatus(err.loginRequired ? "Login expired: reload the page." : "No connection.");
    return;
  }
  for (const tab of document.querySelectorAll("nav button")) {
    tab.addEventListener("click", () => selectTab(tab.dataset.tab));
  }
  $("#entry").addEventListener("submit", onSubmit);
  $("#entry-date").addEventListener("change", updateDateNote);
  renderForm();
  await flushQueue();
  await loadRecent();
  if (location.hash === "#today") await selectTab("today");
  if (location.hash === "#strength") await selectTab("strength");
}

start();
