// Service Worker — PlayDesi Player
// Provides offline shell (app shell cached) so the PWA loads even with no network

const CACHE = "playdesi-v1";
const SHELL = ["/", "/player", "/manifest.json"];

self.addEventListener("install", (e) => {
  e.waitUntil(
    caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) =>
      Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k)))
    ).then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);

  // Always go to network for API calls and proxy (dynamic content)
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/proxy")) {
    e.respondWith(fetch(e.request));
    return;
  }

  // Shell pages: cache-first, fall back to network
  e.respondWith(
    caches.match(e.request).then((cached) => cached || fetch(e.request))
  );
});
