// The Today tab's wording (public/today.js), on the snapshot pytest builds from the made-up
// athlete (fixtures/snapshot.json, written by tests/test_phone_snapshot.py). Nothing is real.
// The PC made it on Wed 4 Nov at 07:12 (+01:00). The page words that moment in the phone's own
// time zone, so the expected clock time (AT) is worked out the same way here.
import { describe, expect, it } from "vitest";
import questions from "../../src/coach/journal/questions.json";
import { TEXT, modelTexts, todayModel } from "../public/today.js";
import fixture from "./fixtures/snapshot.json";

// The same check as M7's report test (tests/test_recovery.py), on everything the tab shows.
const CAUSAL =
  /\b(because|cause[ds]?|due to|led to|leads to|result(ed)? (of|in)|explain\w*|reason|overtrain\w*|depress\w*|anxi\w*|diagnos\w*)\b/i;

const CHECK_IN = {
  kind: "morning",
  entry_date: "2026-11-04",
  submitted_at_utc: "2026-11-04T06:00:00.000Z",
  answers: {
    recovery: 4,
    sleep_quality: 3,
    fatigue: 3,
    soreness: 2,
    stress: 3,
    illness: "above_neck",
    injury_running: "none",
    injury_strength: "niggle",
    saw_garmin_first: "no",
  },
};

const model = (phoneToday, now, options = {}) =>
  todayModel({ snapshot: fixture, phoneToday, now: new Date(now), questions, ...options });
const titles = (m) => m.cards.map((card) => card.title);
const card = (m, title) => m.cards.find((c) => c.title === title);
const subs = (c) => c.rows.map((row) => row.sub).filter(Boolean);

const published = new Date(fixture.published_at);
const pad = (number) => String(number).padStart(2, "0");
const AT = `${pad(published.getHours())}:${pad(published.getMinutes())}`;

const MORNING = ["2026-11-04", "2026-11-04T06:20:00Z"];
const NEXT_MORNING = ["2026-11-05", "2026-11-05T06:30:00Z"];

describe("check-in first (D48)", () => {
  it("hides today's watch scores until the check-in, and keeps training totals", () => {
    const m = model(...MORNING);
    expect(m.gate.title).toBe("Check-in first");
    expect(m.gate.actions.map((a) => a.label)).toEqual(["Go to check-in", "Show anyway"]);
    expect(titles(m)).toEqual([
      "Today so far",
      "Yesterday's sessions",
      "Last 7 full days, against your 28-day weekly average",
    ]);
    const shown = subs(card(m, "Today so far"));
    expect(shown.filter((sub) => !sub.startsWith("Session RPE"))).toEqual([]); // no scores either
    expect(m.days.items.map((item) => item.title)).not.toContain("Wed 4 Nov (today)");
    expect(m.days.items[0].title).toBe("Tue 3 Nov (yesterday)");
  });

  it("shows everything once today's check-in exists", () => {
    const m = model(...MORNING, { checkIn: CHECK_IN });
    expect(m.gate).toBeNull();
    expect(titles(m)).toEqual([
      "Today so far",
      "Last night, from the watch",
      "Yesterday, whole day",
      "Your check-in",
      "Also present on Wed 4 Nov, Sleep flagged",
      "Yesterday's sessions",
      "Last 7 full days, against your 28-day weekly average",
    ]);
    expect(m.days.items[0].title).toBe("Wed 4 Nov (today)");
  });

  it("shows everything after Show anyway, without a check-in card", () => {
    const m = model(...MORNING, { shownAnyway: true });
    expect(m.gate).toBeNull();
    expect(titles(m)).toContain("Last night, from the watch");
    expect(titles(m)).not.toContain("Your check-in");
  });

  it("does not ask for the check-in when the snapshot holds nothing from today", () => {
    expect(model(...NEXT_MORNING).gate).toBeNull();
  });
});

