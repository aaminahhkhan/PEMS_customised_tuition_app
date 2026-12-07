// PEMS Academy PWA Service Worker (Role-Isolated Offline Caches + Fast Static Cache + Web Push)
const STATIC_ASSET_VERSION = "20261207-1";
const STATIC_CACHE_NAME = "pems-static-v7";
const PARENT_CACHE_NAME = "pems-parent-v7";
const TEACHER_CACHE_NAME = "pems-teacher-v7";
const ADMIN_CACHE_NAME = "pems-admin-v7";
const ALL_ACTIVE_CACHES = new Set([
  STATIC_CACHE_NAME,
  PARENT_CACHE_NAME,
  TEACHER_CACHE_NAME,
  ADMIN_CACHE_NAME,
]);

const REQUIRED_PRECACHE_URLS = [
  `/static/pems-theme.css?v=${STATIC_ASSET_VERSION}`,
  `/static/icon-192.png?v=${STATIC_ASSET_VERSION}`,
  `/static/favicon.png?v=${STATIC_ASSET_VERSION}`,
  `/static/manifest.json?v=${STATIC_ASSET_VERSION}`
];

const BACKGROUND_WARM_URLS = [
  `/static/icon-512.png?v=${STATIC_ASSET_VERSION}`,
  `/static/icon-192-maskable.png?v=${STATIC_ASSET_VERSION}`,
  `/static/icon-512-maskable.png?v=${STATIC_ASSET_VERSION}`,
  `/static/apple-touch-icon.png?v=${STATIC_ASSET_VERSION}`,
  `/static/manifest-teacher.json?v=${STATIC_ASSET_VERSION}`,
  `/static/manifest-admin.json?v=${STATIC_ASSET_VERSION}`
];

function roleCacheForPath(pathname) {
  if (pathname === "/parent" || pathname === "/portal") return PARENT_CACHE_NAME;
  if (pathname === "/teacher") return TEACHER_CACHE_NAME;
  if (pathname === "/") return ADMIN_CACHE_NAME;
  return null;
}

