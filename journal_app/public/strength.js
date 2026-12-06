// The strength planner on the phone (M15, D102). The PC prepares every number in the snapshot's
// `strength` block: each lift's prescription with the follow-ups for every letter, the table for
// missed RMs, the dose for today, tomorrow and the days after, and the texts. This file only
// picks among them by what you enter, exactly as Python does (src/coach/strength/engine.py and
// dose.py); shared fixtures written by pytest (test/fixtures/strength.json) keep the two equal.
// No DOM: app.js draws the result, and the tests run this directly.

import { checkInAnswers, strengthSteps } from "./referee.js";

export const LETTERS = ["easy", "middle", "hard"];
export const ALLOWED_BY_RUNG = ["hard", "middle", "middle", "easy", "easy"];
export const SCHEMA = 1;

const at = (letter) => LETTERS.indexOf(letter);
export const harderThan = (a, b) => at(a) > at(b);
const maxLetter = (a, b) => (at(a) >= at(b) ? a : b);
const minLetter = (a, b) => (at(a) <= at(b) ? a : b);
const oneHarder = (letter) => LETTERS[Math.min(at(letter) + 1, LETTERS.length - 1)];
const round3 = (x) => Math.round(x * 1000) / 1000;
const clone = (value) => structuredClone(value);
const isWhole = (value) => Number.isInteger(value);
const isNumber = (value) => typeof value === "number" && Number.isFinite(value);

export function fill(template, values) {
  let text = template;
  for (const [name, value] of Object.entries(values)) text = text.replaceAll(`{${name}}`, String(value));
  return text;
}

// --- the engine (engine.py) ------------------------------------------------------------------

export const rungFor = (starts, steps) => starts.filter((start) => steps >= start).length;

/** `1 set`, `2 sets`: Python's count_text says the same. */
export function countText(n, one, many) {
  return `${n} ${n === 1 ? one : many}`;
}

export function tier3Sets(planned, rung) {
  if (rung <= 1) return planned;
  const fewer = Math.max(1, planned - 1);
  if (rung === 2) return fewer;
  if (rung === 3) return Math.max(1, Math.floor(fewer / 2));
  return 1;
}

export function letterTarget(letter, rung) {
  if (rung >= 3) return "easy";
  return rung >= 1 ? minLetter(letter, "middle") : letter;
}

const kindOf = (context, name) => context.kinds.find((k) => k.kind === name);

function missedRow(context, tier, reps, letter) {
  const rows = context.missed.filter((r) => r.tier === tier && r.letter === letter);
  if (!rows.length) return null;
  const exact = rows.find((r) => r.rm === reps);
  if (exact) return exact;
  const below = rows.filter((r) => r.rm <= reps);
  const pick = (list, better) => list.reduce((a, b) => (better(b, a) ? b : a));
  return below.length ? pick(below, (b, a) => b.rm > a.rm) : pick(rows, (b, a) => b.rm < a.rm);
}

function newLift(index, plan) {
  return {
    index,
    lift: plan.lift,
    tier: plan.tier,
    status: "waiting",
    rung: null,
    warm_up: "none",
    target: null,
    kg: plan.kg ?? null,
    reps: plan.reps ?? null,
    range: plan.range ?? null,
    goal: null,
    cap: null,
    kind: null,
    label: null,
    follow_reps: null,
    stop: null,
    allowed: null,
    rest: [...plan.rest],
    adjust: 0,
    harder: false,
    stop_text: null,
    sets: [],
  };
}

const ENDED = new Set(["done", "pain", "skipped", "session_end"]);

class Run {
  constructor(session, context) {
    this.context = context;
    this.dose = session.dose;
    this.leg = null;
    this.ended = false;
    this.plans = session.lifts;
    this.lifts = session.lifts.map((plan, i) => newLift(i, plan));
    this.current = this.lifts.length ? 0 : null;
  }

  plan(lift) {
    return this.plans[lift.index];
  }

  needsLeg() {
    return this.leg === null && this.plans.some((p) => p.lower);
  }

  startLift(lift) {
    const plan = this.plan(lift);
    let rung = this.dose.rung;
    if (this.leg === "yes" && plan.lower) rung = 4;
    lift.rung = rung;
    lift.status = plan.warmup && plan.warmup.length ? "warm_up" : "ready";
    if (lift.status === "ready") this.ready(lift);
  }

  ready(lift) {
    const plan = this.plan(lift);
    const rung = lift.rung;
    lift.allowed = ALLOWED_BY_RUNG[rung];
    if (plan.tier === 3) {
      lift.target = letterTarget(plan.letter, rung);
      lift.goal = lift.cap = tier3Sets(plan.sets, rung);
      lift.status = "range";
      return;
    }
    lift.target = letterTarget(plan.letter, rung);
    if (rung <= 2) {
      lift.status = "rm";
      return;
    }
    const branch = this.branch(plan, plan.letter);
    const goal = rung === 3 ? Math.max(1, Math.floor(branch.goal / 2)) : 1;
    this.setFollowUps(lift, branch, goal, goal, "middle");
  }

