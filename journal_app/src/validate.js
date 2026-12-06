// Entry validation. Answer rules mirror src/coach/journal/questions.py.
//
// An entry is checked against the form of its own questions_version: a field added later
// (`since_version`) is neither required in nor allowed by an older entry. So an entry queued on
// the phone before a new question was deployed is still accepted afterwards. A strength session
// (M15) is a log of sets with its own checks (strength_entry.js).

import { validateStrengthAnswers } from "./strength_entry.js";

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const ISO_UTC = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,3})?Z$/;
const DAY_MS = 86_400_000;
export const MAX_BACKDATE_DAYS = 60;
const MAX_CLOCK_SKEW_MS = 10 * 60_000;

export function validateAnswers(questions, kind, answers, version = questions.version) {
  const form = questions.forms[kind];
  if (!form) return [`unknown kind '${kind}'`];
  if (typeof answers !== "object" || answers === null || Array.isArray(answers)) {
    return ["answers is not an object"];
  }
  const fields = form.fields.filter((f) => (f.since_version ?? 1) <= version);
  const spec = new Map(fields.map((f) => [f.id, f]));
  const problems = Object.keys(answers)
    .filter((key) => !spec.has(key))
    .sort()
    .map((key) => `unknown field '${key}'`);
  for (const [id, field] of spec) {
    const value = answers[id];
    if (value === undefined || value === null || value === "") {
      if (field.required) problems.push(`${id}: required`);
      continue;
    }
    if (field.type === "scale") {
      if (!Number.isInteger(value) || value < field.min || value > field.max) {
        problems.push(`${id}: not an integer ${field.min}–${field.max}`);
      }
    } else if (field.type === "choice") {
      if (!field.options.some((o) => o.code === value)) {
        problems.push(`${id}: not one of the options`);
      }
    } else if (field.type === "text") {
      if (typeof value !== "string" || value.length > field.max_length) {
        problems.push(`${id}: not text of at most ${field.max_length} characters`);
      }
    }
  }
  return problems;
}

function isRealDate(text) {
  if (!ISO_DATE.test(text)) return false;
  return new Date(`${text}T00:00:00Z`).toISOString().slice(0, 10) === text;
}

// Returns { problems, entry } where entry holds only the stored fields, with empty answers dropped.
export function validateEntry(questions, body, now) {
  const problems = [];
  if (typeof body !== "object" || body === null) return { problems: ["body is not an object"] };
  const { id, kind, entry_date, submitted_at_utc, utc_offset_min, questions_version, answers } =
    body;

  if (typeof id !== "string" || !UUID.test(id)) problems.push("id: not a lowercase UUID");
  const knownVersion =
    Number.isInteger(questions_version) && questions_version >= 1 && questions_version <= questions.version;
  if (!knownVersion) {
    problems.push(`questions_version: expected an integer from 1 to ${questions.version}`);
  }
  if (!Number.isInteger(utc_offset_min) || Math.abs(utc_offset_min) > 14 * 60) {
    problems.push("utc_offset_min: not an integer within ±840");
  }
  const submitted = typeof submitted_at_utc === "string" && ISO_UTC.test(submitted_at_utc)
    ? Date.parse(submitted_at_utc)
    : NaN;
  if (Number.isNaN(submitted)) {
    problems.push("submitted_at_utc: not an ISO 8601 UTC timestamp");
  } else if (submitted > now + MAX_CLOCK_SKEW_MS) {
    problems.push("submitted_at_utc: in the future");
  } else if (submitted < now - MAX_BACKDATE_DAYS * DAY_MS) {
    problems.push(`submitted_at_utc: more than ${MAX_BACKDATE_DAYS} days ago`);
  }
  if (typeof entry_date !== "string" || !isRealDate(entry_date)) {
    problems.push("entry_date: not a YYYY-MM-DD date");
  } else if (!Number.isNaN(submitted) && Number.isInteger(utc_offset_min)) {
    const localToday = new Date(submitted + utc_offset_min * 60_000).toISOString().slice(0, 10);
    const earliest = new Date(Date.parse(`${localToday}T00:00:00Z`) - MAX_BACKDATE_DAYS * DAY_MS)
      .toISOString()
      .slice(0, 10);
    if (entry_date > localToday) problems.push("entry_date: after the submission date");
    if (entry_date < earliest) {
      problems.push(`entry_date: more than ${MAX_BACKDATE_DAYS} days before submission`);
    }
  }
  if (kind === "strength") problems.push(...validateStrengthAnswers(answers));
  else if (knownVersion) problems.push(...validateAnswers(questions, kind, answers, questions_version));
  if (problems.length) return { problems };

  const kept = Object.fromEntries(
    Object.entries(answers).filter(([, v]) => v !== null && v !== ""),
  );
  return {
    problems,
    entry: {
      id,
      kind,
      entry_date,
      submitted_at_utc,
      utc_offset_min,
      questions_version,
      answers: kept,
    },
  };
}
