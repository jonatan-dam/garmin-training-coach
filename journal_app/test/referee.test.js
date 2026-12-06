// The referee's card on the phone (public/referee.js) against Python's own resolution of the same
// plans and check-ins (fixtures/referee.json, written by tests/test_referee_phone.py), so the
// phone's pick stays equal to the PC's (D63). Nothing here is real.
import { describe, expect, it } from "vitest";
import { OUTCOMES, checkInAnswers, fill, resolveCard } from "../public/referee.js";
import shared from "./fixtures/referee.json";

describe("the phone's pick equals Python's", () => {
  it.each(shared.cases.map((found, index) => [index, found]))("case %i", (_index, found) => {
    const plan = shared.plans[found.plan];
    const { info, footer, ...rest } = resolveCard(plan, found.answers);
    expect(rest).toEqual(found.expected);
    expect(info).toEqual(plan.info);
    expect(footer).toEqual(plan.footer);
  });

  it("picks every running line at least once", () => {
    const picked = new Set(shared.cases.map((found) => found.expected.running.outcome));
    expect([...picked].sort()).toEqual([...OUTCOMES].sort());
  });
});

describe("what the phone reads of the check-in", () => {
  it("reads only the referee's answers, never notes or pain location", () => {
    const answers = { fatigue: 4, notes: "x", pain_location: "y", saw_garmin_first: "no" };
    expect(checkInAnswers(answers)).toEqual({ fatigue: 4 });
    expect(checkInAnswers(null)).toBeNull();
  });

  it("does not read 'compared with the card' (M12, D81: no rule reads it)", () => {
    const answers = { fatigue: 4, yesterday_training: "too_much", yesterday_vs_card: "more" };
    expect(checkInAnswers(answers)).toEqual({ fatigue: 4, yesterday_training: "too_much" });
    for (const plan of shared.plans) {
      const base = { fatigue: 5, stress: 5, illness: "above_neck", injury_strength: "limits" };
      for (const code of ["as_said", "more", "less", "not_seen"]) {
        expect(resolveCard(plan, { ...base, yesterday_vs_card: code })).toEqual(resolveCard(plan, base));
      }
    }
  });

  it("does not change the plan it resolves", () => {
    const plan = structuredClone(shared.plans[0]);
    resolveCard(plan, { fatigue: 5, stress: 5, illness: "above_neck", injury_strength: "limits" });
    expect(plan).toEqual(shared.plans[0]);
  });

  it("fills only its own placeholders", () => {
    expect(fill("a {answers} b {steps} {other}", { answers: "x", steps: "2" })).toBe("a x b 2 {other}");
  });
});