function buildOfflineFallbackResponse(pathname) {
  const roleLabel = pathname === "/teacher"
    ? "Teacher Portal"
    : pathname === "/"
      ? "Admin Dashboard"
      : "Parent Portal";
  const html = `<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Offline — PEMS Academy</title>
  <style>
    body { margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center; background: #f8f1e1; color: #2e3244; font-family: system-ui, -apple-system, sans-serif; padding: 24px; }
    .card { max-width: 360px; width: 100%; background: #fffdf8; border: 1px solid #e6decb; border-radius: 20px; padding: 28px 22px; text-align: center; box-shadow: 0 10px 25px rgba(47,51,71,.08); }
    img { width: 64px; height: 64px; border-radius: 16px; border: 2px solid #e6decb; margin-bottom: 12px; }
    h1 { font-size: 18px; margin: 0 0 8px; }
    p { font-size: 13px; color: #5b6178; line-height: 1.5; margin: 0 0 18px; }
    button { background: #4f5470; color: #fff; border: 0; border-radius: 12px; padding: 11px 20px; font-weight: 700; font-size: 13px; cursor: pointer; width: 100%; }
  </style>
</head>
<body>
  <div class="card">
    <img src="/static/icon-192.png?v=${STATIC_ASSET_VERSION}" alt="PEMS Academy">
    <h1>You're Offline</h1>
    <p>PEMS Academy ${roleLabel} needs an internet connection to load right now. Reconnect to Wi-Fi or mobile data and tap Retry.</p>
    <button onclick="window.location.reload()">Retry</button>
  </div>
</body>
</html>`;
  return new Response(html, {
    status: 200,
    statusText: "OK",
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "X-Offline-Fallback": "1"
    }
  });
}

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(STATIC_CACHE_NAME)
      .then((cache) => {
        // Warm larger optional icons asynchronously without delaying SW readiness for push subscribe!
        cache.addAll(BACKGROUND_WARM_URLS).catch(() => {});
        return cache.addAll(REQUIRED_PRECACHE_URLS);
      })
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys
          .filter((k) => k.startsWith("pems-") && !ALL_ACTIVE_CACHES.has(k))
          .map((k) => caches.delete(k))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("message", (event) => {
  if (!event.data || event.data.type !== "CLEAR_PRIVATE_CACHE") return;
  const role = event.data.role || "parent";
  const targets = role === "teacher"
    ? [TEACHER_CACHE_NAME]
    : role === "admin"
      ? [ADMIN_CACHE_NAME]
      : role === "all"
        ? [PARENT_CACHE_NAME, TEACHER_CACHE_NAME, ADMIN_CACHE_NAME]
        : [PARENT_CACHE_NAME];
  const done = Promise.all(targets.map((name) => caches.delete(name))).catch(() => {});
  if (event.waitUntil) event.waitUntil(done);
  done.finally(() => {
    if (event.ports && event.ports[0]) {
      try { event.ports[0].postMessage({ cleared: true }); } catch (_) {}
    }
  });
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
    const isSameOrigin = url.origin === self.location.origin;
    event.respondWith(
      caches.open(STATIC_CACHE_NAME).then(async (cache) => {
        const cached = await cache.match(request);
        const networkPromise = fetch(request, isSameOrigin ? { cache: "no-cache" } : undefined)
          .then((response) => {
            const cacheable = isSameOrigin
              ? Boolean(response && response.ok)
              : Boolean(response && (response.ok || response.type === "opaque"));
            if (cacheable) {
              cache.put(request, response.clone()).catch(() => {});
            }
            return response;
          })
          .catch(() => null);
        event.waitUntil(networkPromise);
        return cached || (await networkPromise) || new Response("Offline", { status: 503 });
      })
    );
    return;
  }

  // 2. Role-isolated HTML page navigations (/parent, /teacher, /): Network-First with own-role offline fallback
  if (url.origin === self.location.origin && request.mode === "navigate") {
    const roleCache = roleCacheForPath(url.pathname);
    const navKey = url.pathname === "/portal" ? "/parent" : url.pathname;
    event.respondWith(
      fetch(request, { cache: "no-store" })
        .then((response) => {
          // Only cache direct, non-redirected 200 responses into their own role cache
          if (roleCache && response && response.ok && !response.redirected
            && response.headers.get("X-Pems-Offline-Shell") === "public") {
            const clone = response.clone();
            caches.open(roleCache).then((cache) => cache.put(navKey, clone)).catch(() => {});
          }
          return response;
        })
        .catch(async () => {
          if (roleCache) {
            const cache = await caches.open(roleCache);
            const cached = await cache.match(navKey) || await cache.match(request);
            if (cached) return cached;
          }
          return buildOfflineFallbackResponse(navKey);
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
  const targetUrl = new URL((event.notification.data && event.notification.data.url) || "/parent", self.location.origin);
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      for (const client of clients) {
        try {
          const clientUrl = new URL(client.url);
          if (clientUrl.origin === targetUrl.origin && clientUrl.pathname === targetUrl.pathname && "focus" in client) {
            try {
              client.postMessage({ type: "PUSH_NOTIFICATION_CLICK", url: targetUrl.href });
            } catch (_) {}
            return client.focus();
          }
        } catch (_) {}
      }
      if (self.clients.openWindow) {
        return self.clients.openWindow(targetUrl.href);
      }
    })
  );
});

function urlBase64ToUint8Array(base64String) {
  const padding = "=".repeat((4 - (base64String.length % 4)) % 4);
  const base64 = (base64String + padding).replace(/-/g, "+").replace(/_/g, "/");
  const rawData = atob(base64);
  const outputArray = new Uint8Array(rawData.length);
  for (let i = 0; i < rawData.length; ++i) {
    outputArray[i] = rawData.charCodeAt(i);
  }
  return outputArray;
}

self.addEventListener("pushsubscriptionchange", (event) => {
  event.waitUntil((async () => {
    try {
      let appKey = event.oldSubscription && event.oldSubscription.options
        ? event.oldSubscription.options.applicationServerKey
        : null;
      if (!appKey) {
        const keyRes = await fetch("/api/parent/push/public-key", { credentials: "same-origin" });
        if (keyRes.ok) {
          const keyData = await keyRes.json().catch(() => ({}));
          if (keyData.public_key) {
            appKey = urlBase64ToUint8Array(keyData.public_key);
          }
        }
      }
      if (!appKey) return;

      const newSub = await self.registration.pushManager.subscribe({
        userVisibleOnly: true,
        applicationServerKey: appKey,
      });
      if (!newSub) return;

      const subJson = newSub.toJSON ? newSub.toJSON() : newSub;
      const parentRes = await fetch("/api/parent/push/subscribe", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        credentials: "same-origin",
        body: JSON.stringify({ subscription: subJson }),
      });
      if (parentRes.status === 401 || parentRes.status === 403) {
        await fetch("/api/teacher/push/subscribe", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          credentials: "same-origin",
          body: JSON.stringify({ subscription: subJson }),
        }).catch(() => {});
      }
    } catch (_) {}
  })());
});