  branch(plan, letter) {
    return plan.branches.find((b) => b.letter === letter);
  }

  setFollowUps(lift, branch, goal, cap, stop) {
    Object.assign(lift, {
      kind: branch.kind,
      label: kindOf(this.context, branch.kind).label,
      follow_reps: branch.reps || 1,
      goal,
      cap,
      stop,
      status: cap > 0 ? "follow" : "done",
    });
    if (cap <= 0) lift.stop_text = "no follow-ups";
  }

  advance() {
    while (this.current !== null && ENDED.has(this.lifts[this.current].status)) {
      const next = this.current + 1;
      this.current = next < this.lifts.length ? next : null;
    }
    if (this.current !== null && this.lifts[this.current].status === "waiting") {
      this.startLift(this.lifts[this.current]);
    }
  }

  apply(event) {
    const kind = event.type;
    if (this.ended) {
      if (kind === "extra") this.extra(event);
      return;
    }
    if (kind === "leg") {
      if ((event.answer === "yes" || event.answer === "no") && this.leg === null) {
        this.leg = event.answer;
        this.advance();
      }
      return;
    }
    if (kind === "end") {
      for (const lift of this.lifts) {
        if (!["done", "pain", "skipped"].includes(lift.status)) lift.status = "session_end";
      }
      this.current = null;
      this.ended = true;
      return;
    }
    if (kind === "extra") {
      this.extra(event);
      return;
    }
    if (this.needsLeg() || this.current === null) return;
    const lift = this.lifts[this.current];
    if (kind === "pain") {
      lift.status = "pain";
      lift.stop_text = "pain: this lift ends for today";
    } else if (kind === "skip") {
      lift.status = lift.sets.length ? "done" : "skipped";
    } else if (kind === "warm_up" && lift.status === "warm_up") {
      const heavy = event.feel === "heavy";
      lift.warm_up = heavy ? "heavy" : "usual";
      if (heavy && this.context.heavy_warm_up && lift.rung < 4) {
        const steps = this.dose.steps + this.context.heavy_warm_up_steps;
        lift.rung = Math.max(lift.rung, Math.min(rungFor(this.context.rung_starts, steps), 4));
      }
      lift.status = "ready";
      this.ready(lift);
    } else if (kind === "rm" && lift.status === "rm") {
      this.rm(lift, event);
    } else if (kind === "set" && lift.status === "follow") {
      this.follow(lift, event);
    } else if (kind === "set" && lift.status === "range") {
      this.rangeSet(lift, event);
    }
    this.advance();
  }

  // The weight used: the one entered with the set (never below 0), else the lift's current one.
  // An entered weight becomes the lift's weight for the sets after it (as in Python).
  weight(lift, event) {
    if (isNumber(event.kg) && event.kg >= 0) lift.kg = event.kg;
    return lift.kg;
  }

  log(lift, kind, event, kg, flags = {}) {
    const done = { kind, kg, reps: event.reps, letter: event.letter };
    for (const key of ["rest_s", "at"]) {
      if (event[key] !== undefined && event[key] !== null) done[key] = event[key];
    }
    for (const [key, value] of Object.entries(flags)) if (value) done[key] = true;
    lift.sets.push(done);
    return done;
  }

  valid(event) {
    return LETTERS.includes(event.letter) && isWhole(event.reps);
  }

  rm(lift, event) {
    const plan = this.plan(lift);
    if (!this.valid(event)) return;
    const kg = this.weight(lift, event);
    const form = Boolean(event.form);
    const left4 = Boolean(event.left4) && event.letter === "easy";
    const draining = Boolean(event.draining);
    const past = harderThan(form ? "hard" : event.letter, lift.allowed);
    this.log(lift, "rm", event, kg, { form, left4, draining, past });
    const reps = event.reps;
    const target = lift.target;
    const letter = form ? "hard" : event.letter;
    const shifted = draining && this.context.harder_shift_letter ? oneHarder(letter) : letter;
    lift.harder = reps < plan.reps || harderThan(letter, target) || draining;
    if (reps <= 0) {
      lift.status = "done";
      lift.stop_text = "no reps on the RM: no follow-ups";
      return;
    }
    let branch;
    let goal;
    let cap;
    if (reps < plan.reps) {
      const row = missedRow(this.context, plan.tier, reps, shifted);
      if (row === null) {
        lift.status = "done";
        lift.stop_text = "no follow-ups for these reps";
        return;
      }
      branch = row;
      goal = cap = row.goal;
    } else {
      branch = this.branch(plan, shifted);
      goal = branch.goal;
      cap = branch.cap;
    }
    if (lift.rung >= 2 || (lift.harder && this.context.harder_cap_at_goal)) cap = Math.min(cap, goal);
    const reference = kindOf(this.context, branch.kind).stop_from === "target" ? target : letter;
    let stop = maxLetter(reference, this.context.stops_lowest);
    if (lift.rung >= 1) stop = minLetter(stop, "middle");
    if (lift.harder && this.context.harder_rest_top) lift.rest = [lift.rest[1], lift.rest[1]];
    this.setFollowUps(lift, branch, goal, cap, stop);
  }

