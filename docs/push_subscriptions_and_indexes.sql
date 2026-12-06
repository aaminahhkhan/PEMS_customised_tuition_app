-- ============================================================
-- PEMS ACADEMY: SAFE UPGRADE MIGRATION
-- 1. Dedicated push_subscriptions table (fixes race conditions)
-- 2. Speed indexes for faster parent & admin portal loading
--
-- SAFE TO RUN: Uses IF NOT EXISTS everywhere.
-- Does NOT delete, overwrite, or modify any existing data.
-- Run inside Supabase Dashboard -> SQL Editor -> New Query -> Run.
-- ============================================================

-- 1. DEDICATED PUSH SUBSCRIPTIONS TABLE
-- Stores each parent device as its own row so two parents enabling
-- notifications at the same time can never overwrite each other.
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id UUID NOT NULL REFERENCES families(id) ON DELETE CASCADE,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL DEFAULT '',
    auth TEXT NOT NULL DEFAULT '',
    subscription JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- Enable Row Level Security (same as all other PEMS tables:
-- backend accesses via server-side service_role key only; zero public anon access)
ALTER TABLE push_subscriptions ENABLE ROW LEVEL SECURITY;

-- 2. PERFORMANCE INDEXES (Makes Supabase queries much faster)
CREATE INDEX IF NOT EXISTS idx_push_subscriptions_family_id
    ON push_subscriptions (family_id);

CREATE INDEX IF NOT EXISTS idx_students_family_id
    ON students (family_id);

CREATE INDEX IF NOT EXISTS idx_students_active_class
    ON students (is_active, class_level);

CREATE INDEX IF NOT EXISTS idx_attendance_student_date
    ON attendance (student_id, attendance_date DESC);

CREATE INDEX IF NOT EXISTS idx_attendance_date
    ON attendance (attendance_date);

CREATE INDEX IF NOT EXISTS idx_fee_invoices_family_month
    ON fee_invoices (family_id, month_year);

CREATE INDEX IF NOT EXISTS idx_fee_invoices_month
    ON fee_invoices (month_year);

CREATE INDEX IF NOT EXISTS idx_quiz_scores_student_id
    ON quiz_scores (student_id);

CREATE INDEX IF NOT EXISTS idx_announcements_target_created
    ON announcements (target_class, created_at DESC);
