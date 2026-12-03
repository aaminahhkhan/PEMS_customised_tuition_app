// PEMS Academy PWA Service Worker (Network-First Offline Shell + Web Push Notifications)
const CACHE_NAME = "pems-offline-v2";
const PRECACHE_URLS = [
  "/parent",
  "/static/pems-theme.css",
  "/static/icon-192.png",
  "/static/icon-512.png",
  "/static/favicon.png",
  "/static/manifest.json"
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => cache.addAll(PRECACHE_URLS).catch(() => {}))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE_NAME).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

function isCacheableRequest(request) {
  if (request.method !== "GET") return false;
  const url = new URL(request.url);
  if (url.origin === self.location.origin) {
    if (request.mode === "navigate") return true;
    if (url.pathname.startsWith("/static/")) return true;
    if (url.pathname.startsWith("/api/student/") && url.pathname.endsWith("/details")) return true;
    if (url.pathname === "/api/parent/notifications") return true;
    return false;
  }
  // Cache CDN stylesheets/scripts so offline pages keep the exact cozy theme & icons
  if (url.hostname === "cdn.tailwindcss.com" || url.hostname === "cdnjs.cloudflare.com") {
    return true;
  }
  return false;
}

self.addEventListener("fetch", (event) => {
  if (!isCacheableRequest(event.request)) return;

  event.respondWith(
    fetch(event.request)
      .then((response) => {
        if (response && (response.ok || response.type === "opaque")) {
          const clone = response.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(event.request, clone)).catch(() => {});
        }
        return response;
      })
      .catch(async () => {
        const cached = await caches.match(event.request, { ignoreSearch: false });
        if (cached) return cached;
        if (event.request.mode === "navigate") {
          const fallback = await caches.match("/parent");
          if (fallback) return fallback;
        }
        return new Response("Offline", { status: 503, statusText: "Offline" });
      })
  );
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
