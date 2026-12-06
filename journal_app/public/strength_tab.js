// The Strength tab (M15 scope 6 and 7): the next session, live set by set or from the card. Every
// number comes from the PC's snapshot; strength.js picks among them by what you enter. The session
// in progress is kept on this phone (localStorage), so a reload or a lost signal loses nothing:
// the state is the engine run over the entries made so far. Text only, through `el`.

import {
  TEXT,
  cardDefaults,
  cardEntryAnswers,
  countText,
  entryAnswers,
  labelOf,
  microDay,
  microEntryAnswers,
  microPlan,
  nextSession,
  runSession,
} from "./strength.js";

const SESSION_KEY = "strength.session.v1";
const MICRO_KEY = "strength.micro.v1";
let memorySession = null;
let memoryMicro = null;
let timer = null;
let microTimer = null;

function readSession() {
  try {
    return JSON.parse(localStorage.getItem(SESSION_KEY) ?? "null");
  } catch {
    return memorySession;
  }
}

function writeSession(value) {
  memorySession = value;
  try {
    if (value === null) localStorage.removeItem(SESSION_KEY);
    else localStorage.setItem(SESSION_KEY, JSON.stringify(value));
  } catch {
    // keep the in-memory copy
  }
}

// The Today tab's line while a session run from the card is not logged yet (M15 scope 7).
export function unloggedCardLine() {
  const stored = readSession();
  if (!stored || stored.mode !== "card" || !stored.started) return null;
  return `Strength session ${stored.session} on the card is not logged yet: log it on the Strength tab before its lifts come round again.`;
}

const minutes = (seconds) => `${Math.floor(seconds / 60)}:${String(Math.floor(seconds % 60)).padStart(2, "0")}`;
const restText = ([low, high]) => {
  if (high < 120) return low === high ? `${low} s` : `${low}–${high} s`;
  return low === high ? `${minutes(low)} min` : `${minutes(low)}–${minutes(high)} min`;
};
const kgText = (kg, bodyweight) => (kg === null || kg === undefined ? "your choice" : `${bodyweight ? "+" : ""}${kg} kg`);
const repsText = (reps) => `${reps} rep${reps === 1 ? "" : "s"}`;

// Plain names for the dose's rungs and the lifts' tiers (the PC's texts explain the rungs).
const RUNG_NAMES = ["as planned", "a little lighter", "lighter", "much lighter", "the lightest version (the floor)"];
const TIER_NAMES = { 1: "main lift", 2: "second lift", 3: "accessory" };
const SET_NAMES = { rm: "Top set", follow: "Follow-up", range: "Set", extra: "Extra" };

// "E (2 or more reps in reserve)": the rules file's label and its meaning.
function letterFull(block, code) {
  const found = block.letters.find((l) => l.letter === code);
  return found && found.text ? `${found.label} (${found.text})` : labelOf(block, code);
}

const letterLegend = (block) => block.letters.map((l) => `${l.label}: ${l.text}`).join(" · ");

// The session in progress, or a new one. A started session keeps the plan it began with (its own
// copy, `next`), so a newer plan published by the PC mid-session changes nothing in it.
function current(block, next, day) {
  const stored = readSession();
  if (stored && stored.started && stored.next) return stored;
  if (stored && stored.plan === block.plan && stored.session === next.key && stored.day === day) return stored;
  return {
    plan: block.plan,
    session: next.key,
    day,
    mode: block.session_mode === "card" ? "card" : "live",
    started: false,
    anyway: false,
    events: [],
    started_at: null,
    last_at: null,
    leg: null,
  };
}