  follow(lift, event) {
    if (!this.valid(event)) return;
    const kg = this.weight(lift, event);
    const past = harderThan(event.letter, lift.allowed);
    const slipping = Boolean(event.slipping);
    const tooHard = Boolean(event.too_hard);
    this.log(lift, "follow", event, kg, { slipping, too_hard: tooHard, past });
    const done = lift.sets.filter((s) => s.kind === "follow").length;
    const letter = event.letter;
    if (letter === lift.stop || harderThan(letter, lift.stop)) {
      lift.status = "done";
      lift.stop_text = `stop: the stop letter reached, ${countText(done, "follow-up", "follow-ups")}`;
      return;
    }
    if (done >= lift.cap) {
      lift.status = "done";
      lift.stop_text = `stop: at the cap, ${countText(done, "follow-up", "follow-ups")}`;
      return;
    }
    if (slipping && done >= lift.goal) {
      lift.status = "done";
      lift.stop_text = `stop: technique slipping past the goal, ${countText(done, "follow-up", "follow-ups")}`;
      return;
    }
    if (slipping || tooHard) {
      lift.adjust += 1;
      const order = this.context.adjust_order;
      if (lift.adjust > order.length) {
        lift.status = "done";
        lift.stop_text = `stop: still too hard after the changes, ${countText(done, "follow-up", "follow-ups")}`;
        return;
      }
      const change = order[lift.adjust - 1];
      if (change === "longer_rest") {
        const top = lift.rest[1] + this.context.extra_rest_s;
        lift.rest = [top, top];
      } else if (change === "fewer_reps") {
        lift.follow_reps = Math.max(1, lift.follow_reps - 1);
      } else if (change === "lighter" && lift.kg !== null) {
        lift.kg = Math.max(0, round3(lift.kg - this.plan(lift).increment));
      }
      return;
    }
    const rest = event.rest_s;
    if (
      done >= lift.goal &&
      this.context.rest_bounds_extra &&
      isWhole(rest) &&
      rest > this.plan(lift).rest[1] &&
      lift.adjust === 0
    ) {
      lift.status = "done";
      lift.stop_text = `stop: past the goal the rest went beyond the tier's, ${countText(done, "follow-up", "follow-ups")}`;
    }
  }

  rangeSet(lift, event) {
    if (!this.valid(event)) return;
    const plan = this.plan(lift);
    const kg = this.weight(lift, event);
    const past = harderThan(event.letter, lift.allowed);
    this.log(lift, "range", event, kg, { past });
    const done = lift.sets.filter((s) => s.kind === "range").length;
    const [low, high] = plan.range;
    if (kg !== null) {
      if (event.reps < low) lift.kg = Math.max(0, round3(kg - plan.increment));
      else if (event.reps > high) lift.kg = round3(kg + plan.increment);
    }
    if (past) {
      lift.status = "done";
      lift.stop_text = `stop: harder than this rung allows, ${countText(done, "set", "sets")}`;
    } else if (done >= lift.cap) {
      lift.status = "done";
      lift.stop_text = `done: ${countText(done, "set", "sets")}`;
    }
  }

  extra(event) {
    const index = event.lift;
    if (!isWhole(index) || index < 0 || index >= this.lifts.length) return;
    const lift = this.lifts[index];
    if (!["done", "session_end"].includes(lift.status) || !lift.sets.length) return;
    if (!this.valid(event)) return;
    const kg = isNumber(event.kg) ? event.kg : lift.kg;
    this.log(lift, "extra", event, kg);
  }

  nextStep() {
    if (this.ended) return { type: "done" };
    if (this.needsLeg()) return { type: "leg" };
    if (this.current === null) return { type: "done" };
    const lift = this.lifts[this.current];
    const plan = this.plan(lift);
    const base = { lift: lift.index, rung: lift.rung };
    if (lift.status === "warm_up") return { type: "warm_up", ...base, sets: clone(plan.warmup) };
    if (lift.status === "rm") {
      return {
        type: "rm",
        ...base,
        kg: lift.kg,
        reps: plan.reps,
        letter: lift.target,
        rest: [...(plan.rm_rest && plan.rm_rest.length ? plan.rm_rest : plan.rest)],
      };
    }
    if (lift.status === "follow") {
      const done = lift.sets.filter((s) => s.kind === "follow").length;
      return {
        type: "follow",
        ...base,
        number: done + 1,
        goal: lift.goal,
        cap: lift.cap,
        kg: lift.kg,
        reps: lift.follow_reps,
        label: lift.label,
        stop: lift.stop,
        rest: [...lift.rest],
      };
    }
    if (lift.status === "range") {
      const done = lift.sets.filter((s) => s.kind === "range").length;
      return {
        type: "range",
        ...base,
        number: done + 1,
        sets: lift.cap,
        kg: lift.kg,
        range: [...plan.range],
        letter: lift.target,
        rest: [...plan.rest],
      };
    }
    return { type: "done" };
  }
}

