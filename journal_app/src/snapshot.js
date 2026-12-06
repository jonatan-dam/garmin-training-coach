// Size and shape limits for the phone snapshot (M8b, D52). The PC checks the same limits before
// sending (src/coach/phone/snapshot.py), and a pytest test keeps the numbers equal. The PC also
// holds the full list of allowed keys; here the top level is checked, and every level is bounded
// in depth, list length and text length, so nothing large or unexpected is stored.

export const SCHEMA = 1;
export const MAX_BYTES = 65_536;
export const MAX_DEPTH = 6;
export const MAX_ITEMS = 100;
export const MAX_STRING = 500;

const KINDS = {
  schema: "number",
  today: "date",
  published_at: "time",
  garmin_fetched_at: "time-or-null",
  problems: "array",
  sources: "array",
  night: "object-or-null",
  whole_day: "object-or-null",
  unfinished: "object",
  context: "array",
  window: "object",
  sessions: "array",
  days: "array",
  footer: "string",
  // The referee's cards for today and tomorrow (M9, D63): optional, so the PC can leave them out
  // while the referee is off.
  cards: "array",
  // The strength planner's plans (M15, D102): optional, left out while `[strength] mode` is off.
  strength: "object",
};
const REQUIRED = ["schema", "today", "published_at"];
const DATE = /^\d{4}-\d{2}-\d{2}$/;

const isObject = (value) => value !== null && typeof value === "object" && !Array.isArray(value);

function kindProblem(key, value, kind) {
  const ok = {
    number: () => typeof value === "number",
    string: () => typeof value === "string",
    date: () => typeof value === "string" && DATE.test(value),
    time: () => typeof value === "string" && !Number.isNaN(Date.parse(value)),
    "time-or-null": () => value === null || (typeof value === "string" && !Number.isNaN(Date.parse(value))),
    array: () => Array.isArray(value),
    object: () => isObject(value),
    "object-or-null": () => value === null || isObject(value),
  }[kind]();
  return ok ? null : `${key}: expected ${kind}`;
}

function limitProblem(value, depth) {
  if (typeof value === "string") {
    return value.length > MAX_STRING ? `a text longer than ${MAX_STRING} characters` : null;
  }
  if (value === null || typeof value !== "object") return null;
  if (depth > MAX_DEPTH) return `nested deeper than ${MAX_DEPTH}`;
  if (Array.isArray(value) && value.length > MAX_ITEMS) return `a list longer than ${MAX_ITEMS}`;
  for (const item of Array.isArray(value) ? value : Object.values(value)) {
    const problem = limitProblem(item, depth + 1);
    if (problem) return problem;
  }
  return null;
}

// Problems with a parsed snapshot: key names and limits only, never its values.
export function validateSnapshot(body) {
  if (!isObject(body)) return ["not a JSON object"];
  const problems = [];
  // Own keys only: `in` would also accept inherited names such as `constructor` (security
  // review, 2026-11-06), which made the check throw instead of refusing the body.
  for (const key of Object.keys(body)) {
    if (!Object.hasOwn(KINDS, key)) problems.push(`unknown key '${key.slice(0, 40)}'`);
  }
  for (const key of REQUIRED) {
    if (!Object.hasOwn(body, key)) problems.push(`${key}: required`);
  }
  if (problems.length) return problems;
  for (const [key, value] of Object.entries(body)) {
    const problem = kindProblem(key, value, KINDS[key]);
    if (problem) problems.push(problem);
  }
  if (body.schema !== SCHEMA) problems.push(`schema: expected ${SCHEMA}`);
  const limit = limitProblem(body, 1);
  if (limit) problems.push(limit);
  return problems;
}
