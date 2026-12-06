# PEMS Academy — Requirements, Rules & Change Log

A persistent log of all product requirements, UX/copy rules, bug fixes, and security hardening implemented across the **PEMS Academy** Admin, Teacher, and Parent portals.

---

## 1. Branding, Theme & App Icons
- **Custom App Icon:** Centered studying-cat illustration on a warm cream background (`#f8f1e1`) with seamlessly blended top marks and enlarged eyes, exported to `static/icon-512.png`, `static/icon-192.png`, `static/apple-touch-icon.png`, and `static/favicon.png`.
- **Cohesive Theme (`static/pems-theme.css`):** Warm cream canvas (`#f8f1e1`), ivory cards (`#fffdf8`), sand borders (`#e6decb`), and cat slate-indigo primary controls (`#4f5470` / `#3d425c`) across all 4 pages while preserving high-contrast semantic colors (green = Present/Paid, amber = Leave/Pending/JazzCash, rose = Absent).
- **Installable PWAs (all 3 portals):**
  - Parent App (`static/manifest.json` → `PEMS ACADEMY` / `PEMS`, `/parent`)
  - Admin App (`static/manifest-admin.json` → `PEMS Admin`, `/`)
  - Teacher App (`static/manifest-teacher.json` → `PEMS Teacher`, `/teacher`)
- **Offline Caching (`static/sw.js`):** Network-First caching with cache fallback so online always loads the latest theme/code and offline shows the cached cozy theme, last saved parent dashboard data, and a subtle *"Offline — showing last saved data"* indicator.

---

## 2. Attendance & Multi-Hall Roll Call
- **3-State Attendance (`Present` | `Leave` | `Absent`):**
  - Added `LEAVE` (yellow/amber `L`) across Admin Roll Call, Teacher Portal, Class-Wise History, and Parent Calendar.
  - Approved `LEAVE` never lowers attendance percentage and never triggers Absent alerts or WhatsApp Absent buttons.
  - Stored permanently in Supabase with automatic legacy-constraint compatibility (`[LEAVE]` marker fallback).
- **Filtered-Only Save Protection:** When a class filter (e.g. `Class 10`) or student search is active in Admin Roll Call, clicking **Save Attendance** only saves the filtered students and leaves all other classes untouched.
- **1-Tap Whole-Class Chutti:** Added **Mark Filtered Leave** button in Admin Roll Call for marking an entire filtered class as `Leave` in one click.
- **Per-Hall Taken / Not Taken Confirmation:** Live status pills (`Hall 1: Taken (saved/total · Teacher)`, `Partial`, or `Not taken`) shown in both **Admin Roll Call** and **Teacher Portal**, updating automatically via live sync and clickable to switch halls.
- **Default Halls per Teacher (Still Switchable):**
  - `Khadija` opens to **Hall 1** by default.
  - `Abdullah` opens to **Hall 2** by default.
  - All teachers can still switch freely between Hall 1, Hall 2, or All Halls.
- **Teacher Portal Date Picker:** Teachers can pick any date to view, mark, or update hall attendance (defaults to today).
- **Compact Mobile Roll Call & Decluttered Admin Header:**
  - Single slim Admin top bar with inline desktop stats pill and 1-word tabs (`Attendance`, `Halls`, `Families`, `Fees`, `Notices`, `Quizzes`, `Settings`) — zero multi-line wrapping or horizontal scrollbar.
  - Compact 2×2 mobile filter grid on Roll Call so students appear immediately without long scrolling.
- **1-Tap `"Lene ajain"` Pickup WhatsApp Pill:** Shown cleanly on Present students in both **Admin Roll Call** and **Teacher Portal**, pre-filling WhatsApp with `Lene ajain`.
- **Class `Pre-9th`:** Included between `Class 8` and `Class 9` across backend and all dropdowns.

---