// The lifts as prescribed for a session on `day`: after a gap the PC's re-entry variant (J9).
export function forDay(lifts, day) {
  return lifts.map((original) => {
    const plan = clone(original);
    if (plan.gap_lighter_from && day >= plan.gap_lighter_from) {
      plan.kg = plan.lighter_kg ?? null;
      plan.warmup = plan.lighter_warmup || [];
      plan.reentry = true;
    }
    if (plan.gap_easy_from && day >= plan.gap_easy_from) {
      plan.reentry = true;
      if (plan.tier < 3) plan.letter = "easy";
    }
    return plan;
  });
}

// The state after `events`; the inputs are never changed.
export function runSession(session, context, events) {
  const state = new Run(clone(session), context);
  if (state.dose.rung === null || state.dose.rung === undefined) {
    return { none: true, leg: null, ended: false, lifts: [], next: { type: "done" } };
  }
  if (!state.needsLeg()) state.advance();
  for (const event of events) state.apply(event);
  return {
    none: false,
    leg: state.leg,
    ended: state.ended,
    lifts: state.lifts.map((lift) => ({ ...lift })),
    next: state.nextStep(),
  };
}

// The `lifts` of the strength entry (src/coach/strength/log.py's format).
export function entryLifts(state, plans) {
  return state.lifts.map((lift, i) => {
    const plan = plans[i];
    let ended = ["pain", "skipped", "session_end"].includes(lift.status) ? lift.status : "done";
    if (["waiting", "warm_up", "ready", "rm", "follow", "range"].includes(lift.status)) ended = "session_end";
    const found = lift.sets.find((s) => s.kg !== null && s.kg !== undefined);
    return {
      lift: lift.lift,
      tier: lift.tier,
      rung: lift.rung ?? 0,
      target: lift.target,
      kg: plan.kg ?? (found ? found.kg : null),
      reps: plan.reps ?? null,
      range: plan.range ?? null,
      goal: lift.goal,
      cap: lift.cap,
      warm_up: lift.warm_up,
      ended,
      sets: clone(lift.sets),
    };
  });
}

// --- the dose (dose.py) ----------------------------------------------------------------------

const DAY_MS = 86_400_000;
const dayNumber = (iso) => Date.parse(`${iso}T00:00:00Z`) / DAY_MS;
const daysBetween = (from, to) => Math.round(dayNumber(to) - dayNumber(from));

// The PC's entry for `day`, else its last earlier day's phase alone (with notes); never a card
// for another day.
export function dayFor(days, day, texts) {
  const found = days.find((d) => d.date === day);
  if (found) return [found, found.card ? [] : [texts.no_day_dose]];
  const earlier = days.filter((d) => d.date < day);
  if (!earlier.length) return [null, []];
  const last = earlier.reduce((a, b) => (b.date > a.date ? b : a));
  const phaseOnly = { ...last, card: false, date: day, parts: last.card ? last.parts.slice(0, 1) : [...last.parts] };
  return [phaseOnly, [texts.no_day_dose, texts.no_phase_day]];
}

// A session's dose on `day` with its check-in (null: none), as dose.session_dose.
export function sessionDose({ dose, days, cutoffs, context, texts }, day, answers, poorSteps = 0, poorPart = null, sessionDates = []) {
  const [entry, notes] = dayFor(days, day, texts);
  let info = [...notes];
  if (entry === null) return { none: true, text: texts.no_plan_day, steps: 0, rung: null, parts: [], info: [texts.no_day_dose] };
  const block = { ...dose, none: entry.none, base: entry.base, parts: entry.parts };
  const resolved = strengthSteps({ strength: block, cutoffs }, answers);
  if (answers === null || answers === undefined) info = [...info, texts.no_check_in];
  if (resolved.none) return { none: true, text: resolved.text, steps: 0, rung: null, parts: [], info };
  const steps = resolved.steps + poorSteps;
  const parts = [...resolved.parts];
  if (poorSteps && poorPart) parts.push(poorPart);
  let rung = rungFor(context.rung_starts, steps);
  const earlier = sessionDates.filter((d) => d < day).sort();
  const inWeek = earlier.filter((d) => daysBetween(d, day) <= 6);
  if (inWeek.length >= context.max_sessions_7d) {
    rung = 4;
    parts.push(fill(texts.floor_sessions, { count: inWeek.length, days: 7 }));
  } else if (earlier.length && daysBetween(earlier[earlier.length - 1], day) <= context.min_rest_days) {
    rung = 4;
    parts.push(context.min_rest_days === 1 ? texts.floor_rest_one : fill(texts.floor_rest, { days: context.min_rest_days }));
  }
  return { none: false, text: null, steps, rung: Math.min(rung, 4), parts, info };
}

