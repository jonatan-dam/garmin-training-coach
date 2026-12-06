// The referee's card on the phone (M9, D63). The PC sends a plan for today and for tomorrow;
// this file resolves the plan with the phone's own check-in, exactly as Python's `resolve`
// (src/coach/recommend/card.py), so the card is right as soon as you have checked in, with the PC
// off. From rules version 3 (M15, D106) the strength line is the strength planner's session and
// rung. Counting the answers past the cut-offs the PC sends, and the rung their steps reach, is
// the only logic here (D54 amended); every text and number comes from the PC. A shared fixture written by pytest
// (test/fixtures/referee.json) keeps the two equal. No DOM: the tests run it directly.

// The running outcomes, most restrictive first (the same list as card.py's OUTCOMES).
export const OUTCOMES = [
  "no_training",
  "no_running",
  "easy_illness",
  "easy_injury",
  "easy_week",
  "easy_answers",
  "no_check_in",
  "one_answer",
  "as_is",
];
const SUGGEST_HILLS = new Set(["no_check_in", "one_answer", "as_is"]);
const ANSWER_KEYS = [
  "recovery",
  "sleep_quality",
  "fatigue",
  "soreness",
  "stress",
  "illness",
  "injury_running",
  "injury_strength",
  "yesterday_training",
];

// The phone's own words in a prepared line: `{answers}` and `{steps}`.
export function fill(template, values) {
  let text = template;
  for (const [name, value] of Object.entries(values)) text = text.replaceAll(`{${name}}`, value);
  return text;
}

// Only the answers the referee reads (never notes or pain location).
export function checkInAnswers(answers) {
  if (answers === null || answers === undefined) return null;
  const found = {};
  for (const key of ANSWER_KEYS) {
    if (answers[key] !== undefined && answers[key] !== null) found[key] = answers[key];
  }
  return found;
}

function isPast(cutoff, value) {
  if (!Number.isInteger(value)) return false;
  return (cutoff.low !== null && value <= cutoff.low) || (cutoff.high !== null && value >= cutoff.high);
}

// The scale answers past their cut-offs, named as on the card: "fatigue 4".
export function scalesPast(answers, cutoffs) {
  if (!answers) return [];
  return cutoffs.filter((c) => isPast(c, answers[c.answer])).map((c) => `${c.label} ${answers[c.answer]}`);
}

export function runningOutcome(plan, answers, past) {
  const illness = answers ? answers.illness : undefined;
  const injury = answers ? answers.injury_running : undefined;
  if (illness === "below_neck_or_fever") return "no_training";
  if (injury === "prevents") return "no_running";
  if (illness === "above_neck") return "easy_illness";
  if (injury === "limits") return "easy_injury";
  if (plan.running.week_easy) return "easy_week";
  if (answers === null) return "no_check_in";
  if (past >= plan.running.easy_answers) return "easy_answers";
  if (past >= 1) return "one_answer";
  return "as_is";
}

const lineFor = (lines, outcome) => lines.find((line) => line.outcome === outcome).text;

// No strength training today; from rules version 3 the result also says there is no rung.
function noStrength(text, planner) {
  const found = { none: true, steps: null, text, parts: [], leg_rule: null };
  return planner ? { ...found, rung: null } : found;
}

// The rung of the planner's session from M9's steps (rules version 3, M15 D106), as Python's
// card.planner_rung and the Strength tab's dose: the planner's own step, where each rung starts,
// and the floor the PC found for a session too soon. Adds the planner's reasons to `parts`.
export function plannerRung(planner, steps, parts) {
  let total = steps + planner.poor_steps;
  if (planner.poor_steps && planner.poor_part) parts.push(planner.poor_part);
  let rung = planner.rung_starts.filter((start) => total >= start).length;
  if (planner.floor_part) {
    rung = 4;
    parts.push(planner.floor_part);
  }
  return [total, Math.min(rung, 4)];
}

// The office micro-session's line (rules version 4, D109) from M9's steps alone, as Python's
// card.micro_line: no poor-session step and no floor (D104 ignores micro-sessions); mobility
// only at rung 3 or more, or with an illness or injury answer. None off its days.
export function microLine(planner, steps, answers) {
  const lines = planner.micro;
  if (!lines || !lines.length) return null;
  const rung = planner.rung_starts.filter((start) => steps >= start).length;
  const found = answers || {};
  const flagged = rung >= 3 || found.illness === "above_neck" || found.injury_strength === "limits";
  return flagged ? lines[1] : lines[0];
}

function strengthFor(plan, answers, past) {
  const strength = plan.strength;
  const planner = strength.planner ?? null;
  if (strength.none) return noStrength(strength.none, planner);
  const illness = answers ? answers.illness : undefined;
  const injury = answers ? answers.injury_strength : undefined;
  for (const [outcome, found] of [
    ["illness", illness === "below_neck_or_fever"],
    ["injury", injury === "prevents"],
  ]) {
    if (found) return noStrength(lineFor(strength.none_lines, outcome), planner);
  }
  const names = [...past];
  let steps = past.length * strength.answer;
  if (illness === "above_neck") {
    names.push(strength.illness_label);
    steps += strength.illness;
  }
  const parts = [...strength.parts];
  if (names.length) parts.push(fill(strength.check_in_part, { answers: names.join(", "), steps: String(steps) }));
  if (injury === "limits") {
    parts.push(strength.injury_part);
    steps += strength.injury;
  }
  const total = strength.base + steps;
  if (planner) {
    const micro = microLine(planner, total, answers);
    const [all, rung] = plannerRung(planner, total, parts);
    const found = { none: false, steps: all, rung, text: planner.lines[rung], parts, leg_rule: strength.leg_rule };
    return micro ? { ...found, micro } : found;
  }
  const text = fill(strength.levels[Math.min(total, strength.levels.length - 1)], { steps: String(total) });
  return { none: false, steps: total, text, parts, leg_rule: strength.leg_rule };
}

// The strength part alone: M9's steps with the day's check-in, as card.strength_steps. The
// strength planner (M15, D100; strength.js) turns these steps into a rung of its own session.
export function strengthSteps(plan, rawAnswers) {
  const answers = checkInAnswers(rawAnswers);
  return strengthFor(plan, answers, scalesPast(answers, plan.cutoffs));
}

// The card as shown, given the day's check-in answers (null: no check-in).
export function resolveCard(plan, rawAnswers) {
  const answers = checkInAnswers(rawAnswers);
  const past = scalesPast(answers, plan.cutoffs);
  const outcome = runningOutcome(plan, answers, past.length);
  return {
    date: plan.date,
    check_in: answers !== null,
    running: {
      outcome,
      text: fill(lineFor(plan.running.lines, outcome), { answers: past.join(", ") }),
      heads_up: plan.running.heads_up,
    },
    climbing: plan.climbing[SUGGEST_HILLS.has(outcome) ? "text" : "quiet"],
    strength: strengthFor(plan, answers, past),
    info: [...plan.info],
    footer: [...plan.footer],
  };
}
