# PEMS ACADEMY — Complete System Requirements & Feature Specification

## 1. Academy Overview
**PEMS ACADEMY** is a family-managed tuition academy built for Pakistani tuition operations with multi-hall attendance, custom family & sibling fees, JazzCash online payments, class-targeted announcements, quizzes/test marks, Web Push notifications, and installable offline-capable Progressive Web Apps (PWAs) for **Parents**, **Teachers**, and **Admin**.

---

## 2. Branding, Theme & PWA Requirements

### A. Visual Identity
* **App Icon:** Centered studying-cat illustration on a warm cream background (`#f8f1e1`), exported to `static/icon-512.png`, `static/icon-192.png`, `static/apple-touch-icon.png`, and `static/favicon.png`.
* **Cohesive Theme (`static/pems-theme.css`):** Warm cream canvas (`#f8f1e1`), ivory cards (`#fffdf8`), sand borders (`#e6decb`), and slate-indigo primary buttons (`#4f5470` / `#3d425c`) across all portals, preserving semantic colors (emerald = Present/Paid, amber = Leave/Pending/JazzCash, rose = Absent).

### B. Three Installable PWAs
* **Parent Portal (`/parent`):** `static/manifest.json` (`id: "/parent"`, `PEMS ACADEMY` / `PEMS`, `standalone` + `display_override`, separated `any` and `maskable` icon entries).
* **Teacher Portal (`/teacher`):** `static/manifest-teacher.json` (`id: "/teacher"`, `PEMS Teacher`, `standalone` + `display_override`, separated `any` and `maskable` icon entries).
* **Admin Dashboard (`/`):** `static/manifest-admin.json` (`id: "/"`, `PEMS Admin`, `standalone` + `display_override`, `orientation: "any"` for tablet landscape support).
* **Staff Login (`/login`):** Links the appropriate manifest dynamically (`manifest-teacher.json` or `manifest-admin.json`).
* **Platform-Aware Install Guidance:**
  * Android/Desktop Chrome: Deferred `beforeinstallprompt` install banner + manual 3-dots fallback.
  * iOS Safari (16.4+): Step-by-step **Share (↑) → Add to Home Screen** guide (on both Parent and Teacher portals).
  * In-App Browsers (WhatsApp, Facebook, Instagram): Dedicated banner with 1-tap **Copy App Link** instructing parents to open in Safari/Chrome.
  * Standalone Safe Areas: `viewport-fit=cover` with `env(safe-area-inset-top)` and `env(safe-area-inset-bottom)` across mobile headers and bottom navigation bars.

### C. Role-Isolated Offline Support (`static/sw.js`)
* **Separate Role Caches:** `pems-parent-v4`, `pems-teacher-v4`, `pems-admin-v4`, and `pems-static-v4` (cleanup only evicts old `pems-*` caches).
* **No Cross-Role Fallbacks:** Offline `/teacher` and `/` never fall back to `/parent`; uncached offline pages show a branded PEMS *"You're Offline — Retry"* screen.
* **No Stale Auth HTML:** HTML routes return `Cache-Control: private, no-cache, must-revalidate`; `/api/*` returns `Cache-Control: private, no-store`; `sw.js` bypasses browser disk cache on navigations (`cache: "no-store"`) and never caches redirects.
* **Full Offline Parent Viewing:** Caches both family dashboard (`pems_parent_cache`) and per-child attendance/quiz details (`pems_child_cache_<id>`) in `localStorage`, auto-refreshes on `window.online`, and provides a Retry button if storage was evicted while offline.
* **Offline Banners & Clean Logout Purge:** All 3 portals show an offline status banner when disconnected, and explicit Logout awaits `CLEAR_PRIVATE_CACHE` (via `MessageChannel`) for that role before redirecting.

---

## 3. Attendance & Multi-Hall Roll Call Requirements

* **3-State Roll Call (`PRESENT` | `LEAVE` | `ABSENT`):**
  * Approved `LEAVE` (amber `L`) never lowers attendance percentage and never triggers Absent push alerts or WhatsApp Absent buttons.
  * Compatible with both native `LEAVE` DB constraints and legacy `[LEAVE]` marker fallback (with absent push alerts working on both paths).
* **Multi-Hall Operations & Teacher Defaults:**
  * Supports `Hall 1`, `Hall 2`, and custom halls managed in Admin.
  * `Khadija` opens to **Hall 1** by default; `Abdullah` opens to **Hall 2** by default; all teachers can switch freely between halls or view `All Halls`.
  * Live per-hall confirmation pills (`Taken`, `Partial`, `Not taken`, `Off`) in both Admin and Teacher portals.
* **Glitch-Free Live Sync & Performance:**
  * Optimistic pending-status locks + request sequence and save-timestamp guards ensure background polling (3s Teacher / 4s Admin) never overwrites a button the teacher just tapped.
  * Background polling pauses automatically when offline or when the tab/screen is hidden (`document.hidden`).
  * Fast student loading via pooled persistent HTTPS connections (`_sb_get`), parallel student + attendance fetches (`ThreadPoolExecutor`), 30-second auto-invalidating active-student cache, Roll-Call-first Admin startup, and parallel Halls + Attendance Teacher startup.
* **Friendly Teacher "Save Attendance" Reminders:**
  * **In-App Sticky Bar:** Automatically appears at the bottom of Teacher Portal whenever a hall is `Partial` (`saved > 0` and `unsaved > 0`), showing the unsaved count and a 1-tap **Save Now** button; hides automatically once fully saved.
  * **20-Minute Friendly Phone Ping:** Starts a 20-minute timer when a teacher toggles individual students; cancels silently if they click **Save Attendance** first; if any hall they touched is still `Partial` after 20 minutes, pings **only** that teacher's subscribed device(s).
