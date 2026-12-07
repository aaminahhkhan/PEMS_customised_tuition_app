-- PEMS password storage upgrade. Review the counts before applying.
-- This is additive; existing password columns remain for compatibility.

-- CHECK FIRST: records with a legacy password to migrate lazily on next use.
SELECT 'families' AS table_name, COUNT(*) AS legacy_password_rows
FROM public.families
WHERE COALESCE(password, '') <> ''
UNION ALL
SELECT 'students' AS table_name, COUNT(*) AS legacy_password_rows
FROM public.students
WHERE COALESCE(password, '') <> '';

-- Additive migration. The application still supports the old columns if this
-- migration has not yet been applied.
ALTER TABLE public.families
    ADD COLUMN IF NOT EXISTS password_hash TEXT,
    ADD COLUMN IF NOT EXISTS password_encrypted TEXT;

ALTER TABLE public.students
    ADD COLUMN IF NOT EXISTS password_hash TEXT,
    ADD COLUMN IF NOT EXISTS password_encrypted TEXT;

-- ROLLBACK: run only before any record has been lazily migrated. This guard
-- deliberately refuses to drop password data once the new columns are used.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM public.families
        WHERE password_hash IS NOT NULL OR password_encrypted IS NOT NULL
    ) OR EXISTS (
        SELECT 1 FROM public.students
        WHERE password_hash IS NOT NULL OR password_encrypted IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'Password columns contain migrated data; restore via the application before rollback.';
    END IF;
END $$;

ALTER TABLE public.students
    DROP COLUMN IF EXISTS password_encrypted,
    DROP COLUMN IF EXISTS password_hash;

ALTER TABLE public.families
    DROP COLUMN IF EXISTS password_encrypted,
    DROP COLUMN IF EXISTS password_hash;
