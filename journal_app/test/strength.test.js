// The phone's strength engine and dose (public/strength.js) against Python's own results on the
// same made-up sessions and days (fixtures written by tests/test_strength_engine.py and
// tests/test_strength_dose.py), and the Strength tab's model. Nothing here is real.
import { afterEach, describe, expect, it, vi } from "vitest";
import { validateStrengthAnswers } from "../src/strength_entry.js";
import {
  cardDefaults,
  cardEntryAnswers,
  entryAnswers,
  forDay,
  mainDue,
  microEntryAnswers,
  microPlan,
  nextSession,
  planSeconds,
  runSession,
  sessionDose,
  tier3Sets,
  unseenSessions,
} from "../public/strength.js";
import doses from "./fixtures/strength_dose.json";
import micro from "./fixtures/strength_micro.json";
import shared from "./fixtures/strength.json";

describe("the phone's engine equals Python's", () => {
  it.each(shared.cases.map((c) => [c.name, c]))("%s", (_name, found) => {
    const session = shared.sessions[found.session];
    for (let n = 0; n <= found.events.length; n++) {
      expect(runSession(session, shared.context, found.events.slice(0, n)).next).toEqual(found.steps[n]);
    }
    expect(runSession(session, shared.context, found.events)).toEqual(found.final);
  });

  it("never changes its inputs", () => {
    const session = structuredClone(shared.sessions.X0);
    const events = shared.cases.find((c) => c.name === "too hard").events;
    runSession(session, shared.context, events);
    expect(session).toEqual(shared.sessions.X0);
  });

  it("gives tier-3 sets by rung as Python", () => {
    expect([0, 1, 2, 3, 4].map((r) => tier3Sets(5, r))).toEqual([5, 5, 4, 2, 1]);
  });

  it("makes entries the Worker accepts, for every case", () => {
    for (const found of shared.cases) {
      const session = shared.sessions[found.session];
      const state = runSession(session, shared.context, found.events);
      const next = { key: session.session, lifts: session.lifts, dose: { ...session.dose, parts: [] } };
      const block = { plan: "made-up" };
      expect(validateStrengthAnswers(entryAnswers(block, next, state, "live", "2026-12-01T17:00:00Z"))).toEqual([]);
    }
  });
});

describe("the phone's dose equals Python's", () => {
  it.each(doses.cases.map((c, i) => [i, c]))("case %i", (_i, found) => {
    const block = doses.blocks[found.facts];
    const dose = sessionDose(block, found.day, found.answers, found.poor_steps, found.poor_part, found.dates);
    expect(dose).toEqual(found.expected);
  });
});

// --- the tab's model -------------------------------------------------------------------------

const X = shared.sessions.X0;

function block(overrides = {}) {
  const lifts = X.lifts.map((lift) => ({ ...lift, session: "X" }));
  const others = ["Y", "Z"].map((key) => ({ session: key, due: "2026-12-03", lifts: [] }));
  return {
    schema: 1,
    mode: "practice",
    made_at: "2026-12-01T07:00:00+01:00",
    plan: "made-up-ref",
    next: "X",
    sessions: [{ session: "X", due: "2026-12-01", lifts: [0, 1, 2] }, ...others],
    lifts,
    letters: [
      { letter: "easy", label: "low", text: "" },
      { letter: "middle", label: "mid", text: "" },
      { letter: "hard", label: "top", text: "" },
    ],
    poor_steps: 1,
    poor_part: "the last 2 sessions each had 2 or more lifts harder than planned: 1",
    recent: ["2026-11-27"],
    seen: ["seen-1"],
    log_until: "2026-11-27T18:00:00Z",
    dose: doses.blocks.build.dose,
    days: [{ date: "2026-12-01", card: true, none: null, base: 1, parts: ["Garmin's phase: build: 1"] }],
    cutoffs: doses.blocks.build.cutoffs,
    context: { ...shared.context },
    texts: { ...doses.blocks.build.texts, not_seen: "Logged on this phone since the PC's last update" },
    ...overrides,
  };
}

const strengthEntry = (id, day, session, submitted) => ({
  id,
  kind: "strength",
  entry_date: day,
  submitted_at_utc: submitted,
  answers: { session },
});