export function renderStrength(container, app) {
  if (timer) clearInterval(timer);
  if (microTimer) clearInterval(microTimer);
  timer = null;
  microTimer = null;
  const { el } = app;
  const block = app.snapshot?.strength;
  const nodes = [];
  if (!block) {
    container.replaceChildren(el("p", {}, TEXT.off));
    return;
  }
  if (block.schema !== 1) {
    container.replaceChildren(el("p", {}, TEXT.otherSchema));
    return;
  }
  const day = app.localDate();
  const checkIn = app.checkInFor(day);
  const entries = app.entries();
  // The office micro-session's card comes first on its days (D109); the main session follows.
  const show = (nodes) => container.replaceChildren(...microNodes(block, day, checkIn, entries, app, container), ...nodes);
  const fresh = nextSession(block, day, checkIn ? checkIn.answers : null, entries);
  if (!fresh) {
    show([el("p", {}, TEXT.off)]);
    return;
  }
  const state = current(block, fresh, day);
  const next = state.started && state.next ? state.next : fresh;
  const save = (changes) => {
    writeSession({ ...state, ...changes });
    renderStrength(container, app);
  };
  for (const problem of block.problems || []) nodes.push(el("p", { class: "banner" }, problem));
  if (block.mode === "practice") nodes.push(el("p", { class: "banner" }, TEXT.practice));

  const head = el("section", { class: "card" }, el("h2", {}, `Session ${next.key}`));
  if (next.dose.none) head.append(el("p", {}, next.dose.text));
  else {
    const rung = next.dose.rung;
    head.append(el("p", { class: "big" }, `Today: ${RUNG_NAMES[rung]}`));
    if (rung > 0) head.append(el("p", {}, `Rung ${rung} of 4: ${block.texts.rungs[rung]}.`));
    if (rung > 0 && next.dose.parts.length) head.append(el("p", { class: "hint" }, "Why: each cause, with the steps it adds."));
    for (const part of next.dose.parts) head.append(el("p", { class: "hint" }, part));
  }
  for (const note of next.notes) head.append(el("p", { class: "hint" }, note));
  head.append(el("p", { class: "hint" }, block.texts.judgement));
  nodes.push(head);

  if (next.dose.none) {
    nodes.push(el("p", { class: "hint" }, block.texts.footer));
    show(nodes);
    return;
  }
  if (!checkIn && !state.started && !state.anyway) {
    const go = el("button", { type: "button", class: "primary" }, "Go to check-in");
    go.addEventListener("click", () => app.selectTab("morning"));
    const anyway = el("button", { type: "button", class: "plain" }, "Start anyway");
    anyway.addEventListener("click", () => save({ anyway: true }));
    nodes.push(el("section", { class: "card" }, el("p", {}, TEXT.checkInFirst), go, anyway));
    nodes.push(el("p", { class: "hint" }, block.texts.footer));
    show(nodes);
    return;
  }

  const toggle = el("div", { class: "choices toggle" });
  for (const [mode, label] of [["live", "Run it live"], ["card", "Use the card"]]) {
    const button = el("button", { type: "button", class: state.mode === mode ? "primary" : "plain" }, label);
    button.disabled = state.started && state.mode !== mode && state.events.length > 0;
    button.addEventListener("click", () => save({ mode }));
    toggle.append(button);
  }
  nodes.push(toggle);
  if (state.mode === "card") nodes.push(...cardNodes(block, next, state, app, save));
  else nodes.push(...liveNodes(block, next, state, app, save, container));
  nodes.push(el("p", { class: "hint" }, block.texts.footer));
  show(nodes);
}

// --- live -------------------------------------------------------------------------------------

