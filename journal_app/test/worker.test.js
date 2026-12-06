// Worker tests: Access JWTs are signed with a throwaway key pair, so no network is used.
import { env } from "cloudflare:test";
import { SignJWT, createLocalJWKSet, exportJWK, generateKeyPair } from "jose";
import { beforeAll, beforeEach, describe, expect, it } from "vitest";
import questions from "../../src/coach/journal/questions.json";
import { MAX_BYTES } from "../src/snapshot.js";
import { CONTENT_SECURITY_POLICY, createApp } from "../src/worker.js";
import fixture from "./fixtures/snapshot.json";
import strengthPayloads from "./fixtures/strength_entries.json";
import { validateStrengthAnswers } from "../src/strength_entry.js";

const TEAM = "https://test-team.cloudflareaccess.com";
const AUD = "test-audience-tag";
const ME = "me@example.com";
const FRIEND = "friend@example.com";
const SERVICE_ID = "synthetic-client-id.access";
const NOW = Date.parse("2026-10-28T06:00:00.000Z");
const ORIGIN = "https://journal.example";

const testEnv = (overrides = {}) => ({
  DB: env.DB,
  ASSETS: env.ASSETS,
  ACCESS_TEAM_DOMAIN: TEAM,
  ACCESS_AUD: AUD,
  ALLOWED_EMAILS: `${ME}, ${FRIEND}`,
  SERVICE_TOKEN_USERS: JSON.stringify({ [SERVICE_ID]: ME }),
  ...overrides,
});

let signingKey;
let otherKey;
let app;

beforeAll(async () => {
  signingKey = await generateKeyPair("RS256");
  otherKey = await generateKeyPair("RS256");
  const jwk = { ...(await exportJWK(signingKey.publicKey)), kid: "k1", alg: "RS256" };
  const keySet = createLocalJWKSet({ keys: [jwk] });
  app = createApp({ getKeySet: () => keySet, clock: () => NOW });
});

beforeEach(async () => {
  await env.DB.prepare("DELETE FROM entries").run();
  await env.DB.prepare("DELETE FROM snapshots").run();
});

function jwt(claims, { key = signingKey.privateKey, aud = AUD, iss = TEAM } = {}) {
  return new SignJWT(claims)
    .setProtectedHeader({ alg: "RS256", kid: "k1" })
    .setIssuer(iss)
    .setAudience(aud)
    .setIssuedAt()
    .setExpirationTime("1h")
    .sign(key);
}

const person = (email = ME) => jwt({ email, type: "app" });
const service = (commonName = SERVICE_ID) => jwt({ common_name: commonName, type: "app" });

async function call(method, path, { token, body, headers = {}, environment = testEnv() } = {}) {
  const h = new Headers(headers);
  if (token) h.set("Cf-Access-Jwt-Assertion", await token);
  const init = { method, headers: h };
  if (body !== undefined) {
    if (!h.has("Content-Type")) h.set("Content-Type", "application/json");
    init.body = typeof body === "string" ? body : JSON.stringify(body);
  }
  return app.fetch(new Request(ORIGIN + path, init), environment);
}

function morning(overrides = {}) {
  return {
    id: crypto.randomUUID(),
    kind: "morning",
    entry_date: "2026-10-28",
    submitted_at_utc: "2026-10-28T05:55:00.000Z",
    utc_offset_min: 60,
    questions_version: questions.version,
    answers: {
      recovery: 6,
      sleep_quality: 3,
      fatigue: 2,
      soreness: 1,
      stress: 3,
      yesterday_training: "about_right",
      yesterday_vs_card: "as_said",
      illness: "none",
      injury_running: "none",
      injury_strength: "niggle",
      saw_garmin_first: "no",
      notes: "",
    },
    ...overrides,
  };
}

// A version 2 entry: the form before the "compared with the card" question (M12, D81).
function morningVersion2(overrides = {}) {
  const entry = morning(overrides);
  const { yesterday_vs_card: _added, ...answers } = entry.answers;
  return { ...entry, questions_version: 2, answers, ...overrides };
}

// A version 1 entry: the form before the "yesterday's training" question (M9, D64).
function morningVersion1(overrides = {}) {
  const entry = morningVersion2(overrides);
  const { yesterday_training: _added, ...answers } = entry.answers;
  return { ...entry, questions_version: 1, answers, ...overrides };
}

const post = (entry, token = person()) => call("POST", "/api/entries", { token, body: entry });
const changes = (since = 0, limit = 500, token = service()) =>
  call("GET", `/api/entries?since=${since}&limit=${limit}`, { token });

