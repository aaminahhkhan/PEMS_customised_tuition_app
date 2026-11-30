# PEMS ACADEMY — Build 1 Specification & Requirements

## 1. Academy Profile
* **Academy Name:** PEMS ACADEMY
* **Class Levels:** Prep to Second Year (Prep, Nursery, KG, Class 1 to 8, 9th, 10th / Matric, 1st Year, 2nd Year / Inter).
* **Setup:** Single combined study hall where all students sit together.
* **Management Structure:** Family-run administration (family members manage together as admins; simple workflow for teachers).

---

## 2. Core Architecture & Tech Stack

### A. Database (Safe Digital Storage)
* **Role:** Secure filing cabinet storing all families, students, attendance, fee records, quizzes, marks, and announcements.
* **Database Choice:** Lightweight, super-fast, and reliable (SQLite for easy local development and backups, or PostgreSQL/Supabase for cloud access).

### B. Admin Global Settings
* **Online Payment Extra Fee:** Default is set to **Rs. 200**, fully editable by Admin in Settings at any time (e.g., change to Rs. 300, Rs. 500, or Rs. 0).
* **Payment Accounts:** Admin enters and edits their JazzCash and EasyPaisa account numbers and account titles.

---

## 3. Detailed Functions by Role & User Use Cases

```
                                ┌─────────────────────────┐
                                │       PEMS ACADEMY      │
                                └────────────┬────────────┘
         ┌───────────────────┬───────────────┴───────────────┬───────────────────┐
         ▼                   ▼                               ▼                   ▼
  [ ADMIN PORTAL ]    [ PARENT PORTAL ]              [ STUDENT PORTAL ]   [ TEACHER PORTAL ]
  • Laptop / Web      • Mobile App                   • Mobile / Kid Mode  • Mobile / Web
  • Admissions        • Family View                  • My Marks           • Create Quizzes
  • Hall Attendance   • Fee Status (+200 Online)     • My Attendance      • Enter Marks
  • Fee Collection    • JazzCash/EasyPaisa Details   • Class Notices      • Test Reports
  • Defaulters List   • Kid Mode (4-Digit PIN)       • (No Fee Data)
  • Class Notices     • Attendance & Marks
```

---

### ROLE 1: ADMIN (Web Dashboard — Laptop / PC)

#### Detailed Functions:
1. **Student & Sibling Admission:**
   * Enter student details: Full Name, Class (Prep to 2nd Year), School Name.
   * **Subject Selection:** Choose `All Subjects` OR tick specific subjects (e.g., Math, Physics, Chemistry).
   * **Family Linking:** Attach new student to an existing family (brother/sister) or create a new family profile.
   * **Custom Family Fee:** Type the exact agreed monthly fee manually (e.g., Rs. 5,000 for 1 child, or Rs. 12,000 for 3 siblings).
   * **Custom Due Date:** Select the agreed payment date of the month (e.g., 5th, 10th, 15th, or 20th).
   * **Simple Enrollment Record:** No daily "on leave" hassles. Students are either enrolled or archived if they permanently leave.
2. **Single-Screen Master Hall Attendance (Simple & Fast):**
   * One screen displaying all enrolled students sitting together in the hall.
   * By default, all students are marked **Present**.
   * One tap marks an absent student as **Absent**. No extra status needed—just Present or Absent.
   * **1-Click WhatsApp Button (100% Free):** Green button next to absent student immediately opens WhatsApp on admin's phone with ready-made message: *"Dear Parent, [Student Name] was marked absent today at PEMS Academy."*
   * Instant in-app absent alert sent to the parent portal.
   * View complete past attendance records and history by date anytime.
3. **Fee Collection & Recording:**
   * Search any family or student by name or mobile number.
   * **Receive Cash in Hand:** Record payment with 1 click (Rs. 0 extra charge).
   * **Review Online Payments:** View parent-submitted JazzCash / EasyPaisa Transaction ID or payment screenshot, and click *Approve* or *Reject*.
   * **Print / Save Voucher:** Optional button to print or download a clean paper receipt/slip.
