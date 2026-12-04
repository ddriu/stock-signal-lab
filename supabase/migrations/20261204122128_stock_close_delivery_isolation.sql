-- Stock closes have their own immutable archive. Arena continues to read
-- daily_score_reports and to require its owner-approved audit on insert/export.
-- No report, round, preference or delivery status is rewritten.
BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE public.stock_close_reports (
    LIKE public.daily_score_reports INCLUDING DEFAULTS INCLUDING CONSTRAINTS INCLUDING INDEXES,
    CONSTRAINT stock_close_reports_stock_only CHECK (
        (report_json->>'review_mode') IS NOT DISTINCT FROM 'stock_close_digest'
        AND (report_json#>>'{saved_close_report,status}') IS NOT DISTINCT FROM 'stock_only'
        AND (report_json#>'{arena_quality,authorized}') IS NOT DISTINCT FROM 'false'::jsonb
    )
);
ALTER TABLE public.stock_close_reports ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON public.stock_close_reports FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT, INSERT ON public.stock_close_reports TO service_role;
COMMENT ON TABLE public.stock_close_reports IS
    'Private immutable closing digests. Never provide the decision baseline for Arena.';

-- Keep historic links and old rows. Do not let a stale worker insert a new
-- Stock-only report into the relation that the Arena RPC selects from.
ALTER TABLE public.daily_score_reports ADD CONSTRAINT daily_score_reports_not_stock_digest
    CHECK ((report_json->>'review_mode') IS DISTINCT FROM 'stock_close_digest') NOT VALID;

-- Existing links and the latest report in Stock use one owner-scoped read;
-- neither this view nor its backing tables are accessible to browser roles.
CREATE VIEW public.daily_score_report_archive WITH (security_invoker = true) AS
    SELECT owner, report_id, market_date, report_json, created_at FROM public.daily_score_reports
    UNION ALL
    SELECT s.owner, s.report_id, s.market_date, s.report_json, s.created_at
    FROM public.stock_close_reports s
    WHERE NOT EXISTS (SELECT 1 FROM public.daily_score_reports r
                      WHERE r.owner = s.owner AND r.report_id = s.report_id);
REVOKE ALL ON public.daily_score_report_archive FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON public.daily_score_report_archive TO service_role;

-- Preserve the existing primary key and FK for older reports. In either
-- archive a reservation needs exactly one report of the same owner and close.
ALTER TABLE public.daily_digest_deliveries
    ALTER COLUMN report_id DROP NOT NULL,
    ADD COLUMN stock_report_id text,
    ADD CONSTRAINT daily_digest_deliveries_one_report CHECK (num_nonnulls(report_id, stock_report_id) = 1),
    ADD CONSTRAINT daily_digest_deliveries_stock_report_fkey FOREIGN KEY (owner, stock_report_id, market_date)
        REFERENCES public.stock_close_reports(owner, report_id, market_date);

CREATE FUNCTION public.claim_daily_digest_delivery(
    p_owner text, p_delivery_key text, p_market_date date, p_report_id text
) RETURNS boolean LANGUAGE plpgsql SECURITY INVOKER SET search_path = '' AS $$
DECLARE stock_id text;
BEGIN
    SELECT r.report_id INTO stock_id FROM public.stock_close_reports r
    WHERE r.owner = p_owner AND r.report_id = p_report_id AND r.market_date = p_market_date;
    INSERT INTO public.daily_digest_deliveries(owner, delivery_key, market_date, report_id, stock_report_id)
        VALUES (p_owner, p_delivery_key, p_market_date,
                CASE WHEN stock_id IS NULL THEN p_report_id END, stock_id)
        ON CONFLICT (owner, delivery_key) DO NOTHING;
    RETURN FOUND;
END;
$$;
REVOKE ALL ON FUNCTION public.claim_daily_digest_delivery(text,text,date,text)
    FROM PUBLIC, anon, authenticated, service_role;
GRANT EXECUTE ON FUNCTION public.claim_daily_digest_delivery(text,text,date,text) TO service_role;

COMMIT;