describe("the Strength tab's model", () => {
  it("shows the PC's next session with today's dose and the poor-session step", () => {
    const next = nextSession(block(), "2026-12-01", { recovery: 6, sleep_quality: 3, fatigue: 2, soreness: 2, stress: 2, illness: "none", injury_running: "none", injury_strength: "none" }, []);
    expect(next.key).toBe("X");
    expect(next.dose.steps).toBe(2); // the phase's 1 and the PC's poor-session step
    expect(next.dose.parts.at(-1)).toMatch(/^the last 2 sessions/);
    expect(next.engine.dose).toEqual({ rung: 2, steps: 2 });
  });

  it("moves the rotation on past sessions the PC has not seen, and drops its poor step then", () => {
    const entries = [strengthEntry("new-1", "2026-11-29", "X", "2026-11-29T17:00:00Z")];
    expect(unseenSessions(block(), entries).map((e) => e.id)).toEqual(["new-1"]);
    const next = nextSession(block(), "2026-12-01", null, entries);
    expect(next.key).toBe("Y");
    expect(next.dose.steps).toBe(1);
  });

  it("repeats a session logged since the last publish, with a note, and counts its date", () => {
    const days = ["2026-11-28", "2026-11-29", "2026-11-30"];
    const entries = ["X", "Y", "Z"].map((key, i) => strengthEntry(`n${i}`, days[i], key, `${days[i]}T19:00:00Z`));
    const next = nextSession(block(), "2026-12-01", null, entries);
    expect(next.key).toBe("X");
    expect(next.notes[0]).toMatch(/^Logged on this phone since/);
    expect(next.dose.rung).toBe(4); // the 7-day cap: the floor
  });

  it("ignores entries the PC has seen, and older ones it planned from", () => {
    const entries = [
      strengthEntry("seen-1", "2026-11-27", "X", "2026-11-27T18:00:00Z"),
      strengthEntry("old", "2026-11-20", "Y", "2026-11-20T18:00:00Z"),
      { ...strengthEntry("gone", "2026-11-30", "X", "2026-11-30T18:00:00Z"), deleted_at_utc: "2026-11-30T19:00:00Z" },
    ];
    expect(unseenSessions(block(), entries)).toEqual([]);
  });

  it("never shows another day's card as today's", () => {
    const tomorrow = nextSession(block(), "2026-12-02", null, []);
    expect(tomorrow.dose.parts).toEqual(["Garmin's phase: build: 1", block().poor_part]);
    expect(tomorrow.notes).toContain(doses.blocks.build.texts.no_phase_day);
    const before = nextSession(block(), "2026-11-30", null, []);
    expect(before.dose.none).toBe(true);
  });

  it("uses the PC's re-entry variant on a late day", () => {
    const late = block();
    late.lifts[0] = { ...late.lifts[0], gap_easy_from: "2026-12-05", gap_lighter_from: "2026-12-19", lighter_kg: 77.5, lighter_warmup: [[20, 6]] };
    late.days = [{ date: "2026-12-20", card: true, none: null, base: 0, parts: [] }];
    const next = nextSession(late, "2026-12-20", null, []);
    expect(next.lifts[0].kg).toBe(77.5);
    expect(next.lifts[0].letter).toBe("easy");
    expect(forDay(late.lifts, "2026-12-01")[0].kg).toBe(80);
  });

  it("keeps a session across a reload: the same events give the same state", () => {
    const events = shared.cases.find((c) => c.name === "tier 2 middle").events;
    const stored = JSON.parse(JSON.stringify({ events: events.slice(0, 7) }));
    const resumed = runSession(X, shared.context, [...stored.events, ...events.slice(7)]);
    expect(resumed).toEqual(runSession(X, shared.context, events));
  });

  it("builds the card's log form as planned, and its entry passes the Worker's checks", () => {
    const next = nextSession(block(), "2026-12-01", null, []);
    const form = cardDefaults(block(), next, "no");
    expect(form.map((f) => f.sets.length)).toEqual([1 + 4, 1 + 5, 1]); // rung 2: goals, tier 3 one fewer
    expect(form[0].sets[0]).toEqual({ kind: "rm", kg: 80, reps: 4, letter: "middle" });
    const answers = cardEntryAnswers(block(), next, "no", form);
    expect(answers.mode).toBe("card");
    expect(validateStrengthAnswers(answers)).toEqual([]);
    const legs = cardDefaults(block(), next, "yes");
    expect(legs[0].rung).toBe(4);
    expect(legs[0].sets).toEqual([{ kind: "follow", kg: 80, reps: 1, letter: "easy" }]);
  });

  it("marks follow-ups past the cap as extra in the card's entry", () => {
    const next = nextSession(block(), "2026-12-01", null, []);
    const form = cardDefaults(block(), next, "no");
    form[0].sets.push(...Array.from({ length: 3 }, () => ({ kind: "follow", kg: 80, reps: 1, letter: "easy" })));
    const lifts = cardEntryAnswers(block(), next, "no", form).lifts;
    expect(lifts[0].sets.filter((s) => s.kind === "extra")).toHaveLength(3);
  });
});

