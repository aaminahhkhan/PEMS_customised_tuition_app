// PEMS Academy PWA Service Worker (Fast Static Cache + Network-First Shell + Web Push Notifications)
const CACHE_NAME = "pems-offline-v3";
const STATIC_CACHE_NAME = "pems-static-v3";
const PRECACHE_URLS = [
  "/parent",
  "/static/pems-theme.css",
  "/static/icon-192.png",
  "/static/icon-512.png",
  "/static/apple-touch-icon.png",
  "/static/favicon.png",
  "/static/manifest.json"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(STATIC_CACHE_NAME)
      .then((cache) => cache.addAll(PRECACHE_URLS).catch(() => {}))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  const keep = new Set([CACHE_NAME, STATIC_CACHE_NAME]);
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => !keep.has(k)).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("message", (event) => {
  if (event.data && event.data.type === "CLEAR_PRIVATE_CACHE") {
    caches.delete(CACHE_NAME).catch(() => {});
  }
});

function isStaticAsset(url) {
  if (url.origin === self.location.origin) {
    return url.pathname.startsWith("/static/");
  }
  return (
    url.hostname === "cdn.tailwindcss.com" ||
    url.hostname === "cdnjs.cloudflare.com"
  );
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);

  // 1. Static assets & CDN libraries: Stale-While-Revalidate (instant from cache, refreshed in background)
  if (isStaticAsset(url)) {
    event.respondWith(
      caches.open(STATIC_CACHE_NAME).then(async (cache) => {
        const cached = await cache.match(request);
        const networkPromise = fetch(request)
          .then((response) => {
            if (response && (response.ok || response.type === "opaque")) {
              cache.put(request, response.clone()).catch(() => {});
            }
            return response;
          })
          .catch(() => null);
        return cached || (await networkPromise) || new Response("Offline", { status: 503 });
      })
    );
    return;
  }

  // 2. HTML page navigations (e.g. /parent): Network-First with offline shell fallback
  if (url.origin === self.location.origin && request.mode === "navigate") {
    event.respondWith(
      fetch(request)
        .then((response) => {
          if (response && response.ok) {
            const clone = response.clone();
            caches.open(CACHE_NAME).then((cache) => cache.put(request, clone)).catch(() => {});
          }
          return response;
        })
        .catch(async () => {
          const cached = await caches.match(request);
          if (cached) return cached;
          const fallback = await caches.match("/parent");
          if (fallback) return fallback;
          return new Response("Offline", { status: 503, statusText: "Offline" });
        })
    );
  }
});

self.addEventListener("push", (event) => {
  let payload = {
    title: "PEMS Academy",
    body: "You have a new update from PEMS Academy.",
    url: "/parent",
    tag: "pems-update"
  };
  try {
    if (event.data) {
      payload = Object.assign(payload, event.data.json());
    }
  } catch (e) {
    if (event.data) {
      payload.body = event.data.text();
    }
  }

  event.waitUntil(
    self.registration.showNotification(payload.title, {
      body: payload.body,
      icon: "/static/icon-192.png",
      badge: "/static/favicon.png",
      tag: payload.tag || "pems-update",
      renotify: true,
      data: { url: payload.url || "/parent" }
    })
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const targetUrl = (event.notification.data && event.notification.data.url) || "/parent";
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      for (const client of clients) {
        if (client.url.includes("/parent") && "focus" in client) {
          return client.focus();
        }
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow(targetUrl);
      }
    })
  );
});
