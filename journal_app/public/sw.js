// An offline copy of the page (M15 scope 5): the app's own files, so the journal and a strength
// session open without signal. Network first, so a deploy arrives at the next load with signal;
// the copy is used only when the network fails. Only the page's own files are kept, only good
// same-origin answers (never a redirect to Access's login), and never the API: entries and the
// snapshot go through the page's own queue and its stored copy.

const CACHE = "journal-page-v1";
const FILES = [
  "/",
  "/app.js",
  "/app.css",
  "/today.js",
  "/referee.js",
  "/strength.js",
  "/strength_tab.js",
  "/manifest.webmanifest",
  "/questions.json",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((cache) => Promise.all(FILES.map((path) => keep(cache, new Request(path)))))
      .then(() => self.skipWaiting()),
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((names) => Promise.all(names.filter((name) => name !== CACHE).map((name) => caches.delete(name))))
      .then(() => self.clients.claim()),
  );
});

async function keep(cache, request) {
  try {
    const response = await fetch(request, { credentials: "same-origin", redirect: "manual" });
    if (response.ok && response.type === "basic") await cache.put(request, response.clone());
    return response;
  } catch {
    return null;
  }
}

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return;
  event.respondWith(
    (async () => {
      const cache = await caches.open(CACHE);
      const path = url.pathname === "/index.html" ? "/" : url.pathname;
      const fresh = await keep(cache, new Request(path));
      if (fresh && fresh.ok) return fresh;
      // Access's login is a redirect: a page load follows it; a file falls back to the copy.
      if (fresh && fresh.type === "opaqueredirect" && event.request.mode === "navigate") return fresh;
      return (await cache.match(path)) ?? fresh ?? Response.error();
    })(),
  );
});
