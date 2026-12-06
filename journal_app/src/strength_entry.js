// Checks of a strength session's entry (M15, D103): the same rules as Python's
// src/coach/strength/log.py `validate_answers`. A strength entry is a log of sets, not a form of
// questions, so it is checked here rather than against questions.json. Shared payloads written by
// pytest (test/fixtures/strength_entries.json) keep the two in step. An office micro-session
// (D109) is a strength entry of type "micro", with items instead of lifts: the entry kinds and the
// table stay as they are.

const LETTERS = ["easy", "middle", "hard"];
const MODES = ["live", "card"];
const SET_KINDS = ["rm", "follow", "range", "extra"];
const ENDINGS = ["done", "pain", "skipped", "session_end"];
const WARM_UPS = ["usual", "heavy", "none"];
const TAPS = ["form", "left4", "draining", "slipping", "too_hard", "past"];
const MAX_LIFTS = 12;
const MAX_SETS = 40;
const MAX_NAME = 60;
const MAX_PLAN = 80;
const MAX_PARTS = 12;
const MAX_PART = 300;
const MAX_KG = 1000;
const MAX_REPS = 100;
const MAX_REST_S = 3 * 3600;
const UTC = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?Z$/;
const MICRO = "micro";
const MICRO_KINDS = ["practice", "add", "move", "mobility"];
const MICRO_ENDINGS = ["done", "harder", "time", "skipped"];
const SPEEDS = ["fast", "usual", "slow"];
const REGIONS = ["lower", "upper", "other"];
const MAX_MICRO_ITEMS = 4;
const MAX_MICRO_SETS = 10;
const MAX_MICRO_MINUTES = 10;

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);
const whole = (value, low, high) => Number.isInteger(value) && value >= low && value <= high;
const weight = (value) => typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= MAX_KG;
const given = (item, key) => Object.hasOwn(item, key) && item[key] !== null;

function unknownKeys(item, allowed, where, problems) {
  for (const key of Object.keys(item).sort()) {
    if (!allowed.includes(key)) problems.push(`${where}: unknown field '${key.slice(0, 40)}'`);
  }
}

function checkSet(item, where, problems) {
  if (!isObject(item)) {
    problems.push(`${where}: not an object`);
    return;
  }
  unknownKeys(item, ["kind", "kg", "reps", "letter", "rest_s", "at", ...TAPS], where, problems);
  if (!SET_KINDS.includes(item.kind)) problems.push(`${where}.kind: not one of ${SET_KINDS.join(", ")}`);
  if (given(item, "kg") && !weight(item.kg)) problems.push(`${where}.kg: not a weight from 0 to ${MAX_KG}`);
  if (!whole(item.reps, 0, MAX_REPS)) problems.push(`${where}.reps: not an integer 0–${MAX_REPS}`);
  if (!LETTERS.includes(item.letter)) problems.push(`${where}.letter: not one of ${LETTERS.join(", ")}`);
  if (given(item, "rest_s") && !whole(item.rest_s, 0, MAX_REST_S)) {
    problems.push(`${where}.rest_s: not an integer 0–${MAX_REST_S}`);
  }
  if (Object.hasOwn(item, "at") && !(typeof item.at === "string" && UTC.test(item.at))) {
    problems.push(`${where}.at: not an ISO 8601 UTC timestamp`);
  }
  for (const tap of TAPS) {
    if (Object.hasOwn(item, tap) && item[tap] !== true) problems.push(`${where}.${tap}: only true is sent`);
  }
}