describe("authentication", () => {
  it("rejects requests without an Access token", async () => {
    expect((await call("GET", "/questions.json")).status).toBe(403);
  });

  it("rejects a token signed with another key", async () => {
    const token = jwt({ email: ME }, { key: otherKey.privateKey });
    expect((await call("GET", "/questions.json", { token })).status).toBe(403);
  });

  it("rejects a wrong audience or issuer", async () => {
    for (const options of [{ aud: "other-app" }, { iss: "https://evil.cloudflareaccess.com" }]) {
      const token = jwt({ email: ME }, options);
      expect((await call("GET", "/questions.json", { token })).status).toBe(403);
    }
  });

  it("rejects emails outside ALLOWED_EMAILS, case-insensitively matching allowed ones", async () => {
    const stranger = await call("GET", "/questions.json", { token: person("x@example.com") });
    expect(stranger.status).toBe(403);
    const mixedCase = await call("GET", "/questions.json", { token: person("Me@Example.com") });
    expect(mixedCase.status).toBe(200);
  });

  it("denies everything while Access is not configured", async () => {
    const environment = testEnv({ ACCESS_AUD: "" });
    expect((await call("GET", "/questions.json", { token: person(), environment })).status).toBe(
      403,
    );
  });

  it("denies everything when the team domain lacks https://", async () => {
    for (const domain of ["test-team.cloudflareaccess.com", "http://test-team.cloudflareaccess.com", "https://"]) {
      const environment = testEnv({ ACCESS_TEAM_DOMAIN: domain });
      const response = await call("GET", "/questions.json", { token: person(), environment });
      expect(response.status).toBe(403);
    }
  });

  it("serves the questions to a logged-in person", async () => {
    const response = await call("GET", "/questions.json", { token: person() });
    expect(response.status).toBe(200);
    expect((await response.json()).version).toBe(questions.version);
  });

  // The phone's form (public/app.js, renderForm) draws every field of the served form, in order,
  // and sends the served version with each entry; so this is what the morning form shows.
  it("serves 'compared with the card' right after how yesterday felt (questions version 3)", async () => {
    const served = await (await call("GET", "/questions.json", { token: person() })).json();
    expect(served.version).toBe(3);
    const ids = served.forms.morning.fields.map((f) => f.id);
    expect(ids.indexOf("yesterday_vs_card")).toBe(ids.indexOf("yesterday_training") + 1);
    const field = served.forms.morning.fields.find((f) => f.id === "yesterday_vs_card");
    expect(field.label).toBe("Yesterday's training, compared with the card");
    expect(field.required).toBe(true);
    expect(field.since_version).toBe(3);
    expect(field.options.map((o) => o.text)).toEqual([
      "As it said",
      "More than it said",
      "Less than it said",
      "Didn't see the card",
    ]);
  });

  it("serves the page to a logged-in person", async () => {
    const response = await call("GET", "/", { token: person() });
    expect(response.status).toBe(200);
    expect(await response.text()).toContain("Training Journal");
  });

  it("serves every page file with the content security policy", async () => {
    for (const path of ["/", "/app.js", "/today.js", "/referee.js", "/strength.js", "/strength_tab.js", "/sw.js", "/app.css"]) {
      const response = await call("GET", path, { token: person() });
      expect(response.status).toBe(200);
      expect(response.headers.get("Content-Security-Policy")).toBe(CONTENT_SECURITY_POLICY);
      expect(response.headers.get("X-Content-Type-Options")).toBe("nosniff");
      expect(response.headers.get("X-Frame-Options")).toBe("DENY");
    }
    expect(CONTENT_SECURITY_POLICY).toContain("default-src 'none'");
    expect(CONTENT_SECURITY_POLICY).toContain("script-src 'self'");
    expect(CONTENT_SECURITY_POLICY).not.toContain("unsafe");
  });

  it("limits service tokens to the sync endpoint and the snapshot", async () => {
    expect((await changes()).status).toBe(200);
    expect((await changes(0, 500, service("unknown-client.access"))).status).toBe(403);
    expect((await post(morning(), service())).status).toBe(403);
    expect((await call("GET", "/questions.json", { token: service() })).status).toBe(403);
    expect((await call("GET", "/api/snapshot", { token: service() })).status).toBe(403);
    expect((await call("GET", "/api/recent", { token: service() })).status).toBe(403);
    expect((await call("GET", "/", { token: service() })).status).toBe(403);
    const del = `/api/entries/${crypto.randomUUID()}/delete`;
    expect((await call("POST", del, { token: service(), body: {} })).status).toBe(403);
  });

  it("does not give people the sync endpoint", async () => {
    expect((await changes(0, 500, person())).status).toBe(404);
  });
});

