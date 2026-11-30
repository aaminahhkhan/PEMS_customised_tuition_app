-- Run once in the Supabase SQL Editor before using student-level fee ticks.
-- Existing family invoices remain family invoices because student_id is NULL.
ALTER TABLE students
    ADD COLUMN IF NOT EXISTS custom_monthly_fee NUMERIC NOT NULL DEFAULT 0;

ALTER TABLE fee_invoices
    ADD COLUMN IF NOT EXISTS student_id UUID REFERENCES students(id) ON DELETE CASCADE;

CREATE UNIQUE INDEX IF NOT EXISTS fee_invoices_family_month_unique
    ON fee_invoices (family_id, month_year)
    WHERE student_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS fee_invoices_student_month_unique
    ON fee_invoices (family_id, student_id, month_year)
    WHERE student_id IS NOT NULL;

NOTIFY pgrst, 'reload schema';