function liveNodes(block, next, stored, app, save, container) {
  const { el } = app;
  const result = runSession(next.engine, block.context, stored.events);
  const step = result.next;
  const nodes = [];
  const add = (event) => {
    const now = new Date();
    const restS = stored.last_at ? Math.max(0, Math.round((now - Date.parse(stored.last_at)) / 1000)) : null;
    const full = { ...event, at: now.toISOString().replace(/\.\d{3}Z$/, "Z") };
    if (restS !== null && ["rm", "set", "extra"].includes(event.type)) full.rest_s = Math.min(restS, 3 * 3600);
    save({
      started: true,
      next: stored.next ?? next,
      started_at: stored.started_at ?? full.at,
      last_at: now.toISOString(),
      events: [...stored.events, full],
    });
  };
  const letter = (code) => labelOf(block, code);
  const lifts = next.lifts;

  const done = el("section", { class: "card" }, el("h2", {}, "So far"));
  for (const lift of result.lifts) {
    if (!lift.sets.length && !["pain", "skipped"].includes(lift.status)) continue;
    const sets = lift.sets.map(
      (s) => `${s.kind === "extra" ? "extra: " : ""}${repsText(s.reps)}${s.kg !== null ? ` at ${s.kg} kg` : ""}, ${letter(s.letter)}`,
    );
    done.append(el("p", {}, `${lift.lift}: ${sets.join(" · ") || "-"}`));
    if (lift.stop_text) done.append(el("p", { class: "hint" }, lift.stop_text));
    if (["done", "session_end"].includes(lift.status) && lift.sets.length) done.append(extraForm(app, block, lift, add));
  }

  const card = el("section", { class: "card" });
  // The lift before this one has just ended: say so, and where to log a set beyond the plan.
  const here = Number.isInteger(step.lift) ? result.lifts[step.lift] : null;
  if (!here || !here.sets.length) {
    const ended = result.lifts
      .filter((l) => (here ? l.index < here.index : true) && ["done", "session_end"].includes(l.status) && l.sets.length)
      .at(-1);
    if (ended) {
      const counted = ended.sets.filter((x) => x.kind !== "extra").length;
      card.append(
        el("p", { class: "banner" }, `${ended.lift} is done for today: ${countText(counted, "set", "sets")}. Did more? Log it under "So far" below.`),
      );
    }
  }
  if (step.type === "leg") {
    card.append(el("h2", {}, block.texts.leg_question));
    card.append(el("p", { class: "hint" }, "Yes: today's leg lifts drop to their lightest form."));
    for (const [answer, label] of [["no", "No"], ["yes", "Yes"]]) {
      const button = el("button", { type: "button", class: answer === "no" ? "primary" : "plain" }, label);
      button.addEventListener("click", () => add({ type: "leg", answer }));
      card.append(button);
    }
  } else if (step.type === "warm_up") {
    const plan = lifts[step.lift];
    card.append(el("h2", {}, `${plan.lift} (${TIER_NAMES[plan.tier]}): warm-up`));
    card.append(el("p", { class: "big" }, step.sets.map(([kg, reps]) => `${kg} kg × ${reps}`).join(" · ")));
    card.append(el("p", { class: "hint" }, block.texts.warm_up_question));
    for (const [feel, label] of [["usual", "As usual"], ["heavy", "Heavy"]]) {
      const button = el("button", { type: "button", class: feel === "usual" ? "primary" : "plain" }, label);
      button.addEventListener("click", () => add({ type: "warm_up", feel }));
      card.append(button);
    }
  } else if (["rm", "follow", "range"].includes(step.type)) {
    const plan = lifts[step.lift];
    const reps = el("input", { type: "number", inputmode: "numeric", min: "0", max: "100" });
    const weight = el("input", { type: "number", inputmode: "decimal", min: "0", step: "0.5" });
    const taps = [];
    const weightText = kgText(step.kg, plan.added_load);
    if (step.type === "rm") {
      card.append(el("h2", {}, `${plan.lift} (${TIER_NAMES[plan.tier]}): top set`));
      card.append(el("p", { class: "big" }, `${repsText(step.reps)} at ${weightText}`));
      card.append(el("p", {}, `Aim to finish with ${letterFull(block, step.letter)}. How it felt decides the follow-up sets.`));
      reps.value = String(step.reps);
      taps.push(["form", "Form broke (counts as the hard letter)"], ["left4", "4 or more left (with the easy letter only)"], ["draining", "Draining"]);
    } else if (step.type === "follow") {
      const only = step.goal === 1 && step.cap === 1;
      const past = step.number > step.goal;
      const upTo = step.cap > step.goal ? ` (up to ${step.cap})` : "";
      const title = only
        ? "today's one set"
        : past
          ? `follow-up ${step.number}, beyond the aim of ${step.goal}${upTo}`
          : `follow-up ${step.number} of ${step.goal}${upTo}`;
      card.append(el("h2", {}, `${plan.lift} (${TIER_NAMES[plan.tier]}): ${title}`));
      card.append(el("p", { class: "big" }, `${repsText(step.reps)} at ${weightText}`));
      const what = [];
      if (step.rung >= 3) what.push("No top set today.");
      if (only) what.push(`Just this one set (${step.label}), then the next lift.`);
      else {
        what.push(
          past
            ? `Aim of ${step.goal} reached (${step.label}).`
            : `Sets of ${repsText(step.reps)} at this weight (${step.label}): aim for ${step.goal}.`,
        );
        if (step.cap > step.goal) what.push(`While they stay easier than ${letter(step.stop)}, you may go on to ${step.cap}.`);
        what.push(`Stop when a set feels ${letterFull(block, step.stop)} or harder.`);
      }
      card.append(el("p", {}, what.join(" ")));
      reps.value = String(step.reps);
      taps.push(["slipping", "Technique slipping"], ["too_hard", "Too hard"]);
    } else {
      card.append(el("h2", {}, `${plan.lift} (${TIER_NAMES[plan.tier]}): set ${step.number} of ${step.sets}`));
      card.append(el("p", { class: "big" }, `${step.range[0]}–${step.range[1]} reps at ${weightText}`));
      card.append(
        el(
          "p",
          {},
          `Aim for ${letterFull(block, step.letter)}. Under ${step.range[0]} reps, the next set gets lighter; over ${step.range[1]}, heavier.`,
        ),
      );
      reps.value = String(step.range[1]);
    }
    const rest = el("p", { class: "hint" }, `Rest before it: ${restText(step.rest)}`);
    const clock = el("span", {}, "");
    rest.append(" · ", clock);
    card.append(rest);
    if (stored.last_at) {
      const tick = () => {
        clock.textContent = `${minutes((Date.now() - Date.parse(stored.last_at)) / 1000)} since the last entry`;
      };
      tick();
      timer = setInterval(() => (container.isConnected ? tick() : clearInterval(timer)), 1000);
    }
    if (step.kg !== null && step.kg !== undefined) weight.value = String(step.kg);
    const weightLabel = plan.added_load ? "Added weight used (kg)" : "Weight used (kg)";
    const fields = el("div", { class: "pair" });
    fields.append(el("label", { class: "field" }, el("span", { class: "label" }, "Reps done"), reps));
    fields.append(el("label", { class: "field" }, el("span", { class: "label" }, weightLabel), weight));
    card.append(fields);
    if (step.kg !== null && step.kg !== undefined) {
      card.append(el("p", { class: "hint" }, "Used another weight? Change it before you rate the set; the next sets continue from it."));
    }
    const flags = {};
    for (const [key, label] of taps) {
      const box = el("input", { type: "checkbox" });
      box.addEventListener("change", () => (flags[key] = box.checked));
      card.append(el("label", { class: "tap" }, box, el("span", {}, label)));
    }
    card.append(el("p", { class: "label" }, "How did it feel? Tap to log the set."));
    card.append(el("p", { class: "hint" }, letterLegend(block)));
    const letters = el("div", { class: "choices letters" });
    for (const code of ["easy", "middle", "hard"]) {
      const button = el("button", { type: "button", class: "primary" }, letter(code));
      button.addEventListener("click", () => {
        const event = { type: step.type === "rm" ? "rm" : "set", reps: Number(reps.value), letter: code };
        if (weight.value !== "" && Number(weight.value) >= 0) event.kg = Number(weight.value);
        for (const [key] of taps) if (flags[key]) event[key] = true;
        if (Number.isInteger(event.reps)) add(event);
      });
      letters.append(button);
    }
    card.append(letters);
    const pain = el("button", { type: "button", class: "plain" }, "Pain: end this lift");
    pain.addEventListener("click", () => add({ type: "pain" }));
    card.append(pain);
  } else {
    card.append(el("h2", {}, "Session done"));
  }
  if (step.type !== "done") {
    if (step.type !== "leg") {
      const skip = el("button", { type: "button", class: "plain" }, here && here.sets.length ? "Done with this lift" : "Skip this lift");
      skip.addEventListener("click", () => add({ type: "skip" }));
      card.append(skip);
    }
    const end = el("button", { type: "button", class: "plain" }, "End the session here");
    end.addEventListener("click", () => add({ type: "end" }));
    card.append(end);
  } else {
    const keep = el("button", { type: "button", class: "primary" }, block.mode === "practice" ? "Finish the practice (nothing is sent)" : "Save the session");
    keep.addEventListener("click", async () => {
      if (block.mode !== "practice") {
        const answers = entryAnswers(block, next, result, "live", stored.started_at);
        await app.queueEntry("strength", stored.day, answers);
      }
      writeSession(null);
      renderStrength(container, app);
    });
    card.append(keep);
  }
  return done.childElementCount > 1 ? [card, done] : [card];
}

