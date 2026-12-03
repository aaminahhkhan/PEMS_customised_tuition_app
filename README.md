# PEMS Academy — Tuition Management App

A web and installable PWA built to run day-to-day operations at PEMS Academy (45+ families, 80+ students across multiple halls), replacing paper attendance registers and manual WhatsApp fee tracking.

Built with Flask, Supabase, and vanilla JS/Tailwind so parents, teachers, and admins can install it straight onto their phones without going through an app store.

## Live Demo *(fictional sample data — runs in browser, no backend)*
- **Admin Dashboard:** [aaminahhkhan.github.io/pems_demo/](https://aaminahhkhan.github.io/pems_demo/)
- **Parent Mobile App:** [aaminahhkhan.github.io/pems_demo/parent.html](https://aaminahhkhan.github.io/pems_demo/parent.html) *(demo credentials pre-filled — just click Login)*
- **Teacher Portal:** [aaminahhkhan.github.io/pems_demo/teacher.html](https://aaminahhkhan.github.io/pems_demo/teacher.html)

## Screenshots *(sample demo data)*

### Admin Dashboard
![Admin Dashboard](docs/screenshots/admin_dashboard.png)

### Parent Mobile App & Teacher Portal
<table>
  <tr>
    <td align="center"><b>Parent App (PWA)</b></td>
    <td align="center"><b>Teacher Multi-Hall Portal</b></td>
  </tr>
  <tr>
    <td><img src="docs/screenshots/parent_portal.png" alt="Parent Mobile App" width="320"></td>
    <td><img src="docs/screenshots/teacher_portal.png" alt="Teacher Portal" width="340"></td>
  </tr>
</table>

## What It Does

### Admin Dashboard (`/`)
- **Daily Roll Call & History:** Mark Present, Leave, or Absent per student or by class filter (e.g. giving a specific class a day off without touching other classes). Includes separate class-wise registers and custom Sunday scheduling.
- **Halls & Seating:** Create halls and move students individually or in bulk.
- **Families & Admissions:** Manage sibling groups under one family account, track which families have logged in or enabled push notifications, and send login details over WhatsApp in one tap.
- **Fee Ledger:** Track monthly Cash and JazzCash fees with past-month history, custom per-family due dates, and alternate-day automatic push reminders starting 5 days before the due date (stops once marked paid).
- **Notices & Quizzes:** Broadcast announcements to all classes or selected classes with editable quick templates, plus quiz score sheets with teacher remarks.

### Teacher Portal (`/teacher`)
- Individual password-protected teacher accounts (attendance records automatically log which teacher marked them).
- Date picker and live multi-hall roll call with Present / Leave / Absent toggles.
- Quiz creation and marks entry for any class.

### Parent App (`/parent`)
- Installable PWA with one-time login (stays signed in on the device) and English / Roman Urdu toggle.
- Monthly color-coded attendance calendar (green = Present, yellow = Leave, red = Absent), quiz scores, academy notices, and an in-app notification inbox.
- Monthly fee summary with Cash vs. JazzCash details and 1-tap account number copy.
- Web Push notifications for announcements and reminders.

## Tech Stack
- **Backend:** Python, Flask, Gunicorn, `pywebpush`
- **Database:** Supabase (PostgreSQL via PostgREST)
- **Frontend:** HTML, Tailwind CSS, vanilla JavaScript, Service Worker / PWA manifests
- **Hosting:** Render

## Running Locally

1. Clone the repo and install dependencies:
   ```bash
   git clone https://github.com/aaminahhkhan/PEMS_customised_tuition_app.git
   cd PEMS_customised_tuition_app
   pip install -r requirements.txt
   ```

2. Create a `.env` file in the project root:
   ```env
   SUPABASE_URL=your_supabase_project_url
   SUPABASE_KEY=your_supabase_publishable_key
   SECRET_KEY=any_random_secret_string
   ADMIN_PASSWORD=your_admin_password
   TEACHER_ACCOUNTS=Name1:Pass1,Name2:Pass2
   VAPID_PUBLIC_KEY=your_vapid_public_key
   VAPID_PRIVATE_KEY=your_vapid_private_key
   VAPID_EMAIL=mailto:admin@example.com
   ```

3. Run the app or test suite:
   ```bash
   python app.py
   python -m unittest test_app.py -v
   ```

## Developers
- **Amina Khan** ([@aaminahhkhan](https://github.com/aaminahhkhan))
- **Abdullah Khan** ([@kyoka-aizen-exe](https://github.com/kyoka-aizen-exe))