function checkLift(item, where, problems) {
  if (!isObject(item)) {
    problems.push(`${where}: not an object`);
    return;
  }
  const allowed = ["lift", "tier", "rung", "target", "kg", "reps", "range", "goal", "cap", "warm_up", "ended", "sets"];
  unknownKeys(item, allowed, where, problems);
  if (typeof item.lift !== "string" || item.lift.length === 0 || item.lift.length > MAX_NAME) {
    problems.push(`${where}.lift: not a name of 1 to ${MAX_NAME} characters`);
  }
  if (!whole(item.tier, 1, 3)) problems.push(`${where}.tier: not 1, 2 or 3`);
  if (!whole(item.rung, 0, 4)) problems.push(`${where}.rung: not an integer 0–4`);
  if (given(item, "target") && !LETTERS.includes(item.target)) {
    problems.push(`${where}.target: not one of ${LETTERS.join(", ")}`);
  }
  if (given(item, "kg") && !weight(item.kg)) problems.push(`${where}.kg: not a weight from 0 to ${MAX_KG}`);
  for (const key of ["reps", "goal", "cap"]) {
    if (given(item, key) && !whole(item[key], 0, MAX_REPS)) problems.push(`${where}.${key}: not an integer 0–${MAX_REPS}`);
  }
  if (given(item, "range")) {
    const span = item.range;
    const ok = Array.isArray(span) && span.length === 2 && span.every((v) => whole(v, 1, MAX_REPS));
    if (!ok || span[0] >= span[1]) problems.push(`${where}.range: not two rising integers`);
  }
  if (!WARM_UPS.includes(item.warm_up)) problems.push(`${where}.warm_up: not one of ${WARM_UPS.join(", ")}`);
  if (!ENDINGS.includes(item.ended)) problems.push(`${where}.ended: not one of ${ENDINGS.join(", ")}`);
  if (!Array.isArray(item.sets) || item.sets.length > MAX_SETS) {
    problems.push(`${where}.sets: not a list of at most ${MAX_SETS}`);
    return;
  }
  item.sets.forEach((found, index) => checkSet(found, `${where}.sets[${index}]`, problems));
}

function checkMicroSet(item, where, problems) {
  if (!isObject(item)) {
    problems.push(`${where}: not an object`);
    return;
  }
  unknownKeys(item, ["kg", "reps", "letter", "at"], where, problems);
  if (given(item, "kg") && !weight(item.kg)) problems.push(`${where}.kg: not a weight from 0 to ${MAX_KG}`);
  if (!whole(item.reps, 0, MAX_REPS)) problems.push(`${where}.reps: not an integer 0–${MAX_REPS}`);
  if (!LETTERS.includes(item.letter)) problems.push(`${where}.letter: not one of ${LETTERS.join(", ")}`);
  if (Object.hasOwn(item, "at") && !(typeof item.at === "string" && UTC.test(item.at))) {
    problems.push(`${where}.at: not an ISO 8601 UTC timestamp`);
  }
}

function checkMicroItem(item, where, problems) {
  if (!isObject(item)) {
    problems.push(`${where}: not an object`);
    return;
  }
  const allowed = ["item", "kind", "lift", "region", "kg", "reps", "range", "goal", "warm_ups", "minutes", "speed", "ended", "sets"];
  unknownKeys(item, allowed, where, problems);
  for (const key of ["item", "lift"]) {
    const name = item[key];
    if ((key === "item" || given(item, key)) && !(typeof name === "string" && name.length > 0 && name.length <= MAX_NAME)) {
      problems.push(`${where}.${key}: not a name of 1 to ${MAX_NAME} characters`);
    }
  }
  if (!MICRO_KINDS.includes(item.kind)) problems.push(`${where}.kind: not one of ${MICRO_KINDS.join(", ")}`);
  if (!REGIONS.includes(item.region)) problems.push(`${where}.region: not one of ${REGIONS.join(", ")}`);
  if (given(item, "kg") && !weight(item.kg)) problems.push(`${where}.kg: not a weight from 0 to ${MAX_KG}`);
  for (const [key, high] of [["reps", MAX_REPS], ["goal", MAX_MICRO_SETS], ["warm_ups", MAX_MICRO_SETS]]) {
    if (given(item, key) && !whole(item[key], 0, high)) problems.push(`${where}.${key}: not an integer 0–${high}`);
  }
  if (given(item, "minutes") && !whole(item.minutes, 1, MAX_MICRO_MINUTES)) {
    problems.push(`${where}.minutes: not an integer 1–${MAX_MICRO_MINUTES}`);
  }
  if (given(item, "range")) {
    const span = item.range;
    const ok = Array.isArray(span) && span.length === 2 && span.every((v) => whole(v, 1, MAX_REPS));
    if (!ok || span[0] >= span[1]) problems.push(`${where}.range: not two rising integers`);
  }
  if (Object.hasOwn(item, "speed") && !SPEEDS.includes(item.speed)) problems.push(`${where}.speed: not one of ${SPEEDS.join(", ")}`);
  if (!MICRO_ENDINGS.includes(item.ended)) problems.push(`${where}.ended: not one of ${MICRO_ENDINGS.join(", ")}`);
  if (!Array.isArray(item.sets) || item.sets.length > MAX_MICRO_SETS) {
    problems.push(`${where}.sets: not a list of at most ${MAX_MICRO_SETS}`);
    return;
  }
  item.sets.forEach((found, index) => checkMicroSet(found, `${where}.sets[${index}]`, problems));
}