// A set beyond the plan, for a lift that has ended: kept in the log, never counted (S18).
function extraForm(app, block, lift, add) {
  const { el } = app;
  const last = lift.sets.at(-1);
  const box = el("details", { class: "extra" }, el("summary", {}, `Did another set of ${lift.lift}? Log it`));
  box.append(el("p", { class: "hint" }, "It is kept in the log, but it does not change the plan."));
  const reps = el("input", { type: "number", inputmode: "numeric", min: "0", max: "100", value: String(last?.reps ?? 1) });
  const weight = el("input", { type: "number", inputmode: "decimal", min: "0", step: "0.5", value: last?.kg ?? "" });
  box.append(el("label", { class: "field" }, el("span", { class: "label" }, "Reps done"), reps));
  box.append(el("label", { class: "field" }, el("span", { class: "label" }, "Weight (kg)"), weight));
  box.append(el("p", { class: "hint" }, `How did it feel? ${letterLegend(block)}`));
  const letters = el("div", { class: "choices letters" });
  for (const code of ["easy", "middle", "hard"]) {
    const button = el("button", { type: "button", class: "primary" }, labelOf(block, code));
    button.addEventListener("click", () => {
      const event = { type: "extra", lift: lift.index, reps: Number(reps.value), letter: code };
      if (weight.value !== "") event.kg = Number(weight.value);
      if (Number.isInteger(event.reps)) add(event);
    });
    letters.append(button);
  }
  box.append(letters);
  return box;
}

