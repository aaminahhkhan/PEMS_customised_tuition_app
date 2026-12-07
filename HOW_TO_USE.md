# PEMS ACADEMY — Complete Easy Guide (No Tech Knowledge Needed!)

Welcome to your complete academy management system! This guide explains how to use everything in simple, everyday language.

---

## 1. How to Start the App Anytime

You now have a 1-click icon on your **Windows Desktop** called:
👉 **`START PEMS ACADEMY.bat`**

Whenever you turn on your laptop:
1. Double-click **`START PEMS ACADEMY.bat`** on your Desktop.
2. A small black window will appear, and your browser will automatically open:
   🌐 **http://localhost:5000**
3. That's it! As long as the black window stays open, your academy system is running.

---

## 2. Daily Routine at the Academy

### A. Marking Daily Hall Attendance (Takes 20 Seconds!)
1. Open the **"Hall Attendance"** tab.
2. All active students appear on normal attendance days and are marked **Present** by default.
3. If 2 students did not show up, just click **Absent** next to their names.
4. Click the green **"Save Attendance"** button.
5. **Instant Absent WhatsApp Alert:** Next to any absent child, tap the green **WhatsApp** button to immediately send a ready-made absent text to the father/mother!
6. **Sundays are closed by default.** To open selected classes on a particular Sunday, go to **Settings → Custom Sunday Classes**, select the Sunday and classes, then save. You can remove a saved opening from the configured list.

### B. Collecting Fees (Cash vs JazzCash / EasyPaisa)
1. Go to the **"Fee Ledger & Defaulters"** tab.
2. Select **Cash**, **JazzCash**, or **EasyPaisa** for a family, then tick **Family paid** after payment is received. Cash has no surcharge; online payments use the surcharge configured in **Settings**.
3. If every active sibling has an individual fee and those fees add up to the family monthly fee, open the family with **View** and mark each sibling paid separately. Otherwise, use the family-level checkbox in the ledger. A family payment covers all siblings.
4. The parent portal displays partial payment and the remaining balance when some individually billed siblings have paid.
5. To enable individual student payment ticks on an existing Supabase database, run `docs/fee_invoice_student_migration.sql` once in the Supabase SQL Editor. Until then, family-level payment ticks remain available and the drawer displays the migration requirement.
6. **Overdue status is currently disabled.** The dashboard and parent billing show no overdue families until overdue mode is explicitly enabled.

### C. Adding a New Student or Sibling
1. Go to the **"Students & Siblings"** tab.
2. **For a brand new family:**
   * Click **"+ New Family Admission"**.
   * Type the guardian's name, phone number, custom monthly fee (e.g. Rs. 8,000), due day (1–31), student name, class (Nursery to 2nd Year), and subjects.
3. **For a sibling (brother/sister of an existing student):**
   * Find the existing family card -> Click **"Add Sibling"**.
   * Type the new child's name and class. Done! Both kids are now linked under the same family bill.
4. The compact family list shows the family name, fee, due day, and sibling count. Open **View** for family credentials and full sibling details; use each student's **Edit** and **Archive/Reactivate** controls as needed.

### D. Sending Announcements (Rain, Holidays, Exams)
1. Go to the **"Class Announcements"** tab.
2. Choose your audience:
   * **All Classes (Entire Academy)** for rain emergencies or holidays.
   * **Specific Class (e.g. Class 10 only)** for mock test schedules.
3. Type your message and click **"Broadcast Announcement"**.

### E. Quizzes & Tests
1. Go to the **"Quizzes & Tests"** tab.
2. Click **"+ Create New Quiz"** (Enter title, class, subject, total marks).
3. Type the marks for each student in that class and click **"Publish Marks"**.

---

## 3. How Parents Use the App on Their Mobile Phones

* Parents open: **`http://192.168.100.88:5000/parent`** (or your online link).
* They can tap **"Install App"** on their Android phone to put the **PEMS Academy icon on their home screen**!
* **Parent Login:** They enter their registered mobile number (e.g., `03009876543`).
* **Sibling Switcher:** They tap between their kids to see individual attendance and test marks.
* **Kid Mode (Safe Student Access):**
  * When a child uses the phone, the parent taps **"Student Mode"**.
  * The phone locks all fee and billing details.
  * To get back to the parent dashboard, the parent enters their 4-digit PIN: **`1234`**.

---

## 4. Everything is Saved Safely in the Cloud!
* Your database is hosted on **Supabase Cloud**, meaning your data is backed up online 24/7 at **zero cost ($0)**!

---

## 5. Server Secret Key for Parent Passwords (`PASSWORD_ENC_KEY`)

To protect parent passwords in the database while still letting Admin view and share them on WhatsApp, Render uses an environment variable called **`PASSWORD_ENC_KEY`**.

1. **Generate the key once** on your laptop (run this in PowerShell / Terminal with the project's Python):
   ```bash
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
2. **Copy the printed key** into Render Dashboard → **Environment** → **`PASSWORD_ENC_KEY`**.
3. **Back up the key offline immediately** (for example, in a password manager or a safe offline note).
4. **Important warning:** Do **not** lose or change `PASSWORD_ENC_KEY` after parents start logging in. If the key is lost, encrypted passwords become **unreadable** and Admin will not be able to reveal them or add siblings to migrated families.
5. **Do not change `SECRET_KEY`** on Render either — changing `SECRET_KEY` logs out every parent immediately.

For the full step-by-step update checklist (backups, SQL migrations, deploy, and login test), see **`docs/DEPLOYMENT_RUNBOOK.md`**.
