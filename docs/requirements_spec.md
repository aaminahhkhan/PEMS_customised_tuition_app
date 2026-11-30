# PEMS ACADEMY — System Requirements & Feature Specification

## 1. Academy Overview
PEMS ACADEMY is a family-managed tuition academy where students sit together in a shared study hall. The app is tailored for Pakistani tuition operations with JazzCash/EasyPaisa payments, custom family fees, single-screen attendance, and shared mobile access for parents and students.

---

## 2. Updated Requirements & Decisions

### A. Attendance System (Single Activity Screen)
* **One-Screen Roll Call**: All enrolled students are displayed on one simple list.
* **One-Tap Marking**: Admins/teachers tap Present or Absent for each student on a single screen.
* **Absence Alerts**:
  * In-app notification sent immediately to the parent.
  * Free 1-click WhatsApp button to send a pre-filled absence text directly to the parent's phone.

### B. Custom Family Fee & Payment Rules
* **Custom Family Fee**: Admin enters the exact monthly fee for each family manually (no rigid packages).
* **Custom Due Dates**: Each family can have their own agreed fee date (e.g., 5th, 10th, 15th, or 20th of the month).
* **Payment Methods**:
  * **Cash in Hand**: Standard fee (no extra charge).
  * **JazzCash / EasyPaisa**: Admin can set an extra online fee (e.g., +Rs. 200 or +Rs. 500) automatically added to online invoices.
* **Fee Defaulter Reminders**:
  * Overdue status is currently disabled; stats, the fee ledger, and parent billing must report no overdue families.
  * If overdue mode is enabled later, evaluate only the current month's invoice against its custom due day, exclude zero-fee and paid families, and reset the due-day calculation each month.
  * A dedicated "Fee Defaulters" list and reminders can be enabled only with that future overdue mode.
* **Fee Vouchers**:
  * Digital online voucher inside the parent app.
  * Printable option available if a paper slip is needed.

### C. Subjects Management
* Each student profile tracks whether they study:
  * **All Subjects**, OR
  * **Specific Selected Subjects** (e.g., only Math and Physics).

### D. User Roles & Portals
* **Admin Portal (Web Version First)**:
  * Designed for desktop/laptop screens.
  * Student enrollment & family setup.
  * Custom fee setting and custom due date assignment.
  * Single-screen master attendance.
  * Fee collection (Cash, JazzCash, EasyPaisa) and defaulter tracking.
  * Broadcast announcements (holidays, rain updates).
* **Teacher Portal (Mobile-Friendly)**:
  * Post quizzes and enter test marks.
  * View student test reports.
  * No complex subject-teacher assignments needed.
* **Parent Portal (Mobile-Friendly)**:
  * View all enrolled kids under the family.
  * Check attendance and quiz/test reports.
  * View fee bill (Cash amount vs JazzCash/EasyPaisa amount with details).
  * Shared device "Kid Mode" with PIN protection.
* **Student Portal (Mobile-Friendly)**:
  * View their quizzes, test marks, and announcements.
  * Financial/fee data is hidden.

### E. Announcements & Communication
* **In-App Broadcasts (100% Free)**: Admin posts notices (e.g., "Academy closed tomorrow due to heavy rain") delivered directly inside the app.
* **Free WhatsApp Links**: No expensive paid WhatsApp API. Uses free `wa.me` links that open WhatsApp on the admin's phone with ready-made messages for absence alerts and fee reminders.