// --- the card ---------------------------------------------------------------------------------

function cardNodes(block, next, stored, app, save) {
  const { el } = app;
  const letter = (code) => labelOf(block, code);
  const nodes = [];
  const plan = el("section", { class: "card" }, el("h2", {}, block.texts.card_title));
  for (const lift of next.lifts) {
    plan.append(el("p", { class: "summary" }, `${lift.lift} (${TIER_NAMES[lift.tier]}): ${kgText(lift.kg, lift.added_load)}`));
    if (lift.warmup.length) plan.append(el("p", { class: "hint" }, `Warm-up: ${lift.warmup.map(([kg, reps]) => `${kg}×${reps}`).join(", ")}`));
    if (lift.tier === 3) {
      plan.append(
        el(
          "p",
          { class: "hint" },
          `${countText(lift.sets, "set", "sets")} of ${lift.range[0]}–${lift.range[1]} reps, aim for ${letterFull(block, lift.letter)}; rest ${restText(lift.rest)}`,
        ),
      );
    } else {
      plan.append(
        el("p", { class: "hint" }, `Top set: ${repsText(lift.reps)}, aim for ${letterFull(block, lift.letter)}; rest ${restText(lift.rm_rest)}`),
      );
      const kinds = Object.fromEntries(block.context.kinds.map((k) => [k.kind, k.label]));
      for (const b of lift.branches) {
        const sets = `${countText(b.goal, "set", "sets")} of ${repsText(b.reps)}${b.cap > b.goal ? ` (up to ${b.cap})` : ""}`;
        plan.append(el("p", { class: "hint" }, `If the top set felt ${letter(b.letter)}: ${sets} at the same weight (${kinds[b.kind]})`));
      }
    }
    for (const reason of lift.reasons || []) plan.append(el("p", { class: "hint" }, `(${reason})`));
  }
  for (const rule of block.texts.card_rules) plan.append(el("p", { class: "hint" }, `– ${rule}`));
  nodes.push(plan);

  const log = el("section", { class: "card" }, el("h2", {}, "Log the session"));
  const leg = el("select", {}, el("option", { value: "no" }, "No"), el("option", { value: "yes" }, "Yes"));
  leg.value = stored.leg ?? "no";
  leg.addEventListener("change", () => save({ leg: leg.value, form: null, started: true, next: stored.next ?? next }));
  log.append(el("label", { class: "field" }, el("span", { class: "label" }, block.texts.leg_question), leg));
  const form = stored.form ?? cardDefaults(block, next, leg.value);
  form.forEach((item, li) => {
    log.append(el("p", { class: "summary" }, `${item.plan.lift} (today: ${RUNG_NAMES[item.rung]})`));
    item.sets.forEach((set, si) => {
      const reps = el("input", { type: "number", inputmode: "numeric", min: "0", max: "100", value: String(set.reps), "aria-label": "Reps" });
      const kg = el("input", { type: "number", inputmode: "decimal", min: "0", step: "0.5", value: set.kg ?? "", "aria-label": "Weight (kg)" });
      const code = el("select", { "aria-label": "Letter" }, ...["easy", "middle", "hard"].map((c) => el("option", { value: c }, letter(c))));
      code.value = set.letter;
      const update = () => {
        const used = kg.value === "" || Number(kg.value) < 0 ? null : Number(kg.value);
        const copy = structuredClone(form);
        copy[li].sets[si] = { ...set, reps: Number(reps.value), kg: used, letter: code.value };
        save({ form: copy, leg: leg.value, started: true, next: stored.next ?? next });
      };
      reps.addEventListener("change", update);
      kg.addEventListener("change", update);
      code.addEventListener("change", update);
      log.append(el("div", { class: "setrow" }, el("span", { class: "label" }, SET_NAMES[set.kind] ?? set.kind), reps, el("span", {}, "reps at"), kg, el("span", {}, "kg"), code));
    });
    const more = el("button", { type: "button", class: "plain" }, "Add a set");
    more.addEventListener("click", () => {
      const copy = structuredClone(form);
      const last = copy[li].sets.at(-1) ?? { kind: item.plan.tier === 3 ? "range" : "follow", kg: item.plan.kg ?? null, reps: 1, letter: "easy" };
      copy[li].sets.push({ ...last, kind: last.kind === "rm" ? "follow" : last.kind });
      save({ form: copy, leg: leg.value, started: true, next: stored.next ?? next });
    });
    const fewer = el("button", { type: "button", class: "plain" }, "Remove the last set");
    fewer.addEventListener("click", () => {
      const copy = structuredClone(form);
      copy[li].sets.pop();
      save({ form: copy, leg: leg.value, started: true, next: stored.next ?? next });
    });
    log.append(more, fewer);
  });
  const keep = el("button", { type: "button", class: "primary" }, block.mode === "practice" ? "Finish the practice (nothing is sent)" : "Save the log");
  keep.addEventListener("click", async () => {
    if (block.mode !== "practice") {
      await app.queueEntry("strength", stored.day, cardEntryAnswers(block, next, leg.value, form));
    }
    writeSession(null);
    app.rerender();
  });
  log.append(keep);
  nodes.push(log);
  return nodes;
}