describe("the morning view", () => {
  const m = model(...MORNING, { checkIn: CHECK_IN });

  it("puts last night's scores with their usual and wording", () => {
    const night = card(m, "Last night, from the watch");
    const sleep = night.rows.find((row) => row.label === "Sleep");
    expect(sleep.value).toBe("6h27");
    expect(sleep.aside).toMatch(/^usual \d+h\d\d$/);
    expect(sleep.sub).toBe("shorter than usual · notable (1.6)");
    expect(night.lines).toContain(TEXT.hrvStatus("BALANCED"));
  });

  it("shows today's whole-day values as day not finished", () => {
    const today = card(m, "Today so far");
    const unfinished = today.rows.filter((row) => row.sub === "day not finished, no score yet");
    expect(unfinished.map((row) => row.label)).toEqual(["Resting HR", "Stress", "Body Battery"]);
    expect(today.rows[0].label).toBe("Run");
    expect(today.rows[0].value).toMatch(/· TRIMP \d+$/);
  });

  it("puts a session's RPE on a line under it, and nothing when none was logged", () => {
    const withRpe = structuredClone(fixture);
    withRpe.sessions[0].sessions[0].session_rpe = 6;
    withRpe.sessions[1].sessions[0].session_rpe = null;
    const m2 = todayModel({ snapshot: withRpe, phoneToday: "2026-11-04", now: new Date("2026-11-04T06:20:00Z"), checkIn: CHECK_IN });
    expect(card(m2, "Today so far").rows[0].sub).toBe("Session RPE 6 / 10");
    expect(card(m2, "Yesterday's sessions").rows[0].sub).toBeNull();
    // Before the check-in too: it is your own rating, not a watch score.
    const gated = todayModel({ snapshot: withRpe, phoneToday: "2026-11-04", now: new Date("2026-11-04T06:20:00Z") });
    expect(gated.gate).not.toBeNull();
    expect(card(gated, "Today so far").rows[0].sub).toBe("Session RPE 6 / 10");
  });

  it("shows the check-in from this phone, with its option texts", () => {
    const rows = card(m, "Your check-in").rows;
    expect(rows[0]).toEqual({ label: "Recovery", value: "4 / 10" });
    expect(rows.at(-1).value).toBe(
      "illness: Mild, above the neck only (runny nose, sore throat); strength: Niggle, can train normally",
    );
  });

  it("shows what was present with both rates", () => {
    const context = card(m, "Also present on Wed 4 Nov, Sleep flagged");
    expect(context.rows[0]).toMatchObject({ value: "on short-sleep days (n=24)", aside: "on other days", header: true });
    expect(context.rows[1]).toEqual({ label: "hard day before", value: "42%", aside: "20%" });
  });

  it("dates the data and the update", () => {
    expect(m.header).toBe(`Wed 4 Nov · updated today ${AT}`);
    expect(m.banner).toBeNull();
    expect(m.dataLine).toBe("Data up to: Garmin today · Workouts 26 Oct (9 days ago)");
    expect(card(m, "Last 7 full days, against your 28-day weekly average").lines).toEqual([
      "Workouts exported up to 26 Oct (9 days ago).",
    ]);
    expect(m.footer).toBe(fixture.footer);
  });
});

describe("old data is never called today", () => {
  const m = model(...NEXT_MORNING);

  it("says when the last update was and that last night is not in", () => {
    expect(m.header).toBe(`Thu 5 Nov · updated yesterday ${AT}`);
    expect(m.banner).toContain(`Last update: Wed 4 Nov at ${AT}, 24 hours ago.`);
    expect(m.banner).toContain(TEXT.checkInSaved);
    expect(m.banner).not.toContain(TEXT.nightNotIn); // said once, on the night's card
  });

  it("words every block by its own date", () => {
    expect(titles(m)).toEqual([
      "The night before Wed 4 Nov (yesterday), from the watch",
      "Tue 3 Nov, whole day (2 days ago)",
      "Also present on Wed 4 Nov, Sleep flagged",
      "Yesterday's sessions",
      "7 days up to Tue 3 Nov (2 days ago), against the 28-day weekly average",
    ]);
    expect(card(m, titles(m)[0]).lines[0]).toBe(TEXT.nightNotIn);
    expect(m.days.items[0].title).toBe("Wed 4 Nov (yesterday)");
  });

  it("never shows last night, today or an unfinished day as current", () => {
    const texts = modelTexts(m).join("\n");
    expect(texts).not.toContain("Last night, from the watch");
    expect(texts).not.toContain("Today so far");
    expect(texts).not.toContain("day not finished, no score yet");
  });

  it("says how old an update from days ago is", () => {
    const later = model("2026-11-07", "2026-11-07T09:00:00Z");
    expect(later.header).toBe(`Sat 7 Nov · updated Wed 4 Nov ${AT}`);
    expect(later.banner).toContain("3 days ago");
    expect(titles(later)).not.toContain("Yesterday's sessions");
    expect(titles(later)[0]).toBe("The night before Wed 4 Nov (3 days ago), from the watch");
  });

  it("adds the age to an update from earlier the same day", () => {
    expect(model("2026-11-04", "2026-11-04T12:00:00Z", { checkIn: CHECK_IN }).header).toBe(
      `Wed 4 Nov · updated today ${AT} (6 hours ago)`,
    );
  });
});