describe("adding entries", () => {
  it("stores a valid entry without empty answers", async () => {
    const entry = morning();
    const response = await post(entry);
    expect(response.status).toBe(201);
    const row = await env.DB.prepare("SELECT * FROM entries WHERE id = ?1").bind(entry.id).first();
    expect(row.user_email).toBe(ME);
    expect(row.received_at_utc).toBe(new Date(NOW).toISOString());
    expect(JSON.parse(row.answers)).not.toHaveProperty("notes");
  });

  it.each([
    [{ answers: { ...morning().answers, recovery: 11 } }, "recovery: not an integer 0–10"],
    [{ answers: { ...morning().answers, extra: 1 } }, "unknown field 'extra'"],
    [{ answers: { ...morning().answers, soreness: null } }, "soreness: required"],
    [{ answers: { ...morning().answers, illness: "None" } }, "illness: not one of the options"],
    [{ entry_date: "2026-10-29" }, "entry_date: after the submission date"],
    [{ entry_date: "2026-08-28" }, "entry_date: more than 60 days before submission"],
    [{ entry_date: "2026-02-30" }, "entry_date: not a YYYY-MM-DD date"],
    [{ submitted_at_utc: "2026-10-28T07:00:00.000Z" }, "submitted_at_utc: in the future"],
    [{ questions_version: 999 }, `questions_version: expected an integer from 1 to ${questions.version}`],
    [{ questions_version: 0 }, `questions_version: expected an integer from 1 to ${questions.version}`],
    [{ questions_version: "2" }, `questions_version: expected an integer from 1 to ${questions.version}`],
    [{ answers: { ...morning().answers, yesterday_training: null } }, "yesterday_training: required"],
    [
      { answers: { ...morning().answers, yesterday_training: "fine" } },
      "yesterday_training: not one of the options",
    ],
    [{ answers: { ...morning().answers, yesterday_vs_card: null } }, "yesterday_vs_card: required"],
    [
      { answers: { ...morning().answers, yesterday_vs_card: "As it said" } },
      "yesterday_vs_card: not one of the options",
    ],
    [{ id: "not-a-uuid" }, "id: not a lowercase UUID"],
    [{ kind: "evening" }, "unknown kind 'evening'"],
  ])("rejects %j", async (overrides, problem) => {
    const response = await post(morning(overrides));
    expect(response.status).toBe(400);
    expect((await response.json()).details).toContain(problem);
  });

  it("accepts an older entry without the newer question, e.g. one queued before a deploy", async () => {
    expect(questions.version).toBe(3);
    const entry = morningVersion1();
    expect((await post(entry)).status).toBe(201);
    const row = await env.DB.prepare("SELECT * FROM entries WHERE id = ?1").bind(entry.id).first();
    expect(row.questions_version).toBe(1);
    expect(JSON.parse(row.answers)).not.toHaveProperty("yesterday_training");
    expect(JSON.parse(row.answers)).not.toHaveProperty("yesterday_vs_card");
  });

  it("accepts a version 2 entry without 'compared with the card', e.g. one queued before the deploy", async () => {
    const entry = morningVersion2();
    expect((await post(entry)).status).toBe(201);
    const row = await env.DB.prepare("SELECT * FROM entries WHERE id = ?1").bind(entry.id).first();
    expect(row.questions_version).toBe(2);
    expect(JSON.parse(row.answers).yesterday_training).toBe("about_right");
    expect(JSON.parse(row.answers)).not.toHaveProperty("yesterday_vs_card");
  });

  it("refuses the newer question in an older entry", async () => {
    const entry = morningVersion1();
    entry.answers.yesterday_training = "too_much";
    const response = await post(entry);
    expect(response.status).toBe(400);
    expect((await response.json()).details).toContain("unknown field 'yesterday_training'");
    const second = morningVersion2();
    second.answers.yesterday_vs_card = "less";
    const refused = await post(second);
    expect(refused.status).toBe(400);
    expect((await refused.json()).details).toContain("unknown field 'yesterday_vs_card'");
  });

  it("stores the new questions' answers", async () => {
    const entry = morning();
    entry.answers.yesterday_training = "too_much";
    entry.answers.yesterday_vs_card = "more";
    expect((await post(entry)).status).toBe(201);
    const row = await env.DB.prepare("SELECT * FROM entries WHERE id = ?1").bind(entry.id).first();
    expect(JSON.parse(row.answers).yesterday_training).toBe("too_much");
    expect(JSON.parse(row.answers).yesterday_vs_card).toBe("more");
  });

  it.each(["as_said", "more", "less", "not_seen"])("accepts 'compared with the card' %s", async (code) => {
    const entry = morning();
    entry.answers.yesterday_vs_card = code;
    expect((await post(entry)).status).toBe(201);
  });

  it("accepts a date exactly 60 days back", async () => {
    expect((await post(morning({ entry_date: "2026-08-29" }))).status).toBe(201);
  });

  it("uses the phone's offset for the submission's local date", async () => {
    // 23:30 UTC on the 27th is already the 28th at UTC+1, but still the 27th at UTC+0.
    const at = "2026-10-27T23:30:00.000Z";
    expect((await post(morning({ submitted_at_utc: at, utc_offset_min: 60 }))).status).toBe(201);
    expect((await post(morning({ submitted_at_utc: at, utc_offset_min: 0 }))).status).toBe(400);
  });

  it("requires same-origin JSON", async () => {
    const token = person();
    const plain = await call("POST", "/api/entries", {
      token,
      body: JSON.stringify(morning()),
      headers: { "Content-Type": "text/plain" },
    });
    expect(plain.status).toBe(415);
    const crossSite = await call("POST", "/api/entries", {
      token,
      body: morning(),
      headers: { Origin: "https://evil.example" },
    });
    expect(crossSite.status).toBe(415);
    const sameSite = await call("POST", "/api/entries", {
      token,
      body: morning(),
      headers: { Origin: ORIGIN },
    });
    expect(sameSite.status).toBe(201);
  });

  it("rejects oversized and malformed bodies", async () => {
    const huge = morning({ answers: { ...morning().answers, notes: "x".repeat(30_000) } });
    expect((await post(huge)).status).toBe(413);
    expect((await call("POST", "/api/entries", { token: person(), body: "{oops" })).status).toBe(
      400,
    );
  });

  it("treats a repeated id as a no-op, and another user's id as a conflict", async () => {
    const entry = morning();
    expect((await post(entry)).status).toBe(201);
    const again = await post(entry);
    expect(again.status).toBe(200);
    expect((await again.json()).status).toBe("duplicate");
    expect((await post(entry, person(FRIEND))).status).toBe(409);
    const { count } = await env.DB.prepare("SELECT COUNT(*) AS count FROM entries").first();
    expect(count).toBe(1);
  });
});