4. **Fee Defaulters & Reminders:**
   * Dedicated **Defaulters List** showing families whose custom due date has passed without payment.
   * Displays how many days overdue each family is.
   * **1-Click Reminder Button:** Sends in-app alert + opens pre-filled WhatsApp reminder text with family fee details.
5. **Class-Specific & Broadcast Announcements:**
   * **Targeted Audience Selection:** Admin can choose who sees the announcement:
     * **All Classes** (whole academy, e.g., rain closure, public holiday).
     * **Specific Class(es)** (e.g., *Class 10th only*, *2nd Year only*, or *9th & 10th combined* for test schedules or extra class timing).
   * Only parents and students of the selected class(es) receive and view that notice.
6. **Academy Settings:**
   * Change the online fee surcharge (default Rs. 200).
   * Update JazzCash and EasyPaisa account numbers and account titles.

#### Admin Everyday Use Cases:
* **Use Case A1 (Enrolling Siblings):** A mother brings her daughter (Class 6) to join her son (Class 9 who is already enrolled). Admin opens the admission form, types the daughter's name, selects "Attach to existing family", picks the son, and sets the combined family fee to Rs. 11,000 with due date on the 10th. Both children are now linked under one parent account.
* **Use Case A2 (Daily Hall Attendance at 4:30 PM):** Admin opens the attendance screen on their laptop. 35 students are in the hall. 33 are present; 2 are absent. Admin taps "Absent" on the 2 missing students and hits "Save". Admin taps the green WhatsApp icon next to each absent child to immediately notify their parents. Simple and done in 20 seconds.
* **Use Case A3 (Cash Fee Payment):** A student hands Rs. 5,000 cash at the front desk. Admin searches the student's name, clicks "Receive Cash", enters 5,000, and clicks "Confirm". The system marks the month as Paid, and the parent's app immediately updates to "Paid in Cash".
* **Use Case A4 (Reminding Overdue Families):** On the 22nd of the month, Admin opens the "Defaulters Tab". The system lists 4 families whose due date was the 15th. Admin clicks "Send Reminder" to send a polite reminder via in-app notification and WhatsApp.
* **Use Case A5 (Rain Announcement to Whole Academy):** Heavy rain starts at 1:00 PM. Admin opens Announcements, selects "All Classes", types *"Academy closed today due to heavy rain"*, and clicks "Publish".
* **Use Case A6 (Targeted Announcement for 10th Class Only):** Admin needs to inform only Class 10 students about their upcoming board paper mock test. Admin selects audience as **Class 10**, types *"Class 10 Mock Physics test will be held this Thursday at 5:00 PM"*, and clicks "Publish". Only Class 10 parents and students see this notice.

---

### ROLE 2: PARENT (Mobile App)

#### Detailed Functions:
1. **Login & Multi-Child Dashboard:**
   * Log in using parent's mobile number and password/OTP.
   * View all enrolled children on one screen (e.g., Child 1: Grade 9, Child 2: Grade 6).
   * Tap any child to see their specific attendance and test scores.
2. **Fee Status & Due Date Warnings:**
   * Prominently displays: *"Due Date: [e.g. 15th of every month]"*.
   * Clear status badge: **Paid**, **Upcoming Due**, or **Overdue**.
   * Clear fee breakdown:
     * *Cash in Hand:* Rs. 6,000
     * *Via JazzCash / EasyPaisa:* Rs. 6,200 (includes Rs. 200 online fee)
   * Displays PEMS Academy's JazzCash & EasyPaisa Account Title and Number.
   * "Submit Payment Proof" button: Parent enters Transaction ID or uploads screenshot of payment.
3. **Daily Attendance Tracker:**
   * View calendar or list of attendance for each child (Green = Present, Red = Absent).
   * View absent alerts.
4. **Quiz & Test Results:**
   * View marks obtained, total marks, percentage, and teacher comments for each child.