## 3. Parent Portal UX & Copy Rules
- **Zero-Flash One-Time Login:** Returning parents bypass the login screen immediately (0ms cached dashboard + cat splash while refreshing in the background). Saved login is never cleared on temporary server/network hiccups — only on `401`/`404` or explicit Logout.
- **Clean Logout Unsubscribe:** Tapping **Logout** unsubscribes that specific phone from Web Push (`/api/parent/push/unsubscribe`) so logged-out devices immediately stop receiving alerts while other family phones remain subscribed.
- **Install & Notification Opt-In:**
  - Animated slow-floating **Install** and **Allow** buttons for better visibility.
  - Automatic **"Turn On Notifications"** popup dialog on open for parents who haven't enabled notifications yet (plus blocked-browser help, WhatsApp in-app browser Chrome hint, and a backup enable button inside the 🔔 Bell modal).
- **Student Mode:** Hidden from Parent Portal header for now (code preserved for future use).
- **Payment Details:** **JazzCash only** for now (EasyPaisa hidden in Parent Portal, Admin Settings, and WhatsApp fee messages).
- **Copy Preferences:**
  - No `"Khata"`, no `"Aap Ke Bache"`, no `"Hazir"`/`"Ghair Hazir"`, no `"Admin Dashboard"` link on login, no fee-reminder wording on the notification opt-in prompt.
  - WhatsApp login message: short & simple English, no internal family name, no iPhone instructions, includes install steps and *"Please do not share your password with anyone."*
  - Stripped `(solo)` suffix from single-student family names in Supabase.

---

## 4. Families, Fees & Admin Controls
- **Parent Login & Push Adoption Tracking:**
  - Live `✓ Logged In: X / N` and `🔔 Subscribed: Y / N` summary pills in **Families** — clickable to toggle filters directly (synced with the status dropdown), plus per-family status badges.
  - Persisted permanently in Supabase (`__SYS_STORE__` KV rows, hidden from public announcements) so counts and push subscriptions survive Render redeploys.
- **Fees Tab Clickable Pills:** Replaced the redundant status dropdown with clickable **`Pending`** and **`Paid (Rs. X)`** filter pills.
- **Clear (`×`) Search Buttons:** Inline 1-tap clear (`×`) button on search inputs in **Attendance**, **Families**, and **Fees**.
- **Alternate-Day Automatic Fee Push Reminders:** Starts **5 days before** each family's due date (`max(1, due_day - 5)`), sends every **alternate day** (1-day skip), stops immediately once marked `PAID`, and persists its sent-date log in Supabase so redeploys never send duplicates.

---

## 5. Teacher Daily Attendance Reminders & Notifications Inbox
- **Daily Teacher Attendance Push Reminder:**
  - Teachers can tap **Allow** in the Teacher Portal to subscribe to daily attendance pings (stored permanently in Supabase).
  - Default schedule: **4:35 PM Pakistan Time (`16:35` UTC+5)**, Mon–Sat plus Custom Sundays.
  - Editable in **Admin → Settings** (enable/disable toggle, time picker, subscribed teacher count, and **Send Test Ping** button).
- **Teacher Notifications Inbox (🔔 Bell):** Bell icon with unread badge in Teacher Portal header displaying past attendance reminders and academy announcements.
- **Teacher Search & Name-Only Edit:** Teachers can search by student/family/class (with 1-tap `×` clear) and edit **only** Student Name & Family Name via `PATCH /api/teacher/edit-names` — zero fee, phone, password, or admin details exposed.

---

## 6. Security, Deployment & Portfolio
- **Row Level Security (RLS):** Enabled RLS on all 8 Supabase tables with zero public `anon` policies; verified live that the old publishable key returns `0` rows across all 8 tables. Backend uses server-side Secret key (`SUPABASE_KEY`) in Render Environment Variables only (never exposed to browser/frontend).
- **Clean Git History:** Verified 0 commits containing `.env`, keys, passwords, or runtime JSON files across all commits and remotes (`origin` & `upstream`).
- **24/7 Uptime & Portfolio:** Deployed on Render Free tier with UptimeRobot 5-minute `/health` monitoring; updated `README.md` with human-written overview and fake-data screenshots (`docs/screenshots/`).

---