describe("deleting and listing", () => {
  it("deletes only your own live entries", async () => {
    const entry = morning();
    await post(entry);
    const path = `/api/entries/${entry.id}/delete`;
    expect((await call("POST", path, { token: person(FRIEND), body: {} })).status).toBe(404);
    expect((await call("POST", path, { token: person(), body: {} })).status).toBe(200);
    expect((await call("POST", path, { token: person(), body: {} })).status).toBe(404);
  });

  it("lists your recent live entries only", async () => {
    const mine = morning();
    const deleted = morning({ entry_date: "2026-10-27" });
    await post(mine);
    await post(deleted);
    await post(morning(), person(FRIEND));
    await call("POST", `/api/entries/${deleted.id}/delete`, { token: person(), body: {} });
    const response = await call("GET", "/api/recent", { token: person() });
    const { entries } = await response.json();
    expect(entries.map((e) => e.id)).toEqual([mine.id]);
  });
});

describe("sync for the PC", () => {
  it("pages through changes in order and reports when there are more", async () => {
    const ids = [];
    for (let i = 0; i < 3; i++) {
      const entry = morning({ entry_date: `2026-10-2${i}` });
      ids.push(entry.id);
      await post(entry);
    }
    const first = await (await changes(0, 2)).json();
    expect(first.entries.map((e) => e.id)).toEqual(ids.slice(0, 2));
    expect(first.more).toBe(true);
    const second = await (await changes(first.next, 2)).json();
    expect(second.entries.map((e) => e.id)).toEqual(ids.slice(2));
    expect(second.more).toBe(false);
    const empty = await (await changes(second.next, 2)).json();
    expect(empty).toEqual({ entries: [], next: second.next, more: false });
  });

  it("returns a deletion as a newer change, and only the token owner's entries", async () => {
    const entry = morning();
    await post(entry);
    await post(morning(), person(FRIEND));
    const before = await (await changes()).json();
    expect(before.entries).toHaveLength(1);
    await call("POST", `/api/entries/${entry.id}/delete`, { token: person(), body: {} });
    const after = await (await changes(before.next)).json();
    expect(after.entries).toHaveLength(1);
    expect(after.entries[0].id).toBe(entry.id);
    expect(after.entries[0].deleted_at_utc).toBe(new Date(NOW).toISOString());
    expect(after.entries[0].seq).toBeGreaterThan(before.next);
    expect(after.entries[0].answers.recovery).toBe(6);
  });

  it("validates the cursor and page size", async () => {
    expect((await changes(-1)).status).toBe(400);
    expect((await changes(0, 0)).status).toBe(400);
    expect((await changes(0, 5000)).status).toBe(400);
  });
});

