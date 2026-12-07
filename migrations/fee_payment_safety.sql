-- Run after docs/fee_invoice_student_migration.sql so student_id exists.
-- CHECK FIRST: review duplicate invoice keys. Do not delete rows automatically.
SELECT family_id, month_year, student_id, COUNT(*) AS duplicate_count,
       ARRAY_AGG(id ORDER BY created_at) AS invoice_ids
FROM public.fee_invoices
GROUP BY family_id, month_year, student_id
HAVING COUNT(*) > 1;

-- These indexes enforce one family invoice or one student invoice per month.
CREATE UNIQUE INDEX IF NOT EXISTS idx_fee_invoice_family_month_safety
    ON public.fee_invoices (family_id, month_year)
    WHERE student_id IS NULL;

CREATE UNIQUE INDEX IF NOT EXISTS idx_fee_invoice_student_month_safety
    ON public.fee_invoices (family_id, student_id, month_year)
    WHERE student_id IS NOT NULL;

-- Durable replay results for duplicate payment submissions.
CREATE TABLE IF NOT EXISTS public.payment_requests (
    request_id TEXT PRIMARY KEY,
    family_id UUID NOT NULL REFERENCES public.families(id) ON DELETE CASCADE,
    month_year TEXT NOT NULL,
    response_payload JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
ALTER TABLE public.payment_requests ENABLE ROW LEVEL SECURITY;

-- ROLLBACK: this deliberately stops if retry records exist, because dropping
-- them would make old request IDs capable of repeating payment actions.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM public.payment_requests) THEN
        RAISE EXCEPTION 'payment_requests contains retry history; do not drop it during rollback.';
    END IF;
END $$;

DROP TABLE IF EXISTS public.payment_requests;
DROP INDEX IF EXISTS public.idx_fee_invoice_student_month_safety;
DROP INDEX IF EXISTS public.idx_fee_invoice_family_month_safety;
