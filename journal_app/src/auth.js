// Who is calling? Every request must carry a valid Cloudflare Access token.
//
// Access puts a signed JWT (JSON Web Token: a JSON payload plus a signature) in the
// Cf-Access-Jwt-Assertion header of each request it lets through. We verify the signature
// against the team's public keys, the issuer, and the application's audience tag, so a
// request that bypassed Access, or was signed for another app, is rejected.
//
// The login method (email PIN today, Google later) does not matter here: every method yields
// the same token with an `email` claim. A service token (the PC) yields `common_name` = its
// client ID instead, mapped to a user by SERVICE_TOKEN_USERS. ALLOWED_EMAILS is a second
// allowlist in case the Access policy is ever loosened by mistake.

import { jwtVerify } from "jose";

function allowedEmails(env) {
  return new Set(
    (env.ALLOWED_EMAILS ?? "")
      .split(",")
      .map((e) => e.trim().toLowerCase())
      .filter(Boolean),
  );
}

function serviceTokenUsers(env) {
  try {
    const parsed = JSON.parse(env.SERVICE_TOKEN_USERS ?? "{}");
    return typeof parsed === "object" && parsed !== null ? parsed : {};
  } catch {
    return {};
  }
}

// The team domain must be a full https:// address: without the scheme the keys URL and the
// issuer check are wrong, which once broke setup. Misconfigured counts as unconfigured.
function configured(env) {
  const domain = env.ACCESS_TEAM_DOMAIN ?? "";
  return domain.startsWith("https://") && domain.length > "https://".length && !!env.ACCESS_AUD;
}

// Returns { email, kind: "person" | "service" } or null.
export async function identify(request, env, getKeySet) {
  if (!configured(env)) return null; // not configured: deny all
  const token = request.headers.get("Cf-Access-Jwt-Assertion");
  if (!token) return null;
  let payload;
  try {
    ({ payload } = await jwtVerify(token, getKeySet(env), {
      issuer: env.ACCESS_TEAM_DOMAIN,
      audience: env.ACCESS_AUD,
      algorithms: ["RS256"],
    }));
  } catch {
    return null;
  }
  let identity = null;
  if (typeof payload.email === "string" && payload.email) {
    identity = { email: payload.email.toLowerCase(), kind: "person" };
  } else if (typeof payload.common_name === "string" && payload.common_name) {
    const email = serviceTokenUsers(env)[payload.common_name];
    if (typeof email === "string") identity = { email: email.toLowerCase(), kind: "service" };
  }
  if (!identity || !allowedEmails(env).has(identity.email)) return null;
  return identity;
}