// --- the Strength tab, as plain data ---------------------------------------------------------

export const TEXT = {
  off: "No strength plans from the PC: `[strength] mode` is off there, or the planner is off.",
  otherSchema: "The PC sent strength plans in a newer format than this page knows. Reload the page.",
  checkInFirst: "The session's dose uses your check-in: log it first, or start anyway (without it).",
  practice: "Practice: entries are thrown away, and nothing is sent to the PC.",
  saved: "Saved on this phone; it is sent with the journal's queue.",
  microLogged: "Micro-session logged today: one a day.",
  microPractice: "Practice: the micro-session is done, and nothing is sent.",
  microStart: "Start the countdown",
  microNotDone: "Not done",
  microSkipped: "Skipped",
  microSave: "Save the micro-session",
  microCancel: "Back to the plan",
};

// Main sessions only: a micro-session (D109) never moves the rotation, the dose or the lifts.
const isMicro = (e) => (e.answers || {}).type === "micro";
const strengthEntries = (entries) =>
  entries.filter((e) => e.kind === "strength" && !e.deleted_at_utc && !isMicro(e));

// The sessions this phone logged that the PC has not planned from yet.
export function unseenSessions(block, entries) {
  const seen = new Set(block.seen || []);
  const until = block.log_until || null;
  return strengthEntries(entries)
    .filter((e) => !seen.has(e.id) && (until === null || e.submitted_at_utc > until))
    .sort((a, b) => (a.entry_date + a.submitted_at_utc).localeCompare(b.entry_date + b.submitted_at_utc));
}

// The session to show on the phone's day, with its dose and lifts ready for the engine.
export function nextSession(block, phoneToday, checkInAnswers, entries) {
  const unseen = unseenSessions(block, entries);
  const keys = block.sessions.map((s) => s.session);
  let key = block.next;
  const notes = [];
  if (unseen.length) {
    const last = unseen[unseen.length - 1].answers.session;
    const index = keys.indexOf(last);
    key = keys[(index + 1) % keys.length];
    if (unseen.some((e) => e.answers.session === key)) notes.push(block.texts.not_seen);
  }
  const session = block.sessions.find((s) => s.session === key);
  if (!session) return null;
  const dates = [...(block.recent || []), ...unseen.map((e) => e.entry_date)];
  const poor = unseen.length ? [0, null] : [block.poor_steps, block.poor_part];
  const dose = sessionDose(block, phoneToday, checkInAnswers, poor[0], poor[1], dates);
  const lifts = forDay(session.lifts.map((i) => block.lifts[i]), phoneToday);
  return {
    key,
    due: session.due,
    lifts,
    dose,
    notes: [...notes, ...dose.info],
    engine: { session: key, lifts, dose: { rung: dose.rung, steps: dose.steps } },
  };
}

export function labelOf(block, letter) {
  return block.letters.find((l) => l.letter === letter)?.label ?? letter;
}

// The strength entry for a finished (or ended) live session.
export function entryAnswers(block, next, state, mode, startedAt) {
  return {
    format: 1,
    plan: block.plan,
    session: next.key,
    mode,
    rung: next.dose.rung ?? 0,
    steps: next.dose.steps,
    parts: next.dose.parts.slice(0, 12).map((p) => p.slice(0, 300)),
    ...(state.leg ? { leg: state.leg } : {}),
    ...(startedAt ? { started_at: startedAt } : {}),
    lifts: entryLifts(state, next.lifts),
  };
}

// The card's log form, every planned set filled in "as planned" (the RM at its target letter,
// the follow-ups at the easy letter). You change what differed.
export function cardDefaults(block, next, leg) {
  return next.lifts.map((plan) => {
    let rung = next.dose.rung ?? 0;
    if (leg === "yes" && plan.lower) rung = 4;
    if (plan.tier === 3) {
      const count = tier3Sets(plan.sets, rung);
      const sets = Array.from({ length: count }, () => ({
        kind: "range",
        kg: plan.kg ?? null,
        reps: plan.range[1],
        letter: letterTarget(plan.letter, rung),
      }));
      return { plan, rung, target: letterTarget(plan.letter, rung), goal: count, cap: count, sets };
    }
    const target = letterTarget(plan.letter, rung);
    const branch = plan.branches.find((b) => b.letter === plan.letter);
    const sets = [];
    let goal = branch.goal;
    let cap = rung >= 2 ? branch.goal : branch.cap;
    if (rung <= 2) sets.push({ kind: "rm", kg: plan.kg ?? null, reps: plan.reps, letter: target });
    else {
      goal = cap = rung === 3 ? Math.max(1, Math.floor(branch.goal / 2)) : 1;
    }
    for (let i = 0; i < goal; i++) sets.push({ kind: "follow", kg: plan.kg ?? null, reps: branch.reps || 1, letter: "easy" });
    return { plan, rung, target, goal, cap, sets };
  });
}