describe("the phone snapshot", () => {
  const publish = (body, { token = service(), headers } = {}) =>
    call("PUT", "/api/snapshot", { token, body, headers });
  const read = (token = person()) => call("GET", "/api/snapshot", { token });

  it("is empty until the PC publishes", async () => {
    const response = await read();
    expect(response.status).toBe(200);
    expect(await response.json()).toEqual({ snapshot: null, received_at_utc: null });
  });

  it("is replaced by the service token and read by its person", async () => {
    expect((await publish(fixture)).status).toBe(200);
    const body = await (await read()).json();
    expect(body.snapshot).toEqual(fixture);
    expect(body.received_at_utc).toBe(new Date(NOW).toISOString());
  });

  it("keeps one row per user however often it is published", async () => {
    await publish(fixture);
    await publish({ ...fixture, published_at: "2026-11-04T08:12:00+01:00" });
    const { count } = await env.DB.prepare("SELECT COUNT(*) AS count FROM snapshots").first();
    expect(count).toBe(1);
    expect((await (await read()).json()).snapshot.published_at).toBe("2026-11-04T08:12:00+01:00");
  });

  it("is read only by its own person", async () => {
    await publish(fixture);
    expect((await (await read(person(FRIEND))).json()).snapshot).toBeNull();
    expect((await call("GET", "/api/snapshot")).status).toBe(403); // no Access token
  });

  it("cannot be replaced by a person", async () => {
    expect((await publish(fixture, { token: person() })).status).toBe(404);
    const { count } = await env.DB.prepare("SELECT COUNT(*) AS count FROM snapshots").first();
    expect(count).toBe(0);
  });

  it.each([
    [{ ...fixture, notes: "x" }, "unknown key 'notes'"],
    [{ ...fixture, schema: 2 }, "schema: expected 1"],
    [{ ...fixture, today: "4 Nov" }, "today: expected date"],
    [{ ...fixture, days: "none" }, "days: expected array"],
    [{ ...fixture, footer: "x".repeat(501) }, "a text longer than 500 characters"],
    [{ ...fixture, problems: Array(101).fill("x") }, "a list longer than 100"],
    [{ ...fixture, window: { a: { b: { c: { d: { e: { f: 1 } } } } } } }, "nested deeper than 6"],
    [(({ published_at, ...rest }) => rest)(fixture), "published_at: required"],
    [[fixture], "not a JSON object"],
    [{ ...fixture, constructor: 1 }, "unknown key 'constructor'"], // security review
    [JSON.parse(`{"__proto__": {}, ${JSON.stringify(fixture).slice(1)}`), "unknown key '__proto__'"],
  ])("rejects a malformed snapshot (%#)", async (body, problem) => {
    const response = await publish(body);
    expect(response.status).toBe(400);
    expect((await response.json()).details).toContain(problem);
  });

  it("rejects oversized bodies, non-JSON and other content types", async () => {
    const huge = JSON.stringify({ ...fixture, problems: Array(100).fill("x".repeat(500)), sources: Array(100).fill({ source: "y".repeat(500) }) });
    expect(new TextEncoder().encode(huge).length).toBeGreaterThan(MAX_BYTES);
    expect((await publish(huge)).status).toBe(413);
    expect((await publish("{oops")).status).toBe(400);
    const plain = await publish(JSON.stringify(fixture), { headers: { "Content-Type": "text/plain" } });
    expect(plain.status).toBe(415);
    const { count } = await env.DB.prepare("SELECT COUNT(*) AS count FROM snapshots").first();
    expect(count).toBe(0);
  });
});

// --- strength sessions (M15, D103) ------------------------------------------------------------

