# PEMS Academy — Tuition Management App (PWA)

A web application and installable Progressive Web App (PWA) built to run day-to-day operations at **PEMS Academy**, replacing paper attendance registers and manual WhatsApp fee tracking.

Built with **Flask**, **Supabase (PostgreSQL)**, and **vanilla JS + Tailwind CSS** so parents, teachers, and admins can install it directly onto Android and iPhone home screens without an app store.

---

## Live Links & Demo
- **Production App (Render):** `https://pems-academy.onrender.com`
  - Admin Dashboard: `/ ` (redirects to `/login`)
  - Parent Mobile App (PWA): `/parent` (alias `/portal`)
  - Teacher Multi-Hall Portal (PWA): `/teacher`
  - Health / Keep-Alive Endpoint: `/health`
- **Static Demo:**
  - Admin Dashboard: [aaminahhkhan.github.io/pems_demo/](https://aaminahhkhan.github.io/pems_demo/)
  - Parent Mobile App: [aaminahhkhan.github.io/pems_demo/parent.html](https://aaminahhkhan.github.io/pems_demo/parent.html)
  - Teacher Portal: [aaminahhkhan.github.io/pems_demo/teacher.html](https://aaminahhkhan.github.io/pems_demo/teacher.html)

---

## Screenshots *(sample demo data)*

### Admin Dashboard
[![Admin Dashboard demo screenshot](docs/screenshots/admin_dashboard.png)](https://aaminahhkhan.github.io/pems_demo/)

### Parent Mobile App & Teacher Portal
<table>
  <tr>
    <td align="center"><b>Parent App (PWA)</b></td>
    <td align="center"><b>Teacher Multi-Hall Portal</b></td>
  </tr>
  <tr>
    <td><a href="https://aaminahhkhan.github.io/pems_demo/parent.html"><img src="docs/screenshots/parent_portal.png" alt="Parent Mobile App demo screenshot" width="320"></a></td>
    <td><a href="https://aaminahhkhan.github.io/pems_demo/teacher.html"><img src="docs/screenshots/teacher_portal.png" alt="Teacher Portal demo screenshot" width="320"></a></td>
  </tr>
</table>

---

## 1. Tech Stack & Hosting
- **Backend:** Python 3.11.6, Flask (`>=3.0.0`), Gunicorn (`--workers 1 --threads 8 --timeout 60`), `requests` (persistent connection pool), `pywebpush` (`>=2.0.0` VAPID Web Push), `cryptography` (`>=42.0.0` Fernet encryption)
- **Database:** Supabase (PostgreSQL accessed server-side via PostgREST + `service_role`/secret API key; Row Level Security enabled on all tables with zero public anon access)
- **Frontend:** Server-rendered Jinja2 HTML templates, Tailwind CSS (Play CDN), FontAwesome 6.4, custom theme stylesheet (`static/pems-theme.css`), vanilla JavaScript, Web App Manifests, Service Worker (`static/sw.js`)
- **Hosting & Uptime:** Render Free Tier (`render.yaml` / `Procfile`) + UptimeRobot HTTP(S) monitor pinging `/health` every 5 minutes (100% uptime, prevents free-tier cold starts and ensures scheduled reminders run on time)
- **Timezone:** All academy-facing dates, months, and reminder schedules use **Pakistan Standard Time (`PKT`, UTC+5)**.

---

## 2. Repository & File Map

| File | Purpose |
|---|---|
| `app.py` | Complete Flask backend: staff & parent authentication, all REST APIs, Supabase PostgREST client with connection pooling & TTL caching, gzip compression, Web Push engine, and scheduled reminder workers. |
| `templates/index.html` | Admin Management Dashboard (Attendance Roll Call, History & Custom Sundays, Halls, Families & Admissions, Fee Ledger, Announcements & Templates, Quizzes, Settings). |
| `templates/parent_portal.html` | Parent & Student Mobile PWA (login, seamless session upgrade, platform/browser detection for Android/iPhone/WhatsApp, install & push opt-in flow, fee status & JazzCash proof submission, sibling switcher, monthly attendance calendar, quiz scores, notices, notification bell inbox, Kid Mode). |
| `templates/teacher_portal.html` | Teacher Multi-Hall Mobile PWA (live attendance roll call by hall/date, student/family name edits, quiz creation & score entry, daily attendance push reminders & inbox). |
| `templates/login.html` | Staff login page (Admin & per-teacher accounts). |
| `static/sw.js` | Service Worker (served from `/sw.js` with `Service-Worker-Allowed: /`): Stale-While-Revalidate for static/CDN assets, Network-First with offline fallback for navigations, Web Push `push` & `notificationclick` handlers, and `CLEAR_PRIVATE_CACHE` logout handler. |
| `static/manifest.json` | Parent PWA manifest (`id: "/parent"`, `start_url: "/parent"`, `scope: "/"`, `display: "standalone"`, separate `any` and `maskable` icons). |
| `static/manifest-teacher.json` | Teacher PWA manifest (`start_url: "/teacher"`). |
| `static/manifest-admin.json` | Admin PWA manifest (`start_url: "/"`). |
| `static/pems-theme.css` | Cozy cream & slate-lavender theme overrides. |
| `static/icon-192.png`, `icon-512.png`, `apple-touch-icon.png`, `favicon.png` | Verified PNG icons (`192×192`, `512×512`, `180×180`, `64×64`). |
| `docs/supabase_schema.sql` | Base Supabase database schema (8 core tables + RLS). |
| `docs/fee_invoice_student_migration.sql` | Optional per-student fee invoice migration. |
| `docs/push_subscriptions_and_indexes.sql` | Dedicated `push_subscriptions` table (with RLS) + 9 PostgreSQL performance indexes (applied in production). |
| `render.yaml` / `Procfile` | Render deployment configuration & Gunicorn command. |
| `test_app.py` | Unit test suite (`unittest`) covering fees, attendance, custom Sundays, halls, quizzes, staff auth, and push reminders. |

---

## 3. Portals & Core Features

### Admin Dashboard (`/`)
- **Daily Roll Call & History:** Mark `PRESENT`, `LEAVE`, or `ABSENT` per student or by class/hall filter. Class-wise attendance history reports and Custom Sunday class scheduling.
- **Halls & Seating:** Create, rename, or delete halls and bulk-assign students.
- **Families & Admissions:** Manage sibling groups under a single family account, generate readable 8-character passwords (`XXXX-XXXX`), view per-family login & push subscription badges (`✓ Logged in`, `🔔 Subscribed`), and send clean formatted login credentials on WhatsApp in 1 tap.
- **Fee Ledger:** Track monthly Cash and JazzCash fees (with configurable online surcharge), per-student or whole-family payment marking, partial payment roll-up, past-month history, manual & automatic alternate-day due-date push reminders (starts 5 days before `custom_due_day`, stops when paid).
- **Notices & Quizzes:** Broadcast announcements to `ALL` or selected classes with editable quick templates; create quizzes and enter marks + teacher remarks.
- **Settings:** Configure online fee surcharge, JazzCash account details, daily Teacher Attendance Reminder time (PKT) with 1-click Test Ping & error reporting, and Custom Sunday schedules.

### Teacher Portal (`/teacher`)
- Individual password-protected teacher accounts (`TEACHER_ACCOUNTS`); attendance records automatically store `marked_by`.
- Live multi-hall attendance roll call + per-hall completion status (`DONE`, `PARTIAL`, `NOT_TAKEN`, `NO_CLASS`).
- Restricted name-editing endpoint (`/api/teacher/edit-names` — can only edit student/guardian names, never fees, phones, or passwords).
- Quiz creation and marks entry.
- Daily attendance push reminders with self-healing subscription verification on open.

### Parent Mobile App (`/parent`)
- Installable PWA with **180-day persistent `HttpOnly` session cookie** (one-time login) and **English / Roman Urdu** toggle.
- Instant 0ms cached dashboard render on repeat opens with a gentle background sync indicator (`"Connecting to PEMS Academy..."`) if Render takes >1.2s.
- Monthly color-coded attendance calendar (green = Present, yellow = Leave, red = Absent), quiz scores with teacher remarks, academy notices, and an in-app notification bell inbox.
- Monthly fee card (Cash vs. JazzCash), 1-tap JazzCash number copy, and Transaction ID (TID) payment proof submission.
- Smart platform/browser onboarding & push notification flow for Android, iPhone, and WhatsApp in-app browsers.

---

## 4. Authentication & Security Model

### Staff Authentication (`enforce_staff_auth` in `app.py`)
- All Admin & Teacher pages and `/api/*` routes are protected by `@app.before_request` (`enforce_staff_auth`).
- **Roles:**
  - `admin`: full access to all routes.
  - `teacher`: restricted to `/teacher`, `GET/POST /api/attendance`, `GET /api/attendance/hall-status`, `GET /api/halls`, `GET /api/students`, `/api/quizzes*`, and `/api/teacher/*`.
- Password verification uses constant-time `hmac.compare_digest`.
- Programmatic admin endpoint `/api/admin/create-family-student` requires `X-Admin-Token` matching `ADMIN_TOKEN`.

### Parent & Student Authentication
- `POST /api/parent/login`:
  - Requires a valid phone number (normalized to at least 7 digits, matched against the family's phone list) and a **non-empty** password verified via constant-time `hmac.compare_digest` (case-insensitive for mobile typing convenience).
  - Sets `session["parent_family_id"]` in a signed Flask cookie (`HttpOnly=True`, `SameSite=Lax`, `Secure=True` on Render/HTTPS, `permanent_session_lifetime=180 days`, backed by fixed `SECRET_KEY` in Render Environment Variables).
  - **Strips `password`** from both `family` and `students` in all parent/student API responses.
  - **Zero plaintext passwords in `localStorage`:** only `pems_parent_logged_in = "1"` and the password-stripped dashboard cache are stored client-side. Existing parents from older versions who had `pems_parent_auth` in `localStorage` are **silently upgraded** on their first open (one final login to mint the `HttpOnly` cookie, then `pems_parent_auth` is permanently deleted).
- **Per-Family Authorization (`_require_parent_family_id`):**
  - `GET /api/parent/session`, `POST /api/parent/submit-payment`, `GET /api/parent/notifications`, `POST /api/parent/push/subscribe`, `POST /api/parent/push/status`, `POST /api/parent/push/unsubscribe`, and `GET /api/student/<id>/details` all verify the signed `parent_family_id` session cookie (or staff session where allowed).
  - Unauthenticated requests return `401`; cross-family requests return `403`.
- **Logout Hygiene:** `POST /api/parent/logout` clears the session cookie, unsubscribes the device's push endpoint, clears parent `localStorage`, and sends `CLEAR_PRIVATE_CACHE` to the Service Worker.
- **XSS Protection:** Dynamic student names, quiz titles/remarks, and notices are HTML-escaped via `escapeHtml()` before insertion into `innerHTML`.

---

## 5. PWA, Install & Web Push Flow (Android & iPhone)

### Platform & Browser Detection (`detectPlatformEnv()` in `parent_portal.html`)
1. **In-App Browsers (WhatsApp, Facebook, Instagram, Messenger, TikTok, Snapchat, Line, Android WebView):**
   - Shows a dedicated amber banner instructing Android users to tap **⋮ → Open in Chrome** and iPhone users to tap the **Safari/Compass icon (or ••• → Open in Safari)**, plus a 1-tap **Copy App Link** button.
2. **iPhone / iPad in Safari (not installed yet):**
   - Shows a single unified blue card with 4 arrow steps: **Share (↑) → Add to Home Screen → Open PEMS from Home Screen icon → Enable Notifications**.
   - Never shows misleading "Open in Chrome" messaging on iOS.
3. **iPhone / iPad in Chrome/Firefox (not installed yet):**
   - Explains that iPhone notifications require Safari → Add to Home Screen, with a 1-tap **Copy Link for Safari** button.
4. **iPhone / iPad Installed App (Standalone mode, iOS 16.4+):**
   - Hides the install guide, respects iPhone notch/Dynamic Island via `viewport-fit=cover` + `env(safe-area-inset-top)`, and shows the **Enable Notifications** button & modal (triggered strictly on user tap).
5. **Android Chrome / Desktop Chrome:**
   - Shows the **Install App** banner (native `beforeinstallprompt` 1-tap prompt + 3-dots fallback) until installed, plus the **Enable Notifications** prompt.

### Real Database Verification & Self-Healing Subscriptions
- On **every visit** (for both Parents via `/api/parent/push/status` and Teachers via `/api/teacher/push/status`), the app checks:
  1. `Notification.permission` (`default`, `granted`, `denied`), **and**
  2. Whether the browser's current `PushSubscription.endpoint` is actually stored in Supabase and matches the server's current `VAPID_PUBLIC_KEY`.
- **Skipped / Not asked yet:** banner + popup re-appear on every visit until enabled and confirmed saved in Supabase.
- **Granted, but expired/missing in DB or stale VAPID key:** silently unsubscribes stale key (if needed), re-subscribes, and saves to Supabase automatically with zero user taps. If saving fails, keeps the Enable button visible for retry.
- **Denied:** shows platform-specific re-enable steps (iPhone Settings → Notifications → PEMS vs. Android Chrome lock/tune icon → Permissions → Notifications → Allow).

### Push Notification Triggers
| Event | Recipients | Behavior |
|---|---|---|
| **Announcement posted** (`POST /api/announcements`) | All or targeted classes | Concurrent delivery to all family devices; skips duplicate `parent_notif_history` writes (inbox reads `announcements` table directly). |
| **Manual Fee Reminder** (`POST /api/fees/send-reminder`) | Single family or all unpaid | Sends push + records in Supabase `parent_notif_history` + returns delivery counts & any error details. |
| **Auto Fee Reminders** (`run_due_date_auto_reminders`) | Unpaid families within 5 days of `custom_due_day` | Runs alternate days until paid; logged in Supabase `fee_reminder_log`. |
| **Student Marked Absent** (`POST /api/attendance`) | Parent of newly absent student | Fires in background thread only when a student transitions to `ABSENT` on today's PKT date (avoids duplicate alerts on edits). |
| **Quiz Marks Saved** (`POST /api/quizzes/<id>/scores`) | Parents of scored students | Fires in background thread with student name, marks/total, and quiz title. |
| **Daily Teacher Attendance Reminder** | All subscribed teachers | Fires once daily (Mon–Sat & Custom Sundays) at configured PKT time (default `16:35`). |
| **Staff diagnostic push** (`POST /api/parent/push/test-self`) | Registered teacher device | Available to the Teacher Portal. Enabling Parent Portal notifications does not send a test alert. |

- **Expired Devices (`HTTP 404` / `410`):** Automatically pruned from Supabase on delivery failure.
- **`VAPID_EMAIL`:** Automatically normalized with `mailto:` prefix if omitted; must be a real email domain (not `.local`) for Apple APNs (`web.push.apple.com`) to accept iOS pushes.

---

## 6. Database Schema & Persistence Map (Supabase)

### Primary Relational Tables (`docs/supabase_schema.sql` + `docs/push_subscriptions_and_indexes.sql`)
- `families` (`id`, `guardian_name`, `guardian_phone` UNIQUE, `address`, `custom_monthly_fee`, `custom_due_day`, `parent_pin`, `password`, `created_at`)
- `students` (`id`, `family_id` FK, `name`, `class_level`, `school_name`, `subjects_mode`, `selected_subjects`, `hall_name`, `custom_monthly_fee`, `is_active`, `password`, `created_at`)
- `attendance` (`id`, `attendance_date`, `student_id` FK, `status` in `PRESENT`/`ABSENT`/`LEAVE`, `marked_by`, `created_at`, UNIQUE `(attendance_date, student_id)`)
- `fee_invoices` (`id`, `family_id` FK, `student_id` FK nullable, `month_year`, `due_date`, `base_fee`, `online_surcharge`, `total_online_fee` generated, `status`, `payment_method`, `transaction_ref`, `paid_at`, `created_at`)
- `quizzes` & `quiz_scores`
- `announcements` (`id`, `title`, `message`, `target_class`, `created_at`)
- `academy_settings` (`id=1`, `online_extra_fee`, JazzCash/EasyPaisa details)
- `push_subscriptions` (`id`, `family_id` FK, `endpoint` UNIQUE, `p256dh`, `auth`, `subscription` JSONB, `created_at`, `updated_at`) — atomic per-device upserts (no read-modify-write race conditions); auto-detected at runtime with backward-compatible fallback merge for legacy subscriptions.

### Supabase KV Store (`announcements` where `target_class = '__SYS_STORE__'`)
All secondary app state is persisted in Supabase so **zero operational data is lost on Render redeploys or restarts**:
- `parent_notif_history`, `parent_activity`, `fee_reminder_log`
- `teacher_push_subscriptions`, `teacher_reminder_settings`, `teacher_reminder_log`, `teacher_notif_history`
- `sunday_schedule`, `halls`, `announcement_templates`
- *(All public announcement queries filter `target_class=neq.__SYS_STORE__`.)*

### Performance Indexes (`docs/push_subscriptions_and_indexes.sql`)
- `idx_push_subscriptions_family_id`, `idx_students_family_id`, `idx_students_active_class`, `idx_attendance_student_date`, `idx_attendance_date`, `idx_fee_invoices_family_month`, `idx_fee_invoices_month`, `idx_quiz_scores_student_id`, `idx_announcements_target_created`.

---

## 7. Complete API Route Inventory

| Group | Method & Path | Auth Required | Purpose |
|---|---|---|---|
| **Pages** | `GET /`, `/parent`, `/portal`, `/teacher`, `/login`, `/logout`, `/sw.js`, `/health` | `/` = Admin, `/teacher` = Teacher/Admin, others public | Serve portals, auth pages, service worker, and health/cron ping. |
| **Parent** | `POST /api/parent/login`, `GET /api/parent/session`, `POST /api/parent/logout` | Public login; Cookie for session | Parent authentication & 180-day session refresh. |
| **Parent** | `GET /api/student/<id>/details` | Parent (own family) or Staff | Student attendance calendar (366 days), quiz scores, class notices. |
| **Parent** | `GET /api/parent/notifications`, `POST /api/parent/submit-payment` | Parent (own family) | Bell inbox & JazzCash TID proof submission. |
| **Parent Push** | `GET /api/parent/push/public-key`, `POST /api/parent/push/status`, `POST /api/parent/push/subscribe`, `POST /api/parent/push/unsubscribe` | Public key is public; all others require Parent/Staff session | VAPID key, DB verification, subscribe/unsubscribe. |
| **Teacher** | `PATCH /api/teacher/edit-names`, `GET /api/teacher/notifications`, `POST /api/teacher/push/status`, `POST /api/teacher/push/subscribe`, `POST /api/teacher/push/unsubscribe` | Teacher or Admin | Name edits, teacher inbox, teacher push lifecycle. |
| **Shared Staff** | `GET/POST /api/attendance`, `GET /api/attendance/hall-status`, `GET /api/halls`, `GET /api/students`, `GET/POST /api/quizzes`, `PATCH/DELETE /api/quizzes/<id>`, `POST /api/quizzes/<id>/scores`, `DELETE /api/quizzes/<id>/scores/<sid>` | Teacher or Admin | Attendance roll call & quiz grading. |
| **Admin Only** | `GET /api/stats`, `GET/POST /api/families`, `PATCH/DELETE /api/families/<id>`, `POST /api/students`, `PATCH/DELETE /api/students/<id>`, `GET /api/attendance/history`, `GET /api/fees`, `POST /api/fees/mark-paid`, `POST /api/fees/receive-cash`, `POST /api/fees/approve-online`, `POST /api/fees/send-reminder`, `POST /api/fees/run-auto-reminders`, `GET/POST /api/announcements`, `DELETE /api/announcements/<id>`, `GET/POST /api/announcement-templates`, `PATCH/DELETE /api/announcement-templates/<id>`, `GET/POST/DELETE /api/sunday-schedule`, `POST/PATCH/DELETE /api/halls`, `POST /api/halls/assign`, `GET/POST /api/settings`, `GET/POST /api/teacher-reminder-settings`, `POST /api/teacher-reminder/send-now` | Admin | Full academy administration. |
| **Admin Token** | `POST /api/admin/create-family-student` | `X-Admin-Token` header | Scripted family/student onboarding. |

---

## 8. Performance, Caching & Reliability
- **HTTP Connection Pooling:** Shared `requests.Session` (`pool_connections=20, pool_maxsize=20`) reuses TLS connections to Supabase.
- **Parallel Queries:** `/api/parent/login`, `/api/parent/session`, `/api/student/<id>/details`, and `/api/stats` run independent Supabase reads concurrently via `ThreadPoolExecutor`; parent login activity recording runs in a background thread.
- **In-Memory TTL Cache:** `academy_settings` (120s), top announcements (30s), and `student_invoice_schema_ready` (3600s), invalidated immediately on admin writes.
- **Compression & Headers:** Automatic Gzip compression (level 5) on HTML/JSON/CSS/JS responses ≥ 1 KB (~75–80% smaller payloads), `Cache-Control: public, max-age=86400` on `/static/*`, `private, no-store` on `/api/*`, `no-cache, no-store, must-revalidate` on `/sw.js`.
- **Service Worker (`pems-static-v3` / `pems-offline-v3`):** Stale-While-Revalidate for `/static/*` and CDN assets; Network-First for HTML navigations; no cross-family private API caching.
- **Scheduled Reminders & Gunicorn Deduplication:** Single-worker (`--workers 1 --threads 8`) plus `fcntl.flock` lock ensures only one process runs the background reminder thread, and `/health` (pinged every 5 minutes by UptimeRobot) safely triggers throttled async reminder checks so reminders never miss even after restarts.

---

## 9. Known Trade-Offs & Notes for External Auditors
Being transparent so any auditor can evaluate accurately:
1. **Family passwords stored in plaintext in `families.password`:** Intentional product requirement so the academy admin can view and re-send a parent's login password over WhatsApp in 1 tap. Passwords are never exposed in parent/student API responses or `localStorage`, and are compared with `hmac.compare_digest`.
2. **CDN dependencies (`cdn.tailwindcss.com` & FontAwesome 6.4):** Chosen for zero-build-step simplicity. Cached by the Service Worker after first visit (`Stale-While-Revalidate`), though compiling a static Tailwind CSS bundle would further improve first-ever cold load time on slow 3G connections.
3. **System KV storage inside `announcements` (`__SYS_STORE__`):** Used to persist lightweight JSON config/logs (halls, Sunday schedules, teacher subs, logs) without requiring extra schema migrations. Push subscriptions for parents already use a dedicated `push_subscriptions` table; migrating teacher push subscriptions and notification history to dedicated tables is a clean future step if scale grows past a few hundred families.
4. **Monolithic architecture (`app.py` + single-file HTML templates):** Everything lives in `app.py` and 4 HTML templates for fast solo iteration. Splitting into Flask Blueprints would improve maintainability as features grow.
5. **No CSRF tokens on staff form/API POSTs:** Mitigated partially by `SameSite=Lax` cookies and JSON `Content-Type` on API endpoints; adding explicit CSRF protection is a reasonable future hardening item.
6. **Test suite note:** 23/24 tests in `test_app.py` run fully offline; `test_dashboard_write_endpoints_validate_and_forward_payloads` makes one unmocked `requests.get` to `SUPABASE_URL` when posting a class-targeted announcement if `push_subscriptions.json` is non-empty.

---

## 10. Environment Variables & Running Locally

### Required Environment Variables (`.env` locally / Render Environment)
```env
SUPABASE_URL=https://your-project-ref.supabase.co
SUPABASE_KEY=your-supabase-service-role-or-secret-key
SECRET_KEY=fixed-long-random-secret-key
PASSWORD_ENC_KEY=fernet-key-generated-below
ADMIN_PASSWORD=your-admin-password
TEACHER_ACCOUNTS=Name1:Pass1,Name2:Pass2
VAPID_PUBLIC_KEY=your-vapid-public-key
VAPID_PRIVATE_KEY=your-vapid-private-key
VAPID_EMAIL=mailto:your-real-email@example.com
```
*(Important: `SECRET_KEY` must stay fixed in Render — changing it logs out every parent and staff user. `VAPID_EMAIL` must use a real email domain, not `.local`, for iOS Apple Push delivery.)*

#### Generating & Backing Up `PASSWORD_ENC_KEY`
`PASSWORD_ENC_KEY` encrypts family/student passwords at rest (Fernet symmetric encryption) so Admin can still reveal and share them while plaintext is gradually retired. Generate a fresh key once with:
```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```
- **Back up this key offline immediately** (e.g., in a password manager or encrypted offline backup).
- **Never lose or rotate `PASSWORD_ENC_KEY` without migrating first:** losing it makes all encrypted passwords unreadable by Admin (and prevents adding siblings to already-migrated families until restored).
- Never commit `PASSWORD_ENC_KEY` to Git or print it in server logs.
- See [docs/DEPLOYMENT_RUNBOOK.md](docs/DEPLOYMENT_RUNBOOK.md) for the full production rollout checklist.

### Local Setup & Testing
```bash
git clone https://github.com/aaminahhkhan/PEMS_customised_tuition_app.git
cd PEMS_customised_tuition_app
pip install -r requirements.txt
python app.py
```

Run tests:
```bash
python -m unittest test_app.py -v
```

### Database Setup (Supabase SQL Editor)
1. Run `docs/supabase_schema.sql` (initial tables + RLS).
2. Run `docs/fee_invoice_student_migration.sql` (optional per-student fee marking).
3. Run `docs/push_subscriptions_and_indexes.sql` (dedicated `push_subscriptions` table + 9 speed indexes; idempotent and non-destructive).

---

## Developers
- **Amina Khan** ([@aaminahhkhan](https://github.com/aaminahhkhan))
- **Abdullah Khan** ([@kyoka-aizen-exe](https://github.com/kyoka-aizen-exe))