// The entry from the card's log form.
export function cardEntryAnswers(block, next, leg, form) {
  return {
    format: 1,
    plan: block.plan,
    session: next.key,
    mode: "card",
    rung: next.dose.rung ?? 0,
    steps: next.dose.steps,
    parts: next.dose.parts.slice(0, 12).map((p) => p.slice(0, 300)),
    ...(leg ? { leg } : {}),
    lifts: form.map((item) => ({
      lift: item.plan.lift,
      tier: item.plan.tier,
      rung: item.rung,
      target: item.target,
      kg: item.plan.kg ?? null,
      reps: item.plan.reps ?? null,
      range: item.plan.range ?? null,
      goal: item.goal,
      cap: item.cap,
      warm_up: "none",
      ended: item.sets.length ? "done" : "skipped",
      sets: item.sets.map((s, i) => {
        const set = { kind: s.kind, kg: s.kg, reps: s.reps, letter: s.letter };
        const follows = item.sets.slice(0, i + 1).filter((x) => x.kind === "follow").length;
        if (s.kind === "follow" && follows > item.cap) set.kind = "extra";
        return set;
      }),
    })),
  };
}

// --- office micro-sessions (D109) --------------------------------------------------------------
// The day's items from the PC's candidates (`strength.micro`, `strength.micro_items`), exactly as
// Python's src/coach/strength/micro.py `micro_plan`; shared fixtures (test/fixtures/
// strength_micro.json) keep the two equal.

const WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const isoWeekday = (iso) => ((new Date(`${iso}T00:00:00Z`).getUTCDay() + 6) % 7) + 1;
const addDays = (iso, days) => new Date(Date.parse(`${iso}T00:00:00Z`) + days * DAY_MS).toISOString().slice(0, 10);
const mondayOf = (iso) => addDays(iso, 1 - isoWeekday(iso));
// As Python's f"{kg:g} kg": six significant digits, no trailing zeros.
const kgText = (kg) => `${Number(Number(kg).toPrecision(6))} kg`;

export function setsSeconds(reps, t) {
  if (!reps.length) return 0;
  return reps.length * t.setup_s + reps.reduce((a, b) => a + b, 0) * t.rep_s + (reps.length - 1) * t.rest_s;
}

export const warmUpSeconds = (count, t) => count * (t.warm_up_s + t.change_s);

export function itemSeconds(item, t) {
  if (item.kind === "mobility") return item.minutes * 60;
  return warmUpSeconds(item.warmup.length, t) + setsSeconds(Array(item.goal).fill(item.reps), t);
}

export function planSeconds(items, t) {
  if (!items.length) return 0;
  return items.reduce((sum, item) => sum + itemSeconds(item, t), 0) + (items.length - 1) * t.between_s;
}

const microEntries = (entries) => entries.filter((e) => e.kind === "strength" && !e.deleted_at_utc && isMicro(e));

function unseenOf(entries, seen, until) {
  const known = new Set(seen || []);
  return entries
    .filter((e) => !known.has(e.id) && (until === null || until === undefined || e.submitted_at_utc > until))
    .sort((a, b) => (a.entry_date + a.submitted_at_utc).localeCompare(b.entry_date + b.submitted_at_utc));
}

// The main session the Strength tab shows for `day`, if it is due by then.
export function mainDue(block, day, entries) {
  const unseen = unseenSessions(block, entries);
  const keys = block.sessions.map((x) => x.session);
  let key = block.next;
  if (unseen.length) {
    const index = keys.indexOf(unseen[unseen.length - 1].answers.session);
    key = keys.length ? keys[(index + 1) % keys.length] : null;
  }
  const session = block.sessions.find((x) => x.session === key);
  return session && session.due <= day ? key : null;
}

// M9's steps alone: no poor-session step, no floor (D104 ignores micro-sessions).
export function microDose(block, day, answers) {
  const t = block.texts;
  const [entry, notes] = dayFor(block.days, day, t);
  let info = [...notes];
  if (entry === null) return { none: true, text: t.no_plan_day, steps: 0, rung: null, parts: [], info: [t.no_day_dose], flagged: null };
  const strength = { ...block.dose, none: entry.none, base: entry.base, parts: entry.parts };
  const resolved = strengthSteps({ strength, cutoffs: block.cutoffs }, answers);
  if (answers === null || answers === undefined) info = [...info, t.no_check_in];
  if (resolved.none) return { none: true, text: resolved.text, steps: 0, rung: null, parts: [], info, flagged: null };
  const steps = resolved.steps;
  const rung = Math.min(rungFor(block.context.rung_starts, steps), 4);
  const mt = block.micro.texts;
  const checked = checkInAnswers(answers) || {};
  const why = [];
  if (rung >= 3) why.push(fill(mt.why_rung, { rung }));
  if (checked.illness === "above_neck") why.push(mt.why_illness);
  if (checked.injury_strength === "limits") why.push(mt.why_injury);
  return { none: false, text: null, steps, rung, parts: [...resolved.parts], info, flagged: why.length ? why.join("; ") : null };
}

