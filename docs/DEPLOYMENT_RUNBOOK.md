# PEMS Academy — Production Deployment Runbook

Use this checklist to safely roll out the **password storage encryption** and **fee payment safety** upgrades without logging out live users or risking data loss.

> **Hard Safety Rules**
> - **Never change `SECRET_KEY`** on Render (changing it immediately logs out every parent and staff user).
> - **Never run the `-- ROLLBACK:` or `DROP COLUMN` / `DROP TABLE` sections** of any SQL migration file.
> - **Back up `PASSWORD_ENC_KEY` offline** before setting it on Render. Losing it makes encrypted passwords unreadable.

---

## Step 1: Back Up Live Data from Supabase (CSV)

In **Supabase Dashboard → Table Editor**, export each of these three tables as CSV and save them safely on your computer:
1. `families`
2. `students`
3. `fee_invoices`

---

## Step 2: Generate & Set `PASSWORD_ENC_KEY` on Render

1. Generate a new Fernet key locally (do not commit it or paste it into chat/logs):
   ```bash
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```
2. **Save a copy offline** (password manager / encrypted backup). Losing this key makes stored encrypted passwords unreadable.
3. In **Render Dashboard → `pems-academy` → Environment**, add:
   - Key: `PASSWORD_ENC_KEY`
   - Value: *(paste the generated key)*
4. Confirm `SECRET_KEY` is **unchanged**.

---

## Step 3: Run `migrations/password_storage.sql` (SELECT + ALTER TABLE only)

Open **Supabase Dashboard → SQL Editor → New Query**.

1. Run the **check query** first (lines 5–11 of `migrations/password_storage.sql`) to note how many rows have legacy passwords:
   ```sql
   SELECT 'families' AS table_name, COUNT(*) AS legacy_password_rows
   FROM public.families
   WHERE COALESCE(password, '') <> ''
   UNION ALL
   SELECT 'students' AS table_name, COUNT(*) AS legacy_password_rows
   FROM public.students
   WHERE COALESCE(password, '') <> '';
   ```
2. Run **only the additive `ALTER TABLE` statements** (lines 15–21 of `migrations/password_storage.sql`):
   ```sql
   ALTER TABLE public.families
       ADD COLUMN IF NOT EXISTS password_hash TEXT,
       ADD COLUMN IF NOT EXISTS password_encrypted TEXT;

   ALTER TABLE public.students
       ADD COLUMN IF NOT EXISTS password_hash TEXT,
       ADD COLUMN IF NOT EXISTS password_encrypted TEXT;
   ```
3. **STOP here for this file.** Do **NOT** run the `-- ROLLBACK` block or any `DROP COLUMN` statements below line 22.

---

## Step 4: Verify `fee_invoices.student_id` Exists Before Payment Safety Migration

`migrations/fee_payment_safety.sql` depends on the `fee_invoices.student_id` column added by `docs/fee_invoice_student_migration.sql`. Check whether it already exists in Supabase SQL Editor:

```sql
SELECT column_name, data_type
FROM information_schema.columns
WHERE table_schema = 'public'
  AND table_name = 'fee_invoices'
  AND column_name = 'student_id';
```

- **If 1 row is returned (`student_id | uuid`):** You are ready for Step 5.
- **If 0 rows are returned:** Run `docs/fee_invoice_student_migration.sql` first, then continue to Step 5.

---

## Step 5: Run Duplicate Check in `migrations/fee_payment_safety.sql`

Run **only** the duplicate-check `SELECT` (lines 3–7 of `migrations/fee_payment_safety.sql`):

```sql
SELECT family_id, month_year, student_id, COUNT(*) AS duplicate_count,
       ARRAY_AGG(id ORDER BY created_at) AS invoice_ids
FROM public.fee_invoices
GROUP BY family_id, month_year, student_id
HAVING COUNT(*) > 1;
```

- **If this query returns ANY rows: STOP.** Do not run the unique indexes yet. Review the listed `invoice_ids` and resolve duplicates manually first (do not auto-delete).
- **If this query returns 0 rows:** Continue to Step 6.

---

## Step 6: Run the Rest of `migrations/fee_payment_safety.sql` (No Rollback / No Drops)

Run **only** lines 10–26 of `migrations/fee_payment_safety.sql`:

```sql
CREATE UNIQUE INDEX IF NOT EXISTS idx_fee_invoice_family_month_safety
    ON public.fee_invoices (family_id, month_year)
    WHERE student_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_fee_invoice_student_month_safety
    ON public.fee_invoices (family_id, student_id, month_year)
    WHERE student_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS public.payment_requests (
    request_id TEXT PRIMARY KEY,
    family_id UUID NOT NULL REFERENCES public.families(id) ON DELETE CASCADE,
    month_year TEXT NOT NULL,
    response_payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE public.payment_requests ENABLE ROW LEVEL SECURITY;
```

**STOP here for this file.** Do **NOT** run the `-- ROLLBACK` block or any `DROP TABLE` / `DROP INDEX` statements below line 27.

---

## Step 7: Deploy on Render

1. Push the latest branch to GitHub (or trigger **Manual Deploy → Deploy latest commit** in Render Dashboard).
2. Wait for the build and health check (`/health`) to report **Live**.
3. Check Render logs to confirm there is **no** warning about `PASSWORD_ENC_KEY` being missing or invalid.

---

## Step 8: Post-Deploy Login & Smoke Test

1. **Admin Login:** Open `/` → sign in as Admin → open **Families** and confirm existing families load and passwords are visible to Admin.
2. **Parent Login:** Open `/parent` → test signing in with a test family account → confirm dashboard loads (attendance, fees, notices) and session stays logged in on refresh.
3. **Existing Parent Session:** Verify an already-logged-in phone opens `/parent` without being asked to log in again.
4. **Teacher Login:** Open `/teacher` → confirm assigned halls load and attendance marking works.
5. **Fee Safety:** Confirm the Fee Ledger loads cleanly in Admin without errors.