function checkHead(answers, problems) {
  if (answers.format !== 1) problems.push("format: expected 1");
  if (given(answers, "plan") && !(typeof answers.plan === "string" && answers.plan.length > 0 && answers.plan.length <= MAX_PLAN)) {
    problems.push(`plan: not text of 1 to ${MAX_PLAN} characters`);
  }
}

function checkCommon(answers, problems) {
  if (!MODES.includes(answers.mode)) problems.push(`mode: not one of ${MODES.join(", ")}`);
  if (!whole(answers.rung, 0, 4)) problems.push("rung: not an integer 0–4");
  const parts = Object.hasOwn(answers, "parts") ? answers.parts : [];
  if (!Array.isArray(parts) || parts.length > MAX_PARTS || !parts.every((p) => typeof p === "string" && p.length > 0 && p.length <= MAX_PART)) {
    problems.push(`parts: not a list of at most ${MAX_PARTS} texts of 1 to ${MAX_PART}`);
  }
  if (Object.hasOwn(answers, "steps") && !whole(answers.steps, 0, 50)) problems.push("steps: not an integer 0–50");
  if (Object.hasOwn(answers, "leg") && !["yes", "no"].includes(answers.leg)) problems.push("leg: not yes or no");
  if (given(answers, "started_at") && !(typeof answers.started_at === "string" && UTC.test(answers.started_at))) {
    problems.push("started_at: not an ISO 8601 UTC timestamp");
  }
}

function validateMicro(answers) {
  const problems = [];
  const allowed = ["format", "type", "plan", "mode", "rung", "steps", "parts", "leg", "started_at", "items"];
  unknownKeys(answers, allowed, "answers", problems);
  checkHead(answers, problems);
  checkCommon(answers, problems);
  const items = answers.items;
  if (!Array.isArray(items) || items.length === 0 || items.length > MAX_MICRO_ITEMS) {
    problems.push(`items: not a list of 1 to ${MAX_MICRO_ITEMS}`);
    return problems;
  }
  items.forEach((item, index) => checkMicroItem(item, `items[${index}]`, problems));
  return problems;
}

// Problems with a strength entry's answers; an empty list means valid.
export function validateStrengthAnswers(answers) {
  if (!isObject(answers)) return ["answers is not an object"];
  if (Object.hasOwn(answers, "type")) {
    if (answers.type !== MICRO) return [`type: only ${MICRO} is sent`];
    return validateMicro(answers);
  }
  const problems = [];
  const allowed = ["format", "plan", "session", "mode", "rung", "steps", "parts", "leg", "started_at", "lifts"];
  unknownKeys(answers, allowed, "answers", problems);
  checkHead(answers, problems);
  if (typeof answers.session !== "string" || answers.session.length === 0 || answers.session.length > 8) {
    problems.push("session: not a session name of 1 to 8 characters");
  }
  checkCommon(answers, problems);
  const lifts = answers.lifts;
  if (!Array.isArray(lifts) || lifts.length === 0 || lifts.length > MAX_LIFTS) {
    problems.push(`lifts: not a list of 1 to ${MAX_LIFTS}`);
    return problems;
  }
  lifts.forEach((item, index) => checkLift(item, `lifts[${index}]`, problems));
  return problems;
}