// Whether `day` is one of the micro-session days (Monday to Friday by default).
export const microDay = (block, day) => Boolean(block.micro) && block.micro.days.includes(isoWeekday(day));

// Start small: one item until `start_weeks` weeks after the first day offered.
export function itemsMaxFor(micro, day) {
  const weeks = micro.start_weeks;
  if (weeks > 0 && (micro.start === null || day < addDays(micro.start, 7 * weeks))) return 1;
  return micro.items_max;
}

function owedOf(item, micro, day, unseen) {
  const week = mondayOf(day);
  const base = week > micro.week ? item.weekly : item.owed;
  let done = 0;
  for (const e of unseen) {
    if (mondayOf(e.entry_date) !== week || e.entry_date > day) continue;
    for (const found of e.answers.items || []) if (found.item === item.item) done += (found.sets || []).length;
  }
  return Math.max(0, base - done);
}

function candidateOf(item, micro, owed, variants) {
  const t = micro.timing;
  const out = {
    item: item.item,
    kind: item.kind,
    lift: item.lift ?? null,
    region: item.region,
    kg: null,
    reps: null,
    range: item.range ?? null,
    goal: 0,
    warmup: [],
    minutes: null,
    notes: [],
  };
  if (item.kind === "mobility") {
    out.minutes = item.minutes;
    out.seconds = out.minutes * 60;
    return out;
  }
  if (item.kind === "practice") {
    const work = setsSeconds(Array(micro.practice_sets).fill(micro.practice_reps), t);
    out.variants = variants.map((v) => ({ kg: v.kg, warmup: v.warmup.map((pair) => [...pair]), seconds: warmUpSeconds(v.warmup.length, t) + work }));
    const lightest = out.variants[out.variants.length - 1];
    Object.assign(out, { kg: lightest.kg, reps: micro.practice_reps, goal: micro.practice_sets, warmup: lightest.warmup, seconds: lightest.seconds });
    const template = micro.texts[item.from === "easy" ? "practice_easy" : "practice_plan"];
    out.notes.push(fill(template, { share: micro.share, kg: kgText(item.from_kg) }));
    return out;
  }
  const count = item.kind === "add" ? item.count : Math.min(micro.moved_sets, owed);
  Object.assign(out, { kg: item.kg ?? null, reps: item.reps, goal: count });
  out.seconds = setsSeconds(Array(count).fill(item.reps), t);
  if (item.kind === "move") out.notes.push(fill(micro.texts.moved, { owed, weekly: item.weekly, session: item.session }));
  if (out.kg === null) out.notes.push(micro.texts.no_kg); // a moved lift never weighed
  return out;
}