describe("strength sessions (M15)", () => {
  const strength = (overrides = {}) => ({
    id: crypto.randomUUID(),
    kind: "strength",
    entry_date: "2026-10-27",
    submitted_at_utc: "2026-10-27T18:00:00.000Z",
    utc_offset_min: 60,
    questions_version: questions.version,
    answers: structuredClone(strengthPayloads.good),
    ...overrides,
  });

  it("stores a valid session, lists it, and gives it to the PC's sync unchanged", async () => {
    const entry = strength();
    expect((await post(entry)).status).toBe(201);
    const recent = await (await call("GET", "/api/recent", { token: person() })).json();
    expect(recent.entries.map((e) => [e.kind, e.id])).toEqual([["strength", entry.id]]);
    const synced = await (await changes()).json();
    // As every entry: empty answers at the top are dropped (here the plan reference, null).
    const kept = Object.fromEntries(Object.entries(strengthPayloads.good).filter(([, v]) => v !== null));
    expect(synced.entries[0].answers).toEqual(kept);
  });

  it("checks the same good and bad payloads as Python", () => {
    expect(validateStrengthAnswers(strengthPayloads.good)).toEqual([]);
    for (const [name, answers] of Object.entries(strengthPayloads.bad)) {
      expect(validateStrengthAnswers(answers), name).not.toEqual([]);
    }
  });

  it.each(Object.entries(strengthPayloads.bad))("refuses a session with a fault: %s", async (_name, answers) => {
    const response = await post(strength({ answers }));
    expect(response.status).toBe(400);
  });

  // D109: a micro-session is a `strength` entry of type `micro`; the table is unchanged.
  it("checks the same micro-session payloads as Python", () => {
    expect(validateStrengthAnswers(strengthPayloads.micro_good)).toEqual([]);
    for (const [name, answers] of Object.entries(strengthPayloads.micro_bad)) {
      expect(validateStrengthAnswers(answers), name).not.toEqual([]);
    }
  });

  it("stores a micro-session and gives it to the PC's sync unchanged", async () => {
    const entry = strength({ answers: structuredClone(strengthPayloads.micro_good) });
    expect((await post(entry)).status).toBe(201);
    const synced = await (await changes()).json();
    expect(synced.entries.map((e) => e.answers)).toContainEqual(strengthPayloads.micro_good);
  });

  it.each(Object.entries(strengthPayloads.micro_bad))("refuses a micro-session with a fault: %s", async (_name, answers) => {
    const response = await post(strength({ answers }));
    expect(response.status).toBe(400);
  });

  it("keeps the other kinds valid, and the table refuses unknown kinds", async () => {
    expect((await post(morning())).status).toBe(201);
    const insert = env.DB.prepare(
      `INSERT INTO entries (id, user_email, kind, entry_date, submitted_at_utc, utc_offset_min,
         received_at_utc, questions_version, answers, seq) VALUES (?1, ?2, ?3, '2026-10-27',
         '2026-10-27T18:00:00.000Z', 60, '2026-10-27T18:00:00.000Z', 3, '{}', ?4)`,
    );
    await insert.bind(crypto.randomUUID(), ME, "strength", 90).run();
    await expect(insert.bind(crypto.randomUUID(), ME, "evening", 91).run()).rejects.toThrow();
  });

  it("takes a long session under the body limit", async () => {
    const one = structuredClone(strengthPayloads.good.lifts[0]);
    one.sets = Array.from({ length: 12 }, (_, i) => ({
      kind: i === 0 ? "rm" : "follow",
      kg: 102.5,
      reps: 3,
      letter: "middle",
      rest_s: 143,
      at: "2026-10-27T17:05:12.123Z",
    }));
    const answers = { ...strengthPayloads.good, lifts: Array.from({ length: 5 }, (_, i) => ({ ...one, lift: `Made-up lift ${i} ${"x".repeat(40)}` })) };
    const entry = strength({ answers });
    expect(JSON.stringify(entry).length).toBeLessThan(20_000);
    expect((await post(entry)).status).toBe(201);
  });

  it("accepts a snapshot with the strength block, and refuses one that is not an object", async () => {
    const publish = (body) => call("PUT", "/api/snapshot", { token: service(), body });
    expect((await publish({ ...fixture, strength: { schema: 1, sessions: [] } })).status).toBe(200);
    const refused = await publish({ ...fixture, strength: [1] });
    expect(refused.status).toBe(400);
    expect((await refused.json()).details).toContain("strength: expected object");
  });
});