describe("without a network", () => {
  afterEach(() => vi.unstubAllGlobals());

  it("runs a whole session from the snapshot alone, with every request failing", () => {
    vi.stubGlobal("fetch", () => {
      throw new Error("offline");
    });
    const next = nextSession(block(), "2026-12-01", null, []);
    const events = shared.cases.find((c) => c.name === "tier 3").events;
    const state = runSession(next.engine, shared.context, events);
    expect(state.next).toEqual({ type: "done" });
    expect(validateStrengthAnswers(entryAnswers(block(), next, state, "live", null))).toEqual([]);
  });
});

// --- office micro-sessions (D109): the same made-up week as tests/test_strength_micro.py ------

describe("the phone's micro-sessions equal Python's", () => {
  const blockOf = (name) => ({ ...micro.block, micro: micro.micro[name] });
  const planOf = (found) =>
    microPlan(blockOf(found.block), found.day, micro.check_ins[found.check], found.leg, micro.entries[found.entries]);

  it.each(micro.cases.map((c, i) => [i, c]))("plan %i", (_i, found) => {
    expect(planOf(found)).toEqual(found.expected);
  });

  it.each(micro.entry_cases.map((c, i) => [i, c]))("entry %i", (_i, found) => {
    const c = micro.cases[found.case];
    const answers = microEntryAnswers(blockOf(c.block), c.expected, found.leg, found.started_at, found.form, found.time_up);
    expect(answers).toEqual(found.expected);
    expect(validateStrengthAnswers(answers)).toEqual([]);
  });

  it("never plans past the budget, and every set at the easy letter", () => {
    for (const found of micro.cases) {
      const plan = planOf(found);
      if (plan.none) continue;
      const timing = micro.micro[found.block].timing;
      expect(planSeconds(plan.items, timing)).toBe(plan.seconds);
      expect(plan.seconds).toBeLessThanOrEqual(timing.budget_s);
      const done = microEntryAnswers(blockOf(found.block), plan, found.leg, null);
      for (const item of done.items) expect(item.sets.every((x) => x.letter === "easy")).toBe(true);
    }
  });

  it("keeps micro-sessions out of the main rotation and its dose", () => {
    const block = blockOf("two");
    const entries = micro.entries.both;
    expect(unseenSessions(block, entries).map((e) => e.answers.type)).toEqual([undefined]);
    expect(unseenSessions(block, micro.entries.micro)).toEqual([]);
    expect(nextSession(block, "2026-11-30", null, micro.entries.micro).key).toBe(block.next);
    expect(mainDue(block, "2026-11-30", micro.entries.micro)).toBe(block.next);
  });

  it("never changes its inputs", () => {
    const block = blockOf("two");
    const before = structuredClone([block, micro.entries.both]);
    microPlan(block, "2026-12-01", micro.check_ins.normal, null, micro.entries.both);
    expect([block, micro.entries.both]).toEqual(before);
  });

  it("asks for a weight under Edit for a moved lift never weighed, as Python does", () => {
    const block = blockOf("two");
    block.micro_items = block.micro_items.map((x) => (x.item === "Lift Three" ? { ...x, kg: null } : x));
    const plan = microPlan(block, "2026-11-30", micro.check_ins.normal, "no", []);
    const found = plan.items.find((x) => x.item === "Lift Three");
    expect(found.kg).toBe(null);
    expect(found.notes.at(-1)).toBe(block.micro.texts.no_kg);
    const weighed = plan.items.filter((x) => x.kg !== null);
    expect(weighed.length).toBeGreaterThan(0);
    for (const x of weighed) expect(x.notes).not.toContain(block.micro.texts.no_kg);
  });
});
