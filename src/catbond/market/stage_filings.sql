-- Filing versions, funds and the current-holdings view, rebuilt from every quarter on each run (seconds:
-- the filing table is small). Runs after stage.py has typed any new quarter into stg_holding_all.
-- Rules and the evidence for them: METHODOLOGY.md §11.

-- ---- filings -----------------------------------------------------------------------------------------
-- One row per NPORT-P / NPORT-P/A. NT NPORT-P (late-filing notices) carry no report and are left out.
-- fund_key: the EDGAR series ID, else the registrant's CIK. Series LEIs are not used as a key: some are
-- placeholders and some are shared by different funds.
CREATE OR REPLACE TEMP TABLE _filing AS
SELECT
    s.quarter,
    s.accession_number AS accession,
    s.sub_type,
    s.sub_type = 'NPORT-P/A' AS is_amendment,
    nport_date(s.filing_date) AS filing_date,
    nport_date(s.report_date) AS report_date,
    nport_date(s.report_ending_period) AS fiscal_year_end,
    nport_flag(s.is_last_filing) AS is_last_filing,
    NULLIF(LTRIM(r.cik, '0'), '') AS cik,
    r.registrant_name,
    nport_lei(r.lei) AS registrant_lei,
    nport_text(i.series_name) AS series_name,
    nport_text(i.series_id) AS series_id,
    nport_lei(i.series_lei) AS series_lei,
    COALESCE(nport_text(i.series_id), 'CIK' || NULLIF(LTRIM(r.cik, '0'), '')) AS fund_key,
    nport_num(i.total_assets) AS total_assets_usd,
    nport_num(i.total_liabilities) AS total_liabilities_usd,
    nport_num(i.net_assets) AS net_assets_usd
FROM raw_submission s
LEFT JOIN raw_registrant r USING (quarter, accession_number)
LEFT JOIN raw_fund_reported_info i USING (quarter, accession_number)
WHERE s.sub_type IN ('NPORT-P', 'NPORT-P/A');

-- Which filings make up the report for each (fund, report date)?
-- 0. A filing without a parseable filing date cannot be placed in time: it is 'undated', never current
--    (the data-quality step fails on any such filing).
-- 1. Only filings made on the latest filing date count; earlier ones are superseded (amendments restate
--    the whole report).
-- 2. Several filings on that date are either parts of one report (large funds split their holdings
--    across filings; the parts share no holding) or the same report submitted again, sometimes with
--    corrected values. Holdings are compared by identity (issuer, title, CUSIP), not value: a filing
--    whose own holdings mostly (>= 50% of its distinct holdings) reappear in a later-numbered filing on
--    the same date is a resubmission and is dropped. A later filing that is a small subset of an earlier
--    full report does not drop the full report. "Later-numbered" compares accession numbers, which is
--    only a true order when both come from the same filer agent (the accession's first 10 digits);
--    pairs from different agents are flagged by the data-quality step. Partial overlaps are listed too.
CREATE OR REPLACE TEMP TABLE _latest AS
SELECT *,
       COALESCE(filing_date = MAX(filing_date) OVER (PARTITION BY fund_key, report_date), FALSE)
           AS on_latest_date
FROM _filing;

CREATE OR REPLACE TEMP TABLE _same_day AS
SELECT quarter, accession, fund_key, report_date
FROM _latest
WHERE on_latest_date
QUALIFY COUNT(*) OVER (PARTITION BY fund_key, report_date) > 1;

CREATE OR REPLACE TEMP TABLE _holding_key AS
SELECT DISTINCT
    d.accession,
    d.fund_key,
    d.report_date,
    md5(concat_ws('|', COALESCE(h.issuer_name, ''), COALESCE(h.issuer_title, ''), COALESCE(h.issuer_cusip, '')))
        AS k
FROM raw_fund_reported_holding h
JOIN _same_day d ON d.quarter = h.quarter AND d.accession = h.accession_number;

-- Pairwise overlap between same-day filings, by distinct holding identity (kept for the DQ report).
-- share_a: the share of accession_a's own holdings found in accession_b (what the rule uses);
-- overlap_share: shared holdings over the smaller filing's (how alike the two are, for review).
CREATE OR REPLACE TABLE stg_same_day_overlap AS
WITH n AS (SELECT accession, COUNT(*) AS n_keys FROM _holding_key GROUP BY 1),
pairs AS (
    SELECT a.fund_key, a.report_date, a.accession AS accession_a, b.accession AS accession_b
    FROM _same_day a JOIN _same_day b
      ON a.fund_key = b.fund_key AND a.report_date = b.report_date AND a.accession < b.accession
),
shared AS (
    SELECT a.accession AS accession_a, b.accession AS accession_b, COUNT(*) AS shared_keys
    FROM _holding_key a JOIN _holding_key b
      ON a.fund_key = b.fund_key AND a.report_date = b.report_date AND a.k = b.k AND a.accession < b.accession
    GROUP BY 1, 2
),
o AS (
    SELECT p.*, COALESCE(na.n_keys, 0) AS n_keys_a, COALESCE(nb.n_keys, 0) AS n_keys_b,
           COALESCE(s.shared_keys, 0) AS shared_keys
    FROM pairs p
    LEFT JOIN shared s USING (accession_a, accession_b)
    LEFT JOIN n na ON na.accession = p.accession_a
    LEFT JOIN n nb ON nb.accession = p.accession_b
)
SELECT *,
       shared_keys / NULLIF(n_keys_a, 0) AS share_a,
       shared_keys / NULLIF(LEAST(n_keys_a, n_keys_b), 0) AS overlap_share,
       split_part(accession_a, '-', 1) = split_part(accession_b, '-', 1) AS same_filer_agent
FROM o;

CREATE OR REPLACE TABLE stg_filing AS
WITH s AS (
    SELECT
        l.* EXCLUDE (on_latest_date),
        CASE
            WHEN l.filing_date IS NULL THEN 'undated'
            WHEN NOT l.on_latest_date THEN 'superseded'
            WHEN l.accession IN (SELECT accession_a FROM stg_same_day_overlap WHERE share_a >= 0.5)
                THEN 'resubmitted'
            ELSE 'current'
        END AS status
    FROM _latest l
)
SELECT *, COUNT(*) FILTER (WHERE status = 'current') OVER (PARTITION BY fund_key, report_date) AS n_parts
FROM s;

-- ---- funds -------------------------------------------------------------------------------------------
CREATE OR REPLACE TABLE stg_fund AS
SELECT
    fund_key,
    ANY_VALUE(series_id) AS series_id,
    ARG_MAX(cik, report_date) AS cik,
    ARG_MAX(registrant_name, report_date) AS registrant_name,
    ARG_MAX(series_name, report_date) AS series_name,
    ARG_MAX(series_lei, report_date) AS series_lei,
    MIN(report_date) AS first_report_date,
    MAX(report_date) AS last_report_date,
    COUNT(DISTINCT report_date) AS n_reports
FROM stg_filing
WHERE status = 'current'
GROUP BY fund_key;

-- ---- current holdings --------------------------------------------------------------------------------
-- Holdings of current filings only, with the filing's fund key, CIK and report date.
CREATE OR REPLACE VIEW stg_holding AS
SELECT h.quarter, h.accession, h.holding_id, f.fund_key, f.cik, f.report_date,
       h.* EXCLUDE (quarter, accession, holding_id)
FROM stg_holding_all h
JOIN stg_filing f ON f.quarter = h.quarter AND f.accession = h.accession
WHERE f.status = 'current';