5. **Academy Notice Board:**
   * View general academy notices PLUS notices sent specifically to their child's class.
6. **Shared Device "Kid Mode" (Student Switcher):**
   * Button: **"Switch to Student Mode"**.
   * Parent selects which child wants to use the phone.
   * App switches to the student view and completely hides fee and billing records.
   * **Parent PIN Lock:** To exit back to the parent dashboard, a 4-digit PIN is required.

#### Parent Everyday Use Cases:
* **Use Case P1 (Checking Attendance from Work):** A father is at work at 5:00 PM. He opens the app and sees a green "Present Today" tag for both of his children.
* **Use Case P2 (Paying Online via EasyPaisa):** Mother sees alert: *"Fee Due on 10th: Rs. 6,200 via EasyPaisa"*. She taps "Copy Account Number", opens her EasyPaisa app, sends Rs. 6,200, copies the TID number, pastes it into the PEMS app, and submits. Her bill status changes to "Verification Pending" until admin approves.
* **Use Case P3 (Giving Mobile to Child for Homework/Quiz):** A student asks for their mother's phone to check the Chemistry quiz syllabus. The mother taps "Switch to Student Mode" and selects her daughter. The child views her marks and study notices. When the child returns the phone, the mother types her 4-digit PIN to return to her parent dashboard.

---

### ROLE 3: STUDENT (Mobile App / Shared Device)

#### Detailed Functions:
1. **Personal Academic Dashboard:**
   * Shows student Name, Class (e.g., Class 10), and enrolled Subjects (e.g., Math, Physics, Chemistry).
2. **My Quizzes & Test Scores:**
   * View upcoming quiz dates and topics.
   * View past test results (e.g., *"Physics Chapter 1: 19/20"*).
   * View teacher remarks (e.g., *"Well done"* or *"Practice formulas"*).
3. **My Attendance Summary:**
   * View total days present and absent for the month.
4. **Class & Academy Announcements:**
   * Read notices from PEMS Academy (whole-academy notices + specific notices for their class).
5. **Financial Protection (Zero Fee Exposure):**
   * Students cannot see fee amounts, balances, or defaulter notices.

#### Student Everyday Use Cases:
* **Use Case S1 (Checking Test Result):** Student logs in on their phone (or uses parent's phone in Kid Mode) and checks their score in the English Grammar test: 22/25.
* **Use Case S2 (Checking Class 10 Notice):** A Class 10 student opens the app and sees a notice specifically for Class 10 regarding their Physics mock exam timing.

---

### ROLE 4: TEACHER (Mobile App / Web)

#### Detailed Functions:
1. **Teacher Login:**
   * Log in with teacher credentials.
2. **Create Quiz / Test:**
   * Select Class (e.g., Class 9, Class 10, 1st Year).
   * Select Subject (e.g., Math, Biology).
   * Enter Quiz Title (e.g., *"Algebra Chapter 2 Quiz"*).
   * Enter Total Marks (e.g., 20).
   * Set Date.
3. **Enter Student Marks (Fast & Simple):**
   * A list of all students enrolled in that class/subject appears on screen.
   * Teacher quickly types marks next to each student's name:
     * Ali: `18` / 20
     * Sara: `20` / 20
     * Bilal: `14` / 20
   * Optional teacher remark (e.g., *"Great effort"*).
   * Click "Publish Marks" -> automatically appears on Parent and Student portals.
4. **View Test Reports:**
   * View historical quiz averages and individual student progress over time.
5. **View Hall Attendance (Read-Only):**
   * See who is marked Present in the hall today.

#### Teacher Everyday Use Cases:
* **Use Case T1 (Posting Marks After Checking Papers):** After checking 15 quiz papers at the academy desk, the teacher opens the Teacher Portal on their mobile -> taps "New Quiz" -> enters "Class 10 Biology Test 1 - 25 Marks" -> enters marks for all 15 students in under 2 minutes -> clicks "Publish". Parents and students receive the scores instantly.