// --- the office micro-session (D109) ----------------------------------------------------------
// Its own card on micro-session days: the planned items, the countdown, the leg question when an
// item is lower-body, "Done as planned" and Edit. Kept on this phone until saved; once the
// countdown starts, the plan it began with is kept (a newer snapshot changes nothing in it).

function readMicro() {
  try {
    return JSON.parse(localStorage.getItem(MICRO_KEY) ?? "null");
  } catch {
    return memoryMicro;
  }
}

function writeMicro(value) {
  memoryMicro = value;
  try {
    if (value === null) localStorage.removeItem(MICRO_KEY);
    else localStorage.setItem(MICRO_KEY, JSON.stringify(value));
  } catch {
    // keep the in-memory copy
  }
}

const utcNow = () => new Date().toISOString().replace(/\.\d{3}Z$/, "Z");

function itemLines(item) {
  if (item.kind === "mobility") return [`${item.minutes} minutes`];
  const lines = [];
  if (item.warmup.length) lines.push(`Warm-up: ${item.warmup.map(([kg, reps]) => `${kg} kg × ${reps}`).join(" · ")}`);
  lines.push(`${countText(item.goal, "set", "sets")}: ${repsText(item.reps)} at ${kgText(item.kg, false)}, easy`);
  return lines;
}