// The micro-session for `day` with its check-in (null: none), the leg answer (null: not asked
// yet) and this phone's entries (sent and queued).
export function microPlan(block, day, answers, leg, entries) {
  const micro = block.micro;
  if (!micro) return { none: true, text: null, items: [] };
  const mt = micro.texts;
  const t = micro.timing;
  if (!micro.days.includes(isoWeekday(day))) {
    return { none: true, text: fill(mt.not_today, { days: micro.days.map((d) => WEEKDAYS[d - 1]).join(", ") }), items: [] };
  }
  const dose = microDose(block, day, answers);
  if (dose.none) return { none: true, text: dose.text, items: [], info: dose.info };
  const listed = block.micro_items || [];
  const unseen = unseenOf(microEntries(entries), micro.seen, micro.log_until);
  const last = new Map(listed.map((item) => [item.item, item.last]));
  for (const e of unseen) {
    for (const found of e.answers.items || []) {
      const name = found.item;
      if (last.has(name) && (last.get(name) === null || e.entry_date > last.get(name))) last.set(name, e.entry_date);
    }
  }
  const logged = new Set();
  for (const e of strengthEntries(entries)) {
    if (e.entry_date === day) for (const lift of e.answers.lifts || []) logged.add(lift.lift);
  }
  const due = mainDue(block, day, entries);
  const flagged = dose.flagged;
  const variants = new Map();
  for (const item of listed) {
    if (item.kind !== "practice") continue;
    if (!variants.has(item.item)) variants.set(item.item, []);
    variants.get(item.item).push(item);
  }
  const candidates = [];
  listed.forEach((item, index) => {
    const kind = item.kind;
    if (kind === "practice" && item.variant !== 0) return;
    if ((kind === "mobility") !== (flagged !== null)) return;
    if (leg === "yes" && item.region === "lower") return;
    if (kind === "practice" && (logged.has(item.lift) || item.session === due)) return;
    const owed = kind === "move" ? owedOf(item, micro, day, unseen) : null;
    if (kind === "move" && owed <= 0) return;
    const group = kind === "move" && owed ? 0 : 1;
    candidates.push({ key: [group, last.get(item.item) || "", index], item, owed });
  });
  candidates.sort((a, b) => a.key[0] - b.key[0] || (a.key[1] < b.key[1] ? -1 : a.key[1] > b.key[1] ? 1 : 0) || a.key[2] - b.key[2]);
  const budget = t.budget_s;
  const between = t.between_s;
  const most = itemsMaxFor(micro, day);
  const chosen = [];
  let total = 0;
  let practice = null;
  for (const { item, owed } of candidates) {
    if (chosen.length >= most) break;
    if (item.kind === "practice" && practice !== null) continue;
    const found = candidateOf(item, micro, owed, variants.get(item.item) || []);
    const need = found.seconds + (chosen.length ? between : 0);
    if (total + need > budget) continue;
    chosen.push(found);
    total += need;
    if (found.kind === "practice") practice = found;
  }
  if (practice !== null) {
    const others = total - practice.seconds;
    let variant = practice.variants[practice.variants.length - 1];
    for (const v of practice.variants) {
      if (others + v.seconds <= budget) {
        variant = v;
        break;
      }
    }
    if (variant !== practice.variants[0]) practice.notes.push(fill(mt.lighter, { minutes: Math.floor(budget / 60) }));
    Object.assign(practice, { kg: variant.kg, warmup: variant.warmup, seconds: variant.seconds });
    total = others + variant.seconds;
  }
  for (const found of chosen) delete found.variants;
  const notes = [];
  if (most === 1 && micro.items_max > 1 && micro.start_weeks > 0 && micro.start) {
    notes.push(fill(mt.start_small, { date: addDays(micro.start, 7 * micro.start_weeks), items: micro.items_max }));
  }
  const parts = [...dose.parts];
  if (flagged) notes.unshift(fill(mt.mobility, { why: flagged }));
  if (leg === "yes") parts.push(mt.leg_yes);
  return {
    none: !chosen.length,
    text: chosen.length ? null : mt.no_items,
    rung: dose.rung,
    steps: dose.steps,
    parts,
    info: dose.info,
    mobility: flagged !== null,
    ask_leg: (leg === null || leg === undefined) && chosen.some((x) => x.region === "lower"),
    budget_s: budget,
    seconds: total,
    notes,
    items: chosen,
  };
}

// The `strength` entry of type micro: "Done as planned" (no form), or the edited form: per item
// its sets ({kg, reps, letter}), the speed tap and whether it was skipped. A set harder than easy
// ends its item: the sets after it are dropped.
export function microEntryAnswers(block, plan, leg, startedAt, form = null, timeUp = false) {
  const items = plan.items.map((item, index) => {
    const edit = form !== null && index < form.length ? form[index] : null;
    let sets = [];
    let ended;
    if (item.kind === "mobility") {
      ended = edit !== null && edit.skipped ? "skipped" : "done";
    } else {
      const planned = Array.from({ length: item.goal }, () => ({ kg: item.kg, reps: item.reps, letter: "easy" }));
      const given = edit === null ? planned : edit.sets || [];
      for (const x of given) {
        sets.push({ kg: x.kg, reps: x.reps, letter: x.letter });
        if (x.letter !== "easy") break;
      }
      if (sets.some((x) => x.letter !== "easy")) ended = "harder";
      else if (!sets.length || (edit !== null && edit.skipped)) {
        sets = [];
        ended = "skipped";
      } else if (sets.length < item.goal && timeUp) ended = "time";
      else ended = "done";
    }
    const found = { item: item.item, kind: item.kind, region: item.region };
    if (item.lift) found.lift = item.lift;
    if (item.kind === "mobility") found.minutes = item.minutes;
    else {
      Object.assign(found, { kg: item.kg, reps: item.reps, goal: item.goal });
      if (item.range) found.range = [...item.range];
      if (item.kind === "practice") {
        found.warm_ups = item.warmup.length;
        const speed = edit !== null ? edit.speed : null;
        if (speed) found.speed = speed;
      }
    }
    found.ended = ended;
    found.sets = sets;
    return found;
  });
  return {
    format: 1,
    type: "micro",
    plan: block.plan,
    mode: startedAt ? "live" : "card",
    rung: plan.rung || 0,
    steps: plan.steps,
    parts: plan.parts.slice(0, 12).map((p) => p.slice(0, 300)),
    ...(leg ? { leg } : {}),
    ...(startedAt ? { started_at: startedAt } : {}),
    items,
  };
}