## 7. Reliability, PWA, Performance & Security Upgrades (Latest)
- **Parent Portal Data Accuracy & Offline Resilience:**
  - Filtered Parent Dashboard **Academy Notice Board** by the family's active children's classes (`ALL` + matching classes) so other classes' notices never push a child's notices off the dashboard.
  - Fixed rapid sibling-switching race condition (`AbortController` + request sequence) and added visible Retry UI on network failure.
  - Added per-child offline caching (`pems_child_cache_<id>`) in `localStorage` so attendance calendars and quiz scores render offline too (and clear on Logout).
  - Added automatic background session refresh on `window.online` reconnect, offline Retry UI on `#view-splash`, and offline TID preservation on JazzCash payment submission.
  - Fixed PKT (`UTC+5`) timezone consistency on parent payment submission, overdue checks, absence windows, and Teacher/Admin date pickers (`Asia/Karachi`).
  - Added 7-day "Maybe later" cooldown on the push nudge modal and stopped auto-popping blocking modals for users with `denied` permission.
- **Notification History & Push Hardening:**
  - Tagged quiz score pushes as `kind="quiz"` (indigo award icon instead of fee receipt icon), deduplicated absent alerts, added `_notif_history_lock`, fixed `Date.parse()` unread badge comparisons, and escaped all notification/Kid Mode HTML.
  - Scoped `/api/parent/push/unsubscribe` and `/api/parent/push/test-self` to the authenticated caller's registered endpoints.
  - Made `upsert_push_subscription()` verify durable persistence and return `502` on save failure (no false `201`).
  - Fixed absent push notifications on the legacy DB constraint fallback path.
  - Fixed daily 4:35 PM teacher reminder so it only marks today as sent after push delivery actually succeeds (`sent > 0`).
  - Added bounded network timeouts on Parent and Teacher logout, plus Teacher push unsubscribe on Teacher Logout.
- **Role-Isolated PWA & Multi-Portal Offline (`static/sw.js` + Manifests):**
  - Split navigation caches into `pems-parent-v4`, `pems-teacher-v4`, `pems-admin-v4`, and `pems-static-v4` with branded per-role offline fallback pages (never falling back to `/parent` for staff) and `MessageChannel`-awaited cache wipes on logout.
  - Fixed `notificationclick` to route/focus the exact target portal path (`/parent` vs `/teacher`).
  - Added `Cache-Control: private, no-cache, must-revalidate` on HTML routes and `cache: "no-store"` in `sw.js` navigations; added explicit `id`, `display_override`, separated `any`/`maskable` icon entries, tablet `orientation: "any"` on Admin manifest, `<link rel="manifest">` on `/login`, and iPhone `viewport-fit=cover` safe-area padding on Admin mobile nav.
- **Glitch-Free Roll Call, Friendly Save Reminders & Speed Boost:**
  - Fixed Teacher & Admin roll call button flicker by locking pending tapped statuses and ignoring stale 3s/4s polls that started before the latest save completed; paused polling when offline or tab is hidden.
  - Added cute sticky floating **"Save Attendance"** reminder bar on Teacher Portal when a hall is `Partial`, plus an automatic **20-minute friendly push ping** to that specific teacher if any hall they started marking is still `Partial` after 20 minutes.
  - Boosted Admin & Teacher student loading speed via pooled `_sb_get()` connections, parallel student + attendance fetches, 30s auto-invalidating active-student cache, Roll-Call-first Admin startup, and parallel Halls + Attendance Teacher startup.
- **Security, Git Hygiene & Test Suite (`30/30` passing):**
  - Added gentle per-IP login rate limiting on `/api/parent/login` and removed `(default: 123456)` from the password placeholder.
  - Isolated `test_app.py` (30 tests) from workspace JSON files and live Supabase KV (`_supabase_kv_enabled()` returns `False` in `TESTING`), and guarded local `python app.py` background reminder loops behind `ENABLE_LOCAL_REMINDERS=1`.
  - Added `seed_data.py` to `.gitignore` and cleaned it from local Git history.