describe("empty and unusual states", () => {
  it("explains a missing snapshot, and still shows this phone's check-in", () => {
    const empty = todayModel({ snapshot: null, phoneToday: "2026-11-04", now: new Date() });
    expect(empty.empty).toBe(TEXT.noSnapshot);
    expect(empty.cards).toEqual([]);
    const withCheckIn = todayModel({ snapshot: null, phoneToday: "2026-11-04", now: new Date(), checkIn: CHECK_IN, questions });
    expect(titles(withCheckIn)).toEqual(["Your check-in"]);
  });

  it("refuses a snapshot format it does not know", () => {
    const m = todayModel({ snapshot: { ...fixture, schema: 2 }, phoneToday: "2026-11-04", now: new Date() });
    expect(m.empty).toBe(TEXT.otherSchema);
    expect(m.cards).toEqual([]);
  });

  it("leaves out context with nothing present, as the PC's page does", () => {
    const quiet = { ...fixture, context: [{ ...fixture.context[0], rates: [], logged: [] }] };
    const m = todayModel({ snapshot: quiet, phoneToday: "2026-11-04", now: new Date("2026-11-04T06:20:00Z"), checkIn: CHECK_IN });
    expect(titles(m).some((title) => title.startsWith("Also present"))).toBe(false);
    const logged = { ...fixture, context: [{ ...fixture.context[0], rates: [], logged: ["illness logged"] }] };
    const shown = todayModel({ snapshot: logged, phoneToday: "2026-11-04", now: new Date("2026-11-04T06:20:00Z"), checkIn: CHECK_IN });
    expect(card(shown, "Also present on Wed 4 Nov, Sleep flagged").lines).toEqual(["illness logged"]);
  });

  it("shows the PC's problems as they came", () => {
    const problem = "The PC could not fetch from Garmin at its last check: network error (ConnectError).";
    const m = todayModel({ snapshot: { ...fixture, problems: [problem] }, phoneToday: "2026-11-04", now: new Date("2026-11-04T06:20:00Z"), checkIn: CHECK_IN });
    expect(m.notices).toEqual([problem]);
  });

  it("shows a night and day without data plainly", () => {
    const bare = { ...fixture, night: null, whole_day: null, context: [], sessions: [], days: [], window: { end: "2026-11-03", items: [] } };
    const m = todayModel({ snapshot: bare, phoneToday: "2026-11-04", now: new Date("2026-11-04T06:20:00Z"), checkIn: CHECK_IN });
    expect(card(m, "Last night, from the watch").lines).toEqual(["No sleep or HRV yet."]);
    expect(card(m, "Yesterday, whole day").lines).toEqual(["No resting HR or stress yet."]);
    expect(card(m, "Last 7 full days, against your 28-day weekly average").lines).toEqual(["No training data yet."]);
    expect(m.days).toBeNull();
  });
});