* **Daily Teacher Attendance Reminder:**
  * Scheduled at **4:35 PM PKT (`16:35` UTC+5)** Mon–Sat plus Custom Sundays (configurable in Admin → Settings with enable toggle, time picker, and Test Ping).
  * Only marks today as sent after push delivery succeeds (`sent > 0`), preventing missed reminders on transient failures.
* **Roll Call Controls & Communication:**
  * Filtered-only save protection in Admin, 1-tap **Mark Filtered Leave**, Custom Sunday classes, Pakistan Standard Time (`Asia/Karachi`) date pickers, instant Absent Web Push alerts, 1-tap WhatsApp Absent alerts, and 1-tap `"Lene ajain"` pickup WhatsApp pill for Present students.

---

## 4. Custom Family Fees & Payment Requirements

* **Custom Family & Individual Sibling Billing:**
  * Admin sets custom monthly fees and due days (`1`–`31`) per family, plus optional per-student fees (`STUDENT` mode when active sibling fees sum to the family fee, rolling up to `PARTIALLY_PAID` / `PAID`).
* **Payment Methods:**
  * **Cash in Hand:** Base fee with zero surcharge.
  * **JazzCash Online:** Automatically adds Admin-configured `online_extra_fee` surcharge (EasyPaisa currently hidden in UI).
  * **Offline-Safe TID Submission:** Parent payment proof (`POST /api/parent/submit-payment`) uses PKT month/date, shows exact server errors, and preserves the entered TID with an inline unsent notice if submitted offline (no lost TID, no accidental duplicate replay).
* **Overdue Mode:** Disabled by default (`OVERDUE_MODE_ENABLED = False`); reports zero overdue families until explicitly enabled.
* **Automatic Fee Push Reminders:** Alternate-day reminders starting 5 days before each family's due day (`max(1, due_day - 5)`), stopping immediately once marked `PAID`, with Supabase-persisted sent log.

---

## 5. Parent Portal, Siblings, Notices & Quizzes

* **Seamless One-Time Login:** 180-day signed `HttpOnly` cookie (`SameSite=Lax`, `Secure` on HTTPS/Render) with `0ms` cached dashboard rendering. Deployments never log parents out as long as `SECRET_KEY` and `VAPID_*` remain unchanged.
* **Sibling Switching:** Race-free switching (`AbortController` + request sequence) with Retry UI on network failure and monthly attendance calendar + quiz marks per child.
* **Class-Filtered Notice Board:** Dashboard Notice Board displays only `"ALL"` announcements and notices targeting the family's active children's classes.
* **Notifications Bell & Push:**
  * Unified inbox for fee reminders, quiz results (`kind="quiz"` with indigo award icon), class announcements, and deduplicated absent alerts.
  * Accurate `Date.parse()` unread badge, HTML-escaped content, thread-locked history writes, and durable persistence verification (`502` on save failure, never false `201`).
  * Push nudge popup respects a 7-day "Maybe later" cooldown and never nags denied-permission users with a blocking modal on every visit.
* **Language Toggle:** Roman Urdu (default) and English switcher.
* **Copy & Visibility Rules:**
  * Student Mode ("Kid Mode") code preserved but hidden from Parent header for now.
  * Avoid `"Khata"`, `"Aap Ke Bache"`, `"Hazir"`/`"Ghair Hazir"`, `"Admin Dashboard"` login link, and fee-reminder wording on the notification opt-in prompt.
  * Class levels include `Nursery`, `Prep`, `Class 1`–`Class 8`, `Pre-9th`, `Class 9`, `Class 10`, `1st Year`, `2nd Year`.
* **Quizzes & Teacher Controls:** Create/edit/delete quizzes, upsert/clear student marks with remarks, push test results to parents, and allow teachers name-only edits (`PATCH /api/teacher/edit-names`) without exposing fees, phones, or passwords.

---

## 6. Security, Privacy & Testing Requirements

* **Authentication & Access Control:**
  * Staff auth protects Admin (`/`) and Teacher (`/teacher`) routes; Parent endpoints enforce `session["parent_family_id"]` ownership (preventing cross-family data access).
  * Gentle per-IP failed-login rate limiting on `/api/parent/login` (15 failures per 5 minutes); no default-password hint in UI.
  * Push `/unsubscribe` and `/test-self` strictly verify device endpoint ownership (preventing cross-family unsubscribes and SSRF relay).
  * Both Parent and Teacher logouts unsubscribe that device from Web Push (with bounded network timeouts so logout never hangs offline).
* **Database & Repository Hygiene:**
  * Row Level Security (RLS) enabled on all Supabase tables; backend uses server-side `SUPABASE_KEY` only; dedicated `push_subscriptions` table migration supported (`docs/push_subscriptions_and_indexes.sql`).
  * `.env`, `seed_data.py`, and runtime JSON files are strictly excluded via `.gitignore` and never committed to Git.
* **Automated Testing & Safe Local Dev:**
  * `test_app.py` (30 unit tests) runs fully isolated in temporary files with Supabase KV disabled during `TESTING=True`.
  * Local `python app.py` does not auto-start background push reminder loops unless `ENABLE_LOCAL_REMINDERS=1` is explicitly set (Render/Gunicorn production starts them automatically).
