-- ============================================================
-- PEMS ACADEMY: SUPABASE DATABASE INITIALIZATION SCHEMA
-- Run this script inside Supabase SQL Editor
-- ============================================================

-- 1. FAMILIES TABLE
CREATE TABLE IF NOT EXISTS families (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    guardian_name TEXT NOT NULL,
    guardian_phone TEXT NOT NULL UNIQUE,
    address TEXT,
    custom_monthly_fee NUMERIC NOT NULL DEFAULT 0,
    custom_due_day INTEGER NOT NULL DEFAULT 10, -- e.g. 5, 10, 15, 20
    parent_pin TEXT DEFAULT '1234', -- 4-digit PIN for Kid Mode
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- 2. STUDENTS TABLE
CREATE TABLE IF NOT EXISTS students (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id UUID REFERENCES families(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    class_level TEXT NOT NULL, -- 'Prep', 'Class 1' ... 'Class 10', '1st Year', '2nd Year'
    school_name TEXT,
    subjects_mode TEXT NOT NULL DEFAULT 'ALL', -- 'ALL' or 'SPECIFIC'
    selected_subjects TEXT[] DEFAULT '{}',
    custom_monthly_fee NUMERIC NOT NULL DEFAULT 0,
    is_active BOOLEAN NOT NULL DEFAULT true,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- 3. DAILY ATTENDANCE TABLE (Single-screen roll call)
CREATE TABLE IF NOT EXISTS attendance (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    attendance_date DATE NOT NULL DEFAULT CURRENT_DATE,
    student_id UUID REFERENCES students(id) ON DELETE CASCADE,
    status TEXT NOT NULL CHECK (status IN ('PRESENT', 'ABSENT', 'LEAVE')),
    marked_by TEXT DEFAULT 'Admin',
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    UNIQUE(attendance_date, student_id)
);

-- 4. FEE INVOICES TABLE (Cash vs Online +200)
CREATE TABLE IF NOT EXISTS fee_invoices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    family_id UUID REFERENCES families(id) ON DELETE CASCADE,
    student_id UUID REFERENCES students(id) ON DELETE CASCADE,
    month_year TEXT NOT NULL, -- e.g. 'November 2026'
    due_date DATE NOT NULL,
    base_fee NUMERIC NOT NULL,
    online_surcharge NUMERIC NOT NULL DEFAULT 200,
    total_online_fee NUMERIC GENERATED ALWAYS AS (base_fee + online_surcharge) STORED,
    status TEXT NOT NULL DEFAULT 'PENDING' CHECK (status IN ('PENDING', 'VERIFICATION_PENDING', 'PAID')),
    payment_method TEXT CHECK (payment_method IN ('CASH', 'JAZZCASH', 'EASYPAISA')),
    transaction_ref TEXT,
    paid_at TIMESTAMP WITH TIME ZONE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

ALTER TABLE students
    ADD COLUMN IF NOT EXISTS custom_monthly_fee NUMERIC NOT NULL DEFAULT 0;
ALTER TABLE fee_invoices
    ADD COLUMN IF NOT EXISTS student_id UUID REFERENCES students(id) ON DELETE CASCADE;
CREATE UNIQUE INDEX IF NOT EXISTS fee_invoices_family_month_unique
    ON fee_invoices (family_id, month_year) WHERE student_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS fee_invoices_student_month_unique
    ON fee_invoices (family_id, student_id, month_year) WHERE student_id IS NOT NULL;

-- 5. QUIZZES TABLE
CREATE TABLE IF NOT EXISTS quizzes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title TEXT NOT NULL,
    class_level TEXT NOT NULL,
    subject TEXT NOT NULL,
    total_marks NUMERIC NOT NULL DEFAULT 20,
    quiz_date DATE NOT NULL DEFAULT CURRENT_DATE,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- 6. QUIZ SCORES TABLE
CREATE TABLE IF NOT EXISTS quiz_scores (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    quiz_id UUID REFERENCES quizzes(id) ON DELETE CASCADE,
    student_id UUID REFERENCES students(id) ON DELETE CASCADE,
    marks_obtained NUMERIC NOT NULL,
    teacher_remark TEXT,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL,
    UNIQUE(quiz_id, student_id)
);

-- 7. ANNOUNCEMENTS TABLE (All Classes vs Specific Class)
CREATE TABLE IF NOT EXISTS announcements (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    title TEXT NOT NULL,
    message TEXT NOT NULL,
    target_class TEXT NOT NULL DEFAULT 'ALL', -- 'ALL' or specific like 'Class 10'
    created_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- 8. ACADEMY SETTINGS (Online Surcharge & JazzCash/EasyPaisa)
CREATE TABLE IF NOT EXISTS academy_settings (
    id INTEGER PRIMARY KEY DEFAULT 1,
    online_extra_fee NUMERIC NOT NULL DEFAULT 200,
    jazzcash_title TEXT DEFAULT 'PEMS ACADEMY',
    jazzcash_number TEXT DEFAULT '03001234567',
    easypaisa_title TEXT DEFAULT 'PEMS ACADEMY',
    easypaisa_number TEXT DEFAULT '03451234567',
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- Insert initial default settings row
INSERT INTO academy_settings (id, online_extra_fee, jazzcash_title, jazzcash_number, easypaisa_title, easypaisa_number)
VALUES (1, 200, 'PEMS ACADEMY', '03001234567', 'PEMS ACADEMY', '03451234567')
ON CONFLICT (id) DO NOTHING;

-- ENABLE RLS ON ALL TABLES (Backend accesses via server-side Secret/service_role key only; zero public anon access)
ALTER TABLE families ENABLE ROW LEVEL SECURITY;
ALTER TABLE students ENABLE ROW LEVEL SECURITY;
ALTER TABLE attendance ENABLE ROW LEVEL SECURITY;
ALTER TABLE fee_invoices ENABLE ROW LEVEL SECURITY;
ALTER TABLE quizzes ENABLE ROW LEVEL SECURITY;
ALTER TABLE quiz_scores ENABLE ROW LEVEL SECURITY;
ALTER TABLE announcements ENABLE ROW LEVEL SECURITY;
ALTER TABLE academy_settings ENABLE ROW LEVEL SECURITY;
