// Phone journal Worker: serves the page (from ./public via the ASSETS binding) and a small
// JSON API backed by D1. Every request is authenticated first (see auth.js).
//
//   GET  /questions.json            questions (person)
//   GET  /api/recent                your entries from the last 21 days (person)
//   POST /api/entries               add an entry (person); same id again is a no-op
//   POST /api/entries/<id>/delete   mark an entry deleted (person)
//   GET  /api/entries?since=&limit= changes after a cursor, for the PC's sync (service token)
//   GET  /api/snapshot              your latest phone snapshot, or null (person)
//   PUT  /api/snapshot              replace your phone snapshot (service token)
//
// A service token can do exactly two things: read its user's entries and replace that user's
// snapshot (M2 acceptance 2, extended by M8b).

import { createRemoteJWKSet } from "jose";
import questions from "../../src/coach/journal/questions.json";
import { identify } from "./auth.js";
import { MAX_BYTES as MAX_SNAPSHOT_BYTES, validateSnapshot } from "./snapshot.js";
import { validateEntry } from "./validate.js";

const MAX_BODY_BYTES = 20_000;
const RECENT_DAYS = 21;
const DEFAULT_PAGE = 500;
const MAX_PAGE = 1000;

const SECURITY_HEADERS = {
  "Cache-Control": "no-store",
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
};

// The page may load its own files and call its own API, nothing else: no inline scripts or
// styles, no other origins, no framing (D55).
export const CONTENT_SECURITY_POLICY = [
  "default-src 'none'",
  "script-src 'self'",
  "style-src 'self'",
  "connect-src 'self'",
  "img-src 'self'",
  "manifest-src 'self'",
  "base-uri 'none'",
  "form-action 'self'",
  "frame-ancestors 'none'",
].join("; ");

function json(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { ...SECURITY_HEADERS, "Content-Type": "application/json; charset=utf-8" },
  });
}

const error = (status, message, details) =>
  json(details ? { error: message, details } : { error: message }, status);

function rowToEntry(row) {
  return {
    id: row.id,
    kind: row.kind,
    entry_date: row.entry_date,
    submitted_at_utc: row.submitted_at_utc,
    utc_offset_min: row.utc_offset_min,
    received_at_utc: row.received_at_utc,
    questions_version: row.questions_version,
    answers: JSON.parse(row.answers),
    deleted_at_utc: row.deleted_at_utc,
    seq: row.seq,
  };
}

// Writes must be same-origin JSON: browsers cannot send that cross-site without a CORS
// preflight, which this Worker never approves (protection against cross-site forgery).
function sameOriginJson(request) {
  const type = request.headers.get("Content-Type") ?? "";
  const origin = request.headers.get("Origin");
  return type.startsWith("application/json") && (!origin || origin === new URL(request.url).origin);
}

async function readJson(request) {
  const text = await request.text();
  if (text.length > MAX_BODY_BYTES) return { tooLarge: true };
  try {
    return { body: JSON.parse(text) };
  } catch {
    return { body: undefined };
  }
}

async function addEntry(request, env, user, now) {
  if (!sameOriginJson(request)) return error(415, "expected same-origin application/json");
  const { body, tooLarge } = await readJson(request);
  if (tooLarge) return error(413, "body too large");
  const { problems, entry } = validateEntry(questions, body, now);
  if (problems.length) return error(400, "invalid entry", problems);

  const result = await env.DB.prepare(
    `INSERT INTO entries (id, user_email, kind, entry_date, submitted_at_utc, utc_offset_min,
       received_at_utc, questions_version, answers, deleted_at_utc, seq)
     VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, NULL,
       (SELECT COALESCE(MAX(seq), 0) + 1 FROM entries))
     ON CONFLICT (id) DO NOTHING`,
  )
    .bind(
      entry.id,
      user.email,
      entry.kind,
      entry.entry_date,
      entry.submitted_at_utc,
      entry.utc_offset_min,
      new Date(now).toISOString(),
      entry.questions_version,
      JSON.stringify(entry.answers),
    )
    .run();
  if (result.meta.changes === 1) return json({ status: "created", id: entry.id }, 201);

  const existing = await env.DB.prepare("SELECT user_email FROM entries WHERE id = ?1")
    .bind(entry.id)
    .first();
  if (existing?.user_email === user.email) return json({ status: "duplicate", id: entry.id });
  return error(409, "id already used");
}

async function deleteEntry(request, env, user, id, now) {
  if (!sameOriginJson(request)) return error(415, "expected same-origin application/json");
  const result = await env.DB.prepare(
    `UPDATE entries SET deleted_at_utc = ?1, seq = (SELECT MAX(seq) + 1 FROM entries)
     WHERE id = ?2 AND user_email = ?3 AND deleted_at_utc IS NULL`,
  )
    .bind(new Date(now).toISOString(), id, user.email)
    .run();
  return result.meta.changes === 1 ? json({ status: "deleted", id }) : error(404, "not found");
}