function defaultMicroForm(plan) {
  return plan.items.map((item) =>
    item.kind === "mobility"
      ? { skipped: false }
      : { skipped: false, speed: null, sets: Array.from({ length: item.goal }, () => ({ kg: item.kg, reps: item.reps, letter: "easy" })) },
  );
}

function microNodes(block, day, checkIn, entries, app, container) {
  const micro = block.micro;
  if (!micro || !microDay(block, day)) return [];
  const { el } = app;
  const t = micro.texts;
  const rerender = () => renderStrength(container, app);
  const card = el("section", { class: "card" }, el("h2", {}, t.title));
  const loggedToday = entries.some(
    (e) => e.kind === "strength" && !e.deleted_at_utc && (e.answers || {}).type === "micro" && e.entry_date === day,
  );
  let stored = readMicro();
  if (!stored || stored.day !== day || (!stored.started_at && !stored.done && stored.ref !== block.plan)) {
    stored = { day, ref: block.plan, leg: null, started_at: null, plan: null, editing: false, form: null, done: false };
  }
  const save = (changes) => {
    writeMicro({ ...stored, ...changes });
    rerender();
  };
  if (stored.done || loggedToday) {
    card.append(el("p", {}, block.mode === "practice" && stored.done ? TEXT.microPractice : TEXT.microLogged));
    return [card];
  }
  const plan = stored.plan ?? microPlan(block, day, checkIn ? checkIn.answers : null, stored.leg, entries);
  for (const note of plan.info || []) card.append(el("p", { class: "hint" }, note));
  if (plan.none) {
    card.append(el("p", {}, plan.text));
    return [card];
  }
  card.append(el("p", { class: "hint" }, t.easy));
  for (const note of plan.notes) card.append(el("p", { class: "hint" }, note));
  if (plan.mobility) for (const part of plan.parts) card.append(el("p", { class: "hint" }, part));
  if (plan.ask_leg && !stored.started_at) {
    card.append(el("p", { class: "label" }, block.texts.leg_question));
    for (const [answer, label] of [["no", "No"], ["yes", "Yes"]]) {
      const button = el("button", { type: "button", class: answer === "no" ? "primary" : "plain" }, label);
      button.addEventListener("click", () => save({ leg: answer }));
      card.append(button);
    }
    return [card];
  }
  for (const item of plan.items) {
    card.append(el("p", { class: "label" }, item.item));
    for (const line of itemLines(item)) card.append(el("p", { class: "big" }, line));
    for (const note of item.notes) card.append(el("p", { class: "hint" }, note));
  }
  card.append(el("p", { class: "hint" }, t.judgement));

  // The countdown: the budget from its start; when it runs out, the session ends there.
  const budget = plan.budget_s;
  const left = () => (stored.started_at ? budget - (Date.now() - Date.parse(stored.started_at)) / 1000 : budget);
  const clock = el("p", { class: "big" }, "");
  const tick = () => {
    const remaining = left();
    clock.textContent = remaining > 0 ? `${minutes(remaining)} left` : t.time_up;
  };
  tick();
  card.append(clock);
  if (!stored.started_at) {
    const start = el("button", { type: "button", class: "plain" }, TEXT.microStart);
    start.addEventListener("click", () => save({ started_at: utcNow(), plan }));
    card.append(start);
  } else {
    microTimer = setInterval(() => (container.isConnected ? tick() : clearInterval(microTimer)), 1000);
  }

  const finish = async (form) => {
    const timeUp = Boolean(stored.started_at) && left() <= 0;
    const answers = microEntryAnswers({ plan: stored.ref }, plan, stored.leg, stored.started_at, form, timeUp);
    if (block.mode !== "practice") await app.queueEntry("strength", day, answers);
    writeMicro({ day, ref: stored.ref, done: true });
    rerender();
  };
  if (!stored.editing) {
    const done = el("button", { type: "button", class: "primary" }, t.done);
    done.addEventListener("click", () => finish(null));
    const edit = el("button", { type: "button", class: "plain" }, t.edit);
    edit.addEventListener("click", () => save({ editing: true, form: stored.form ?? defaultMicroForm(plan), plan }));
    card.append(done, edit);
    return [card];
  }

  // Edit: reps, weight and the letter of each set (or not done), the bar-speed tap, skipped.
  const form = structuredClone(stored.form ?? defaultMicroForm(plan));
  const keep = () => writeMicro({ ...stored, form, plan });
  plan.items.forEach((item, index) => {
    const edit = form[index];
    const box = el("section", { class: "card" }, el("h2", {}, item.item));
    const skipped = el("input", { type: "checkbox" });
    skipped.checked = Boolean(edit.skipped);
    skipped.addEventListener("change", () => {
      edit.skipped = skipped.checked;
      keep();
    });
    box.append(el("label", { class: "tap" }, skipped, el("span", {}, TEXT.microSkipped)));
    if (item.kind !== "mobility") {
      edit.sets.forEach((set, n) => {
        const reps = el("input", { type: "number", inputmode: "numeric", min: "0", max: "100", value: String(set.reps) });
        const weight = el("input", { type: "number", inputmode: "decimal", min: "0", step: "0.5", value: set.kg === null ? "" : String(set.kg) });
        const letter = el("select", {});
        for (const code of ["easy", "middle", "hard"]) letter.append(el("option", { value: code }, labelOf(block, code)));
        letter.append(el("option", { value: "none" }, TEXT.microNotDone));
        letter.value = set.letter;
        const change = () => {
          set.reps = Number(reps.value);
          set.kg = weight.value === "" ? null : Number(weight.value);
          set.letter = letter.value;
          keep();
        };
        for (const input of [reps, weight, letter]) input.addEventListener("change", change);
        const fields = el("div", { class: "pair" });
        fields.append(el("label", { class: "field" }, el("span", { class: "label" }, `Set ${n + 1}: reps`), reps));
        fields.append(el("label", { class: "field" }, el("span", { class: "label" }, "Weight (kg)"), weight));
        box.append(fields, el("label", { class: "field" }, el("span", { class: "label" }, "How it felt"), letter));
      });
    }
    if (item.kind === "practice") {
      box.append(el("p", { class: "label" }, t.speed));
      const speeds = el("div", { class: "choices toggle" });
      for (const { speed, label } of t.speeds) {
        const button = el("button", { type: "button", class: edit.speed === speed ? "primary" : "plain" }, label);
        button.addEventListener("click", () => {
          edit.speed = edit.speed === speed ? null : speed;
          save({ form, plan });
        });
        speeds.append(button);
      }
      box.append(speeds);
    }
    card.append(box);
  });
  const saveButton = el("button", { type: "button", class: "primary" }, TEXT.microSave);
  saveButton.addEventListener("click", () => {
    const sent = form.map((edit) =>
      edit.sets
        ? { ...edit, sets: edit.sets.filter((x) => x.letter !== "none" && Number.isInteger(x.reps) && x.reps >= 0) }
        : edit,
    );
    finish(sent);
  });
  const back = el("button", { type: "button", class: "plain" }, TEXT.microCancel);
  back.addEventListener("click", () => save({ editing: false, form, plan }));
  card.append(saveButton, back);
  return [card];
}