describe("the referee's card (M9)", () => {
  const NEXT_CHECK_IN = { ...CHECK_IN, entry_date: "2026-11-05", answers: { ...CHECK_IN.answers, illness: "none", fatigue: 4, stress: 5 } };

  it("waits for the check-in, with a way to it", () => {
    const m = model(...MORNING);
    expect(m.referee.title).toBe("Referee, Wed 4 Nov");
    expect(m.referee.waiting).toBe(true);
    expect(m.referee.sections).toEqual([]);
    expect(m.referee.lines).toEqual([TEXT.refereeAfterCheckIn]);
    expect(m.referee.checkInButton).toBe(false); // the check-in-first box has it already
    const noGate = model(...NEXT_MORNING); // nothing from today in the snapshot: no box
    expect(noGate.gate).toBeNull();
    expect(noGate.referee.waiting).toBe(true);
    expect(noGate.referee.checkInButton).toBe(true);
  });

  it("resolves today's card with this phone's check-in", () => {
    const m = model(...MORNING, { checkIn: CHECK_IN });
    expect(m.referee.waiting).toBe(false);
    expect(m.referee.sections.map((s) => s.label)).toEqual(["Running", "Climbing", "Strength"]);
    expect(m.referee.resolved.running.outcome).toBe("easy_illness"); // illness above the neck
    expect(m.referee.sections[0].text).toContain("your check-in: illness above the neck");
    expect(m.referee.sections[2].lines.join("\n")).toContain("illness above the neck: 1");
    expect(m.referee.sections[2].lines.at(-1)).toMatch(/^Leg exercises: 1 set/);
    expect(m.referee.lines.at(-1)).toBe(`Made by the PC today ${AT}.`);
    expect(m.referee.footer).toEqual(fixture.cards[0].footer);
  });

  it("uses tomorrow's card the next morning, made the evening before", () => {
    const m = model(...NEXT_MORNING, { checkIn: NEXT_CHECK_IN });
    expect(m.referee.title).toBe("Referee, Thu 5 Nov");
    expect(m.referee.resolved.date).toBe("2026-11-05");
    expect(m.referee.resolved.running.outcome).toBe("easy_answers"); // fatigue 4, life stress 5
    expect(m.referee.sections[0].text).toContain("fatigue 4, life stress 5");
    expect(m.referee.lines.at(-1)).toBe(`Made by the PC yesterday ${AT}.`);
  });

  it("never shows a card for another date as today's", () => {
    const later = model("2026-11-07", "2026-11-07T09:00:00Z", { checkIn: { ...CHECK_IN, entry_date: "2026-11-07" } });
    expect(later.referee.sections).toEqual([]);
    expect(later.referee.lines).toEqual([TEXT.refereeNoCard]);
    const texts = modelTexts(later).join("\n");
    expect(texts).not.toContain("Garmin's suggestion");
    expect(texts).not.toContain("MacroFactor plans");
  });

  it("shows the card without a check-in after Show anyway, and says it cannot see illness", () => {
    const m = model(...MORNING, { shownAnyway: true });
    expect(m.referee.resolved.running.outcome).toBe("no_check_in");
    expect(m.referee.sections[0].text).toContain("cannot see illness or injury");
  });

  it("is absent while the PC does not make cards", () => {
    const { cards: _cards, ...withoutCards } = fixture;
    const m = todayModel({ snapshot: withoutCards, phoneToday: "2026-11-04", now: new Date("2026-11-04T06:20:00Z"), checkIn: CHECK_IN });
    expect(m.referee).toBeNull();
  });

  it("shows the new check-in question's answer", () => {
    const answered = { ...CHECK_IN, answers: { ...CHECK_IN.answers, yesterday_training: "too_much" } };
    const rows = card(model(...MORNING, { checkIn: answered }), "Your check-in").rows;
    expect(rows.at(-1)).toEqual({ label: "Yesterday's training", value: "Too much" });
  });

  it("leaves Today unchanged by 'compared with the card' (M12: only the footer changes)", () => {
    const felt = { ...CHECK_IN.answers, yesterday_training: "too_much" };
    const without = model(...MORNING, { checkIn: { ...CHECK_IN, answers: felt } });
    const withIt = model(...MORNING, {
      checkIn: { ...CHECK_IN, answers: { ...felt, yesterday_vs_card: "less" } },
    });
    expect(withIt).toEqual(without);
  });
});

describe("wording", () => {
  const scenarios = [
    model(...MORNING),
    model(...MORNING, { checkIn: CHECK_IN }),
    model(...MORNING, { shownAnyway: true }),
    model(...NEXT_MORNING),
    model("2026-11-07", "2026-11-07T09:00:00Z"),
    todayModel({ snapshot: null, phoneToday: "2026-11-04", now: new Date() }),
  ];

  it("never calls the person tired, fatigued or recovered on the referee's card", () => {
    for (const m of scenarios) {
      if (!m.referee) continue;
      for (const text of [...m.referee.lines, ...m.referee.sections.flatMap((s) => [s.text, ...s.lines])]) {
        expect(text).not.toMatch(/\b(tired\w*|fatigued|recovered|unrecovered|exhausted)\b/i);
      }
    }
  });

  it("has no causal wording anywhere but the footer", () => {
    for (const m of scenarios) {
      for (const text of modelTexts(m)) expect(text).not.toMatch(CAUSAL);
    }
    for (const text of Object.values(TEXT)) {
      if (typeof text === "string") expect(text).not.toMatch(CAUSAL);
    }
  });

  it("gives no level for Body Battery and no overall score", () => {
    const m = model(...MORNING, { checkIn: CHECK_IN });
    const texts = modelTexts(m).join("\n").toLowerCase();
    expect(texts).not.toMatch(/readiness|overall|total recovery/);
    for (const item of m.days.items) expect(item.lines[0]).not.toMatch(/Body Battery \d+ (notable|large)/);
  });
});
