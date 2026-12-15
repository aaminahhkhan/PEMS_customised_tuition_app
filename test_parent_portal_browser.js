// Requires Playwright and Chromium. All application APIs below are local fixtures.
const assert = require("node:assert/strict");
const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const { chromium, devices } = require("playwright");

const root = __dirname;
const html = fs.readFileSync(path.join(root, "templates/parent_portal.html"), "utf8")
  .replace(/{{ asset_version }}/g, "test")
  .replace(/{{ \(vapid_public_key or ''\) \| tojson }}/g, JSON.stringify("test-key"))
  .replace(/{{ \(push_enabled or false\) \| tojson }}/g, "true");
const dashboard = {
  family: { id: "demo", guardian_name: "Test Parent" },
  students: [{ id: "one", name: "Test Child One", class_level: "X" },
             { id: "two", name: "Test Child Two", class_level: "IX" }],
  fee_info: { month_year: "December 2026", base_fee: 1000, online_fee: 1100, status: "PENDING" },
  settings: { payment_methods: [{ id: "demo-wallet", code: "JAZZCASH", label: "Demo wallet",
    account_number: "DEMO-ONLY", account_title: "Demo Account", extra_fee: 100, enabled: true }] },
  announcements: [{ id: "notice", title: "Test notice", target_class: "ALL", message: "Fixture" }],
};
let cfg;
function reset(patch = {}) {
  cfg = { loginStatus: 200, sessionStatus: 200, detailsStatus: 200, pushStatus: 200, billing: true,
    loginDelay: 0, sessionDelay: 0, inboxDelay: 0, signoutStatus: 200, signoutDelay: 0, signoutRevoked: false, hits: {}, registered: false, ...patch };
}
reset();
function reply(res, status, data) {
  res.writeHead(status, { "Content-Type": "application/json", "Cache-Control": "no-store" });
  res.end(JSON.stringify(data));
}
const server = http.createServer((req, res) => {
  const url = new URL(req.url, "http://localhost");
  const p = url.pathname;
  cfg.hits[p] = (cfg.hits[p] || 0) + 1;
  if (p === "/parent" || p === "/portal") {
    res.writeHead(200, { "Content-Type": "text/html", "X-Pems-Offline-Shell": "public" });
    return res.end(html);
  }
  if (p === "/api/parent/session" && url.searchParams.get("check") === "1") {
    return reply(res, cfg.signoutRevoked ? 401 : 200, { signed_in: !cfg.signoutRevoked });
  }
  if (p === "/api/parent/login" || p === "/api/parent/session") {
    const login = p.endsWith("login");
    const status = login ? cfg.loginStatus : cfg.sessionStatus;
    return setTimeout(() => reply(res, status, status === 200 ? {
      ...dashboard, fee_info: { ...dashboard.fee_info, status: cfg.billing ? "PENDING" : "UNAVAILABLE" }
    } : { error: "Fixture failure" }), login ? cfg.loginDelay : cfg.sessionDelay);
  }
  if (p === "/api/parent/logout") {
    return setTimeout(() => reply(res, cfg.signoutStatus,
      cfg.signoutStatus === 200 ? { success: true } : { error: "Fixture failure" }), cfg.signoutDelay);
  }
  if (p === "/api/parent/push/unsubscribe") return reply(res, 200, { success: true });
  if (p === "/api/parent/notifications") return setTimeout(() => reply(res, 200, {
    notifications: [
      ...(cfg.newAlert ? [{ title: "New test alert", body: "Fixture", created_at: "2026-12-09T05:00:00Z" }] : []),
      { title: "Test alert", body: "Fixture", created_at: "2026-12-08T05:00:00Z" }]
  }), cfg.inboxDelay);
  if (p.endsWith("/details")) return reply(res, cfg.detailsStatus, cfg.detailsStatus === 200 ? {
    scores: [{ marks_obtained: 9, quizzes: { title: p.includes("/two/") ? "Child 2 score" : "Child 1 score", total_marks: 10 } }],
    attendance: []
  } : { error: "Fixture failure" });
  if (p === "/api/parent/push/status") {
    return reply(res, cfg.pushStatus, { subscribed: cfg.registered, enabled: true, public_key: "test-key" });
  }
  if (p === "/api/parent/push/subscribe") {
    cfg.registered = true;
    return reply(res, 201, { success: true });
  }
  if (p === "/api/parent/push/test-self") return reply(res, 200, { sent: 1 });
  if (p === "/sw.js" || p.startsWith("/static/")) {
    const file = p === "/sw.js" ? "static/sw.js" : p.slice(1);
    const type = ({ ".js": "application/javascript", ".css": "text/css", ".json": "application/manifest+json", ".png": "image/png" })[path.extname(file)];
    if (type && fs.existsSync(path.join(root, file))) {
      res.writeHead(200, { "Content-Type": type, "Cache-Control": "no-cache" });
      return res.end(fs.readFileSync(path.join(root, file)));
    }
  }
  reply(res, 404, {});
});
function visible(page, selector) { return page.locator(selector).waitFor({ state: "visible" }); }
function hidden(page, selector) { return page.locator(selector).waitFor({ state: "hidden" }); }
async function contains(page, selector, expected) {
  await page.waitForFunction(([sel, str]) => document.querySelector(sel)?.textContent.includes(str), [selector, expected]);
}
async function run() {
  await new Promise(r => server.listen(0, "127.0.0.1", r));
  const origin = `http://127.0.0.1:${server.address().port}`;
  const browser = await chromium.launch({
    executablePath: process.env.PEMS_CHROMIUM_EXECUTABLE || undefined,
    args: process.env.PEMS_CHROMIUM_EXECUTABLE ? ["--no-sandbox", "--disable-dev-shm-usage"] : []
  });
  const contexts = [];
  try {
    async function fixture({ marker = false, permission = "denied", device = "Pixel 7", query = "", serviceWorkers = "block", failBrowserSubscribe = false } = {}) {
      const context = await browser.newContext({ ...devices[device], serviceWorkers });
      contexts.push(context);
      await context.route("**/*", r => r.request().url().startsWith(origin) ? r.continue() : r.abort());
      const page = await context.newPage();
      page.setDefaultTimeout(9000);
      const errors = [];
      page.on("pageerror", e => errors.push(e.message));
      await page.addInitScript(({ marker, permission, serviceWorkers, failBrowserSubscribe }) => {
        window.pemsTestFailBrowserSubscribe = failBrowserSubscribe;
        localStorage.setItem("pems_lang", "en");
        if (marker) localStorage.setItem("pems_parent_logged_in", "1");
        let current = sessionStorage.getItem("pems-fixture-permission") || permission;
        Object.defineProperty(Notification, "permission", { get: () => current });
        window.pemsSetPermission = (value) => { current = value; sessionStorage.setItem("pems-fixture-permission", value); };
        window.pemsPermissionRequests = 0;
        Notification.requestPermission = async () => {
          window.pemsPermissionRequests++;
          current = "granted";
          sessionStorage.setItem("pems-fixture-permission", current);
          return current;
        };
        if (serviceWorkers === "block") {
          const sub = { endpoint: "https://push.example/device", options: {},
            toJSON: () => ({ endpoint: "https://push.example/device", keys: { p256dh: "fixture", auth: "fixture" } }) };
          let saved = current === "granted" ? sub : null;
          const registration = { active: true, pushManager: {
            getSubscription: async () => saved, subscribe: async () => {
              if (window.pemsTestFailBrowserSubscribe) throw new DOMException("fixture browser failure", "AbortError");
              return saved = sub;
            }
          } };
          Object.defineProperty(navigator, "serviceWorker", { value: {
            register: async () => registration, ready: Promise.resolve(registration),
            getRegistration: async () => registration,
            addEventListener(type, fn) { (window.pemsSwListeners ||= {})[type] = fn; }
          } });
        }
      }, { marker, permission, serviceWorkers, failBrowserSubscribe });
      await page.goto(origin + "/parent" + query);
      return { page, context, errors };
    }

    reset({ loginStatus: 401, loginDelay: 750 });
    let f = await fixture();
    await f.page.locator("#login-phone").fill("03000000000");
    await f.page.locator("#login-password").fill("test-password");
    await f.page.locator("#parent-login-submit").click();
    assert.equal(await f.page.locator("#parent-login-submit").isDisabled(), true);
    await f.page.evaluate(() => document.querySelector("#parent-login-form").requestSubmit());
    await contains(f.page, "#parent-login-error", "Check your registered");
    assert.equal(cfg.hits["/api/parent/login"], 1);
    cfg.loginStatus = 200;
    cfg.billing = false;
    cfg.inboxDelay = 900;
    await f.page.locator("#parent-login-submit").click();
    await visible(f.page, "#view-parent-dashboard");
    await visible(f.page, "#parent-billing-warning");
    await hidden(f.page, "#parent-online-payment");
    await f.page.getByRole("button", { name: "Notifications History" }).click();
    await contains(f.page, "#parent-notifications-list", "Test alert");
    assert.equal(cfg.hits["/api/parent/notifications"], 1);
    await f.page.getByRole("button", { name: "Close notifications" }).click();
    await contains(f.page, "#child-quiz-list", "Child 1 score");
    await f.page.getByRole("button", { name: /Test Child Two/ }).click();
    await contains(f.page, "#child-quiz-list", "Child 2 score");
    cfg.detailsStatus = 502;
    await f.page.getByRole("button", { name: /Test Child One/ }).click();
    await visible(f.page, "#parent-child-refresh");
    await contains(f.page, "#child-quiz-list", "Child 1 score");
    assert.deepEqual(f.errors, []);
    await f.context.close();
    console.log("PASS: mobile login feedback, one request per submit, billing degradation, deduplicated bell, sibling cache");

    reset({ sessionStatus: 502 });
    f = await fixture({ marker: true });
    await visible(f.page, "#splash-offline-retry");
    await hidden(f.page, "#view-login");
    cfg.sessionStatus = 200;
    await f.page.locator("#splash-offline-retry button").click();
    await visible(f.page, "#view-parent-dashboard");
    await hidden(f.page, "#modal-push-nudge");
    await contains(f.page, "#push-banner-title", "Notifications are blocked");
    cfg.sessionDelay = 1600;
    const reopenStart = Date.now();
    await f.page.reload();
    await visible(f.page, "#view-parent-dashboard");
    const cachedMs = Date.now() - reopenStart;
    assert.ok(cachedMs < 1300, `cached dashboard took ${cachedMs}ms and should beat the delayed server`);
    await hidden(f.page, "#view-login");
    console.log(`PASS: cached dashboard visible in ${cachedMs}ms with a 1600ms server delay (local test)`);
    await visible(f.page, "#pwa-install-btn");
    const install = await f.page.evaluate(() => {
      const e = new Event("beforeinstallprompt", { cancelable: true });
      e.prompt = () => document.body.dataset.installCalled = "yes";
      e.userChoice = Promise.resolve({ outcome: "accepted" });
      return window.dispatchEvent(e);
    });
    assert.equal(install, false);
    await f.page.locator("#pwa-install-btn").click();
    await hidden(f.page, "#pwa-install-banner");
    assert.equal(await f.page.locator("body").getAttribute("data-install-called"), "yes");
    assert.deepEqual(f.errors, []);
    await f.context.close();
    console.log("PASS: returning parent retries without signing in, denied alerts stay quiet, install uses browser prompt");

    reset();
    f = await fixture({ marker: true, permission: "default" });
    await visible(f.page, "#push-banner-btn");
    assert.equal(await f.page.locator("#modal-push-nudge").count(), 0);
    assert.equal(cfg.hits["/api/parent/push/subscribe"] || 0, 0);
    await f.page.locator("#push-banner-btn").click();
    await contains(f.page, "#push-status-on", "Notifications are on for this phone");
    await hidden(f.page, "#push-optin-banner");
    assert.equal(cfg.hits["/api/parent/push/subscribe"], 1);
    assert.equal(cfg.hits["/api/parent/push/test-self"] || 0, 0);
    assert.equal(await f.page.locator("#parent-phone-test-btn").count(), 0);
    await f.page.reload();
    await f.page.waitForFunction(() => document.querySelector("#view-parent-dashboard") &&
      !document.querySelector("#view-parent-dashboard").classList.contains("hidden"));
    await hidden(f.page, "#push-optin-banner");
    assert.equal(cfg.hits["/api/parent/push/test-self"] || 0, 0);
    assert.equal(cfg.hits["/api/parent/push/subscribe"], 1);
    await f.context.close();
    console.log("PASS: no popup or diagnostic alert; enabling registers the phone and reopening stays quiet");

    reset();
    f = await fixture({ marker: true, permission: "default", failBrowserSubscribe: true });
    await visible(f.page, "#push-banner-btn");
    await f.page.locator("#push-banner-btn").click();
    await contains(f.page, "#push-banner-body", "Chrome couldn’t register this phone");
    assert.equal(cfg.hits["/api/parent/push/subscribe"] || 0, 0);
    await f.page.evaluate(() => { window.pemsTestFailBrowserSubscribe = false; });
    await f.page.locator("#push-banner-btn").click();
    await contains(f.page, "#push-status-on", "Notifications are on for this phone");
    assert.equal(cfg.hits["/api/parent/push/subscribe"], 1);
    await contains(f.page, "#pwa-install-btn", "How to install");
    await f.page.locator("#pwa-install-btn").click();
    await visible(f.page, "#parent-install-help");
    assert.deepEqual(f.errors, []);
    await f.context.close();
    console.log("PASS: Chrome failure is identified without a server call; Retry recovers; install help is inline");

    reset({ pushStatus: 503 });
    f = await fixture({ marker: true, permission: "granted" });
    await contains(f.page, "#push-banner-title", "Couldn’t turn on notifications");
    await hidden(f.page, "#modal-push-nudge");
    cfg.pushStatus = 200;
    await f.page.locator("#push-banner-btn").click();
    await contains(f.page, "#push-status-on", "Notifications are on for this phone");
    assert.deepEqual(f.errors, []);
    await f.context.close();
    console.log("PASS: existing permission with server failure gets Retry instead of a permission popup");

    reset();
    f = await fixture({ marker: true, permission: "default", device: "iPhone 13", query: "?alerts=1" });
    await visible(f.page, "#view-parent-dashboard");
    await contains(f.page, "#ios-guide-title", "Install PEMS App on iPhone");
    await visible(f.page, "#ios-install-guide");
    await hidden(f.page, "#modal-push-nudge");
    await contains(f.page, "#parent-notifications-list", "Test alert");
    assert.equal(new URL(f.page.url()).search, "");
    assert.deepEqual(f.errors, []);
    await f.context.close();
    console.log("PASS: iPhone-style browser gets install-first instructions; notification deep link opens inbox");

    reset({ signoutStatus: 503, signoutDelay: 700 });
    f = await fixture({ marker: true });
    await visible(f.page, "#view-parent-dashboard");
    const signout = f.page.locator("#parent-signout-trigger");
    await signout.click();
    await visible(f.page, "#parent-signout-dialog");
    assert.equal(await f.page.evaluate(() => document.activeElement.id), "parent-signout-cancel");
    assert.equal(cfg.hits["/api/parent/logout"] || 0, 0);
    await f.page.locator("#parent-signout-cancel").click();
    await hidden(f.page, "#parent-signout-dialog");
    await signout.click();
    await f.page.keyboard.press("Escape");
    await hidden(f.page, "#parent-signout-dialog");
    assert.equal(cfg.hits["/api/parent/logout"] || 0, 0);

    await signout.click();
    await f.context.setOffline(true);
    await f.page.locator("#parent-signout-confirm").click();
    await contains(f.page, "#parent-signout-error", "offline");
    assert.equal(cfg.hits["/api/parent/logout"] || 0, 0);
    await f.context.setOffline(false);

    await f.page.locator("#parent-signout-confirm").click();
    await contains(f.page, "#parent-signout-progress", "Signing out");
    assert.equal(await f.page.locator("#parent-signout-confirm").isDisabled(), true);
    assert.equal(await f.page.locator("#parent-signout-cancel").isDisabled(), true);
    await f.page.keyboard.press("Escape");
    await visible(f.page, "#parent-signout-dialog");
    await contains(f.page, "#parent-signout-error", "Couldn’t confirm sign-out");
    assert.equal(cfg.hits["/api/parent/logout"], 1);
    assert.equal(await f.page.evaluate(() => localStorage.getItem("pems_parent_logged_in")), "1");
    await hidden(f.page, "#view-login");

    cfg.signoutStatus = 200;
    await f.page.locator("#parent-signout-confirm").click();
    await hidden(f.page, "#parent-signout-dialog");
    await visible(f.page, "#view-login");
    await hidden(f.page, "#view-parent-dashboard");
    await contains(f.page, "#parent-signout-success", "signed out on this device");
    assert.equal(await f.page.evaluate(() => localStorage.getItem("pems_parent_logged_in")), null);
    assert.equal(cfg.hits["/api/parent/logout"], 2);
    assert.deepEqual(f.errors, []);
    await f.context.close();
    console.log("PASS: sign-out confirmation, cancel and Escape, offline message, single request, failure retry, and signed-out confirmation");

    reset({ signoutStatus: 503, signoutRevoked: true });
    f = await fixture({ marker: true });
    await visible(f.page, "#view-parent-dashboard");
    await f.page.locator("#parent-signout-trigger").click();
    await f.page.locator("#parent-signout-confirm").click();
    await contains(f.page, "#parent-signout-success", "signed out on this device");
    await hidden(f.page, "#view-parent-dashboard");
    assert.equal(cfg.hits["/api/parent/logout"], 1);
    assert.equal(cfg.hits["/api/parent/session"], 2);
    assert.deepEqual(f.errors, []);
    await f.context.close();
    console.log("PASS: when the logout response fails but the session was revoked, the portal verifies and exits");

    reset({ signoutDelay: 7100 });
    f = await fixture({ marker: true });
    await visible(f.page, "#view-parent-dashboard");
    await f.page.locator("#parent-signout-trigger").click();
    await f.page.locator("#parent-signout-confirm").click();
    await contains(f.page, "#parent-signout-success", "signed out on this device");
    assert.equal(cfg.hits["/api/parent/logout"], 1);
    assert.equal(cfg.hits["/api/parent/session"], 1);
    await f.context.close();
    console.log("PASS: sign-out can succeed even if Render replies after the old 6.5-second limit");

    // Full parent cycle: not allowed -> allowed -> turned off again -> allowed again.
    reset();
    f = await fixture({ marker: true, permission: "default" });
    await visible(f.page, "#push-banner-btn");
    await contains(f.page, "#push-banner-title", "Turn on notifications");
    await hidden(f.page, "#push-status-on");
    await f.page.waitForTimeout(400);
    assert.equal(await f.page.evaluate(() => window.pemsPermissionRequests), 0, "no popup without a tap");
    await f.page.locator("#push-banner-btn").click();
    await contains(f.page, "#push-status-on", "Notifications are on for this phone");
    await hidden(f.page, "#push-optin-banner");
    assert.equal(await f.page.evaluate(() => window.pemsPermissionRequests), 1);
    // Bell shows the phone status too.
    await f.page.getByRole("button", { name: "Notifications History" }).click();
    await contains(f.page, "#notif-modal-push-status", "This phone gets PEMS alerts");
    await f.page.evaluate(() => closeModal("modal-parent-notifications"));
    // Parent turns notifications off in settings (reset to ask), then comes back to the app.
    await f.page.evaluate(() => {
      window.pemsSetPermission("default");
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await visible(f.page, "#push-optin-banner");
    await contains(f.page, "#push-banner-title", "Turn on notifications");
    await hidden(f.page, "#push-status-on");
    await f.page.locator("#push-banner-btn").click();
    assert.equal(await f.page.evaluate(() => window.pemsPermissionRequests), 2, "popup opens again after turning off");
    await contains(f.page, "#push-status-on", "Notifications are on for this phone");
    await hidden(f.page, "#push-optin-banner");
    // Parent blocks notifications in settings: banner explains how to allow, green line goes away.
    await f.page.evaluate(() => {
      window.pemsSetPermission("denied");
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await contains(f.page, "#push-banner-title", "Notifications are blocked");
    await hidden(f.page, "#push-status-on");
    await hidden(f.page, "#push-banner-btn");
    // Parent allows again in settings and returns: quietly back on, no extra popup.
    await f.page.evaluate(() => {
      window.pemsSetPermission("granted");
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await contains(f.page, "#push-status-on", "Notifications are on for this phone");
    await hidden(f.page, "#push-optin-banner");
    assert.equal(await f.page.evaluate(() => window.pemsPermissionRequests), 2);
    // An alert arriving while the portal is open refreshes the bell without a reload.
    const inboxBefore = cfg.hits["/api/parent/notifications"] || 0;
    cfg.newAlert = true;  // server now has a newer alert than the one already seen
    await f.page.evaluate(() => window.pemsSwListeners.message({ data: { type: "PUSH_RECEIVED", tag: "fixture" } }));
    await f.page.waitForFunction(() => !document.querySelector("#parent-notif-badge").classList.contains("hidden"));
    assert.equal(await f.page.locator("#parent-notif-badge").textContent(), "1");
    assert.ok((cfg.hits["/api/parent/notifications"] || 0) > inboxBefore, "bell reloaded after a push");
    assert.deepEqual(f.errors, []);
    await f.context.close();
    console.log("PASS: banner until allowed, green status once saved, banner + popup return after turning off, bell refreshes on push");

    reset();
    f = await fixture({ serviceWorkers: "allow" });
    const cdp = await f.context.newCDPSession(f.page);
    await cdp.send("Browser.grantPermissions", { origin, permissions: ["notifications"] });
    let registrationId;
    cdp.on("ServiceWorker.workerRegistrationUpdated", ({ registrations }) => {
      for (const registration of registrations) if (!registration.isDeleted) registrationId = registration.registrationId;
    });
    await cdp.send("ServiceWorker.enable");
    await f.page.evaluate(() => navigator.serviceWorker.ready);
    for (let i = 0; i < 20 && !registrationId; i++) await f.page.waitForTimeout(100);
    assert.ok(registrationId, "actual service worker registered");
    await cdp.send("ServiceWorker.deliverPushMessage", {
      origin, registrationId, data: JSON.stringify({ title: "Device fixture", body: "Outside the portal", tag: "pems-browser-test", url: "/parent" })
    });
    await f.page.waitForFunction(async () => {
      const reg = await navigator.serviceWorker.ready;
      return (await reg.getNotifications({ tag: "pems-browser-test" })).some(n => n.title === "Device fixture");
    });
    assert.deepEqual(f.errors, []);
    console.log("PASS: a synthetic push reaches the real Chromium service worker and creates a browser notification");

    await f.page.evaluate(() => {
      window.pemsTold = new Promise(resolve => {
        navigator.serviceWorker.addEventListener("message", e => {
          if (e.data?.type === "PUSH_RECEIVED") resolve(e.data.tag);
        });
        setTimeout(() => resolve("timeout"), 6000);
      });
    });
    await cdp.send("ServiceWorker.deliverPushMessage", {
      origin, registrationId, data: JSON.stringify({ title: "Second fixture", body: "Portal open", tag: "pems-open-tab", url: "/parent" })
    });
    assert.equal(await f.page.evaluate(() => window.pemsTold), "pems-open-tab");
    console.log("PASS: real service worker shows the tray alert and tells the open portal tab to refresh its bell");
  } finally {
    for (const c of contexts) await c.close().catch(() => {});
    await browser.close();
  }
}
run().catch(error => { console.error(error); process.exitCode = 1; }).finally(() => server.close());
