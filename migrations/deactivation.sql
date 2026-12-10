-- Family-level deactivation (run once in the Supabase SQL editor)
ALTER TABLE families
  ADD COLUMN IF NOT EXISTS is_active BOOLEAN NOT NULL DEFAULT true,
  ADD COLUMN IF NOT EXISTS deactivated_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS deactivation_reason TEXT;

NOTIFY pgrst, 'reload schema';
