// PEMS Academy PWA Service Worker (Role-Isolated Offline Caches + Fast Static Cache + Web Push)
const STATIC_ASSET_VERSION = "20261216-parent-1";
const STATIC_CACHE_NAME = "pems-static-v9";
const PARENT_CACHE_NAME = "pems-parent-v9";
const TEACHER_CACHE_NAME = "pems-teacher-v9";
const ADMIN_CACHE_NAME = "pems-admin-v9";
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
  `/static/manifest.json?v=${STATIC_ASSET_VERSION}`,
  `/static/parent.min.css?v=${STATIC_ASSET_VERSION}`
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
    <h1>Couldn’t connect to PEMS</h1>
    <p>PEMS Academy ${roleLabel} could not connect right now. Check your connection or try again in a moment.</p>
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
    const useParentFallback = roleCache === PARENT_CACHE_NAME;
    const fallback = async () => {
      if (roleCache) {
        const cache = await caches.open(roleCache);
        const cached = await cache.match(navKey) || await cache.match(request);
        if (cached) return cached;
      }
      return buildOfflineFallbackResponse(navKey);
    };
    const network = fetch(request, { cache: "no-store" })
      .then(async (response) => {
        if (roleCache && response.ok && !response.redirected
          && response.headers.get("X-Pems-Offline-Shell") === "public") {
          const clone = response.clone();
          try {
            const cache = await caches.open(roleCache);
            await cache.put(navKey, clone);
          } catch (_) { /* A full cache must not stop navigation. */ }
        }
        if (useParentFallback && response.status >= 500) return fallback();
        return response;
      })
      .catch(fallback);
    if (useParentFallback) {
      // Return the saved shell promptly on slow mobile connections, while the
      // original request can still refresh the public shell in the background.
      let fallbackTimer;
      const quickFallback = new Promise((resolve) => {
        fallbackTimer = setTimeout(async () => {
          try {
            const cached = await (await caches.open(PARENT_CACHE_NAME)).match(navKey);
            if (cached) resolve(cached);
          } catch (_) { /* Keep waiting for the network when nothing is cached. */ }
        }, 2500);
      });
      event.waitUntil(network.then(() => undefined, () => undefined));
      event.respondWith(Promise.race([network, quickFallback]).finally(() => clearTimeout(fallbackTimer)));
    } else {
      event.respondWith(network);
    }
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

  // Always show the phone (tray) notification first. Then tell any open
  // parent portal tab so its in-app bell refreshes without a reload.
  const showInTray = self.registration.showNotification(payload.title, {
    body: payload.body,
    icon: "/static/icon-192.png",
    badge: "/static/favicon.png",
    tag: payload.tag || "pems-update",
    renotify: true,
    data: { url: payload.url || "/parent" }
  });
  const tellOpenParentTabs = self.clients.matchAll({ type: "window", includeUncontrolled: true })
    .then((clients) => {
      for (const client of clients) {
        try {
          const path = new URL(client.url).pathname;
          if (path === "/parent" || path === "/portal" || path === "/") {
            client.postMessage({ type: "PUSH_RECEIVED", tag: payload.tag || "" });
          }
        } catch (_) {}
      }
    })
    .catch(() => {});
  event.waitUntil(Promise.all([showInTray, tellOpenParentTabs]));
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  let targetUrl = new URL("/parent", self.location.origin);
  try {
    const requested = new URL(event.notification.data?.url || "/parent", self.location.origin);
    if (requested.origin === self.location.origin) targetUrl = requested;
  } catch (_) {}
  if (targetUrl.pathname === "/parent" || targetUrl.pathname === "/portal") {
    // An already-open browser can receive the message; a cold launch uses the query flag.
    targetUrl.searchParams.set("alerts", "1");
  }
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then((clients) => {
      for (const client of clients) {
        try {
          const clientUrl = new URL(client.url);
          const sameParentPortal = ["/parent", "/portal"].includes(clientUrl.pathname)
            && ["/parent", "/portal"].includes(targetUrl.pathname);
          if (clientUrl.origin === targetUrl.origin && (clientUrl.pathname === targetUrl.pathname || sameParentPortal)
            && "focus" in client) {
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