async function recent(env, user, now) {
  const since = new Date(now - RECENT_DAYS * 86_400_000).toISOString().slice(0, 10);
  const { results } = await env.DB.prepare(
    `SELECT * FROM entries WHERE user_email = ?1 AND deleted_at_utc IS NULL AND entry_date >= ?2
     ORDER BY entry_date DESC, submitted_at_utc DESC`,
  )
    .bind(user.email, since)
    .all();
  return json({ entries: results.map(rowToEntry) });
}

async function changes(url, env, user) {
  const since = Number(url.searchParams.get("since") ?? "0");
  const limit = Number(url.searchParams.get("limit") ?? DEFAULT_PAGE);
  if (!Number.isInteger(since) || since < 0) return error(400, "since: not a non-negative integer");
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_PAGE) {
    return error(400, `limit: not an integer 1–${MAX_PAGE}`);
  }
  const { results } = await env.DB.prepare(
    "SELECT * FROM entries WHERE user_email = ?1 AND seq > ?2 ORDER BY seq LIMIT ?3",
  )
    .bind(user.email, since, limit + 1)
    .all();
  const page = results.slice(0, limit);
  return json({
    entries: page.map(rowToEntry),
    next: page.length ? page[page.length - 1].seq : since,
    more: results.length > limit,
  });
}

// The PC replaces its user's one snapshot. Content-Type JSON, a size limit before parsing, and
// the shape checks in snapshot.js; problems name keys and limits, never values.
async function putSnapshot(request, env, user, now) {
  if (!(request.headers.get("Content-Type") ?? "").startsWith("application/json")) {
    return error(415, "expected application/json");
  }
  // An announced size over the limit is refused before the body is read at all.
  if (Number(request.headers.get("Content-Length") ?? 0) > MAX_SNAPSHOT_BYTES) {
    return error(413, "snapshot too large");
  }
  const bytes = await request.arrayBuffer();
  if (bytes.byteLength > MAX_SNAPSHOT_BYTES) return error(413, "snapshot too large");
  let body;
  try {
    body = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch {
    return error(400, "invalid snapshot", ["not JSON"]);
  }
  const problems = validateSnapshot(body);
  if (problems.length) return error(400, "invalid snapshot", problems);
  await env.DB.prepare(
    `INSERT INTO snapshots (user_email, body, received_at_utc) VALUES (?1, ?2, ?3)
     ON CONFLICT (user_email) DO UPDATE SET body = excluded.body,
       received_at_utc = excluded.received_at_utc`,
  )
    .bind(user.email, JSON.stringify(body), new Date(now).toISOString())
    .run();
  return json({ status: "replaced" });
}

async function getSnapshot(env, user) {
  const row = await env.DB.prepare(
    "SELECT body, received_at_utc FROM snapshots WHERE user_email = ?1",
  )
    .bind(user.email)
    .first();
  if (!row) return json({ snapshot: null, received_at_utc: null });
  return json({ snapshot: JSON.parse(row.body), received_at_utc: row.received_at_utc });
}

// The page's own files, with the content security policy and the other security headers.
async function asset(request, env) {
  const response = await env.ASSETS.fetch(request);
  const headers = new Headers(response.headers);
  headers.set("Content-Security-Policy", CONTENT_SECURITY_POLICY);
  headers.set("X-Content-Type-Options", "nosniff");
  headers.set("Referrer-Policy", "no-referrer");
  headers.set("X-Frame-Options", "DENY");
  return new Response(response.body, {
    status: response.status,
    statusText: response.statusText,
    headers,
  });
}

export function createApp({ getKeySet, clock = () => Date.now() }) {
  return {
    async fetch(request, env) {
      const user = await identify(request, env, getKeySet);
      if (!user) return error(403, "forbidden");
      const url = new URL(request.url);
      const { pathname } = url;
      const method = request.method;
      const now = clock();

      if (user.kind === "service") {
        if (method === "GET" && pathname === "/api/entries") return changes(url, env, user);
        if (method === "PUT" && pathname === "/api/snapshot") {
          return putSnapshot(request, env, user, now);
        }
        return error(403, "forbidden");
      }
      if (method === "GET" && pathname === "/questions.json") return json(questions);
      if (method === "GET" && pathname === "/api/recent") return recent(env, user, now);
      if (method === "GET" && pathname === "/api/snapshot") return getSnapshot(env, user);
      if (method === "POST" && pathname === "/api/entries") return addEntry(request, env, user, now);
      const del = pathname.match(/^\/api\/entries\/([0-9a-f-]{36})\/delete$/);
      if (method === "POST" && del) return deleteEntry(request, env, user, del[1], now);
      if (pathname.startsWith("/api/")) return error(404, "not found");
      if (method !== "GET") return error(405, "method not allowed");
      return asset(request, env);
    },
  };
}

// Access's public signing keys, fetched and cached by jose.
const keySets = new Map();
function remoteKeySet(env) {
  const domain = env.ACCESS_TEAM_DOMAIN;
  if (!keySets.has(domain)) {
    keySets.set(domain, createRemoteJWKSet(new URL(`${domain}/cdn-cgi/access/certs`)));
  }
  return keySets.get(domain);
}

export default createApp({ getKeySet: remoteKeySet });
