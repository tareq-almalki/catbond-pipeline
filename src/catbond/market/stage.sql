-- Staging layer for the SEC Form N-PORT data sets. Rebuilt in full from the raw_* tables on every run
-- (CREATE OR REPLACE), so it is idempotent and always reflects every quarter loaded so far.
-- Rules and the evidence for them: METHODOLOGY.md §11.

-- ---- typing helpers ----------------------------------------------------------------------------------
-- Dates are filed as DD-MON-YYYY (29-SEP-2026).
CREATE OR REPLACE MACRO nport_date(x) AS TRY_STRPTIME(x, '%d-%b-%Y')::DATE;
CREATE OR REPLACE MACRO nport_num(x) AS TRY_CAST(x AS DOUBLE);
CREATE OR REPLACE MACRO nport_flag(x) AS CASE x WHEN 'Y' THEN TRUE WHEN 'N' THEN FALSE END;
-- 'N/A' and blanks mean "not reported".
CREATE OR REPLACE MACRO nport_text(x) AS CASE WHEN TRIM(x) IN ('', 'N/A') THEN NULL ELSE TRIM(x) END;
-- All-zero LEIs are placeholders that would otherwise join unrelated funds.
CREATE OR REPLACE MACRO nport_lei(x) AS
    CASE WHEN regexp_full_match(nport_text(x), '[0-9A-Z]{18}[0-9]{2}') AND nport_text(x) <> '00000000000000000000'
         THEN nport_text(x) END;
-- CUSIP: 8 characters + check digit; '*', '@', '#' occur in private placement numbers. 000000000 is a placeholder.
CREATE OR REPLACE MACRO nport_cusip(x) AS
    CASE WHEN regexp_full_match(UPPER(TRIM(x)), '[0-9A-Z*@#]{8}[0-9]') AND TRIM(x) <> '000000000'
         THEN UPPER(TRIM(x)) END;
CREATE OR REPLACE MACRO nport_isin(x) AS
    CASE WHEN regexp_full_match(UPPER(TRIM(x)), '[A-Z]{2}[0-9A-Z]{9}[0-9]') THEN UPPER(TRIM(x)) END;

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
-- 1. Only filings made on the latest filing date count; earlier ones are superseded (amendments restate
--    the whole report).
-- 2. Several filings on that date are either parts of one report (large funds split their holdings
--    across filings; the parts share no holding) or the same report submitted again, sometimes with
--    corrected values. Holdings are compared by identity (issuer, title, CUSIP), not value: a filing
--    whose holdings mostly (>= 50%) reappear in a later-numbered filing on the same date is a
--    resubmission and is dropped. Partial overlaps are listed by the data-quality step.
CREATE OR REPLACE TEMP TABLE _latest AS
SELECT *, filing_date = MAX(filing_date) OVER (PARTITION BY fund_key, report_date) AS on_latest_date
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
SELECT *, shared_keys / NULLIF(LEAST(n_keys_a, n_keys_b), 0) AS overlap_share
FROM o;

CREATE OR REPLACE TABLE stg_filing AS
WITH s AS (
    SELECT
        l.* EXCLUDE (on_latest_date),
        CASE
            WHEN NOT l.on_latest_date THEN 'superseded'
            WHEN l.accession IN (SELECT accession_a FROM stg_same_day_overlap WHERE overlap_share >= 0.5)
                THEN 'resubmitted'
            ELSE 'current'
        END AS status
    FROM _latest l
)
SELECT *, COUNT(*) FILTER (WHERE status = 'current') OVER (PARTITION BY fund_key, report_date) AS n_parts
FROM s;

-- ---- identifiers -------------------------------------------------------------------------------------
-- Up to three rows per holding (ISIN, ticker, other): collapse to one before any join.
CREATE OR REPLACE TABLE stg_identifier AS
SELECT
    quarter,
    TRY_CAST(holding_id AS BIGINT) AS holding_id,
    MIN(nport_isin(identifier_isin)) AS isin,
    COUNT(DISTINCT nport_isin(identifier_isin)) AS n_isin,
    MIN(nport_text(identifier_ticker)) AS ticker,
    MIN(nport_text(other_identifier)) AS other_identifier,
    MIN(nport_text(other_identifier_desc)) AS other_identifier_desc,
    COUNT(*) AS n_rows
FROM raw_identifiers
GROUP BY ALL;

-- ---- holdings ----------------------------------------------------------------------------------------
-- Holdings of current filings only. CURRENCY_VALUE is in US dollars; EXCHANGE_RATE is local currency per
-- dollar. price_pct is only computed for principal amounts (unit PA).
CREATE OR REPLACE TABLE stg_holding AS
WITH debt AS (
    SELECT * FROM raw_debt_security
    QUALIFY ROW_NUMBER() OVER (PARTITION BY quarter, holding_id ORDER BY maturity_date, annualized_rate) = 1
)
SELECT
    h.quarter,
    h.accession_number AS accession,
    TRY_CAST(h.holding_id AS BIGINT) AS holding_id,
    f.fund_key,
    f.cik,
    f.report_date,
    nport_text(h.issuer_name) AS issuer_name,
    nport_lei(h.issuer_lei) AS issuer_lei,
    nport_text(h.issuer_title) AS issuer_title,
    nport_cusip(h.issuer_cusip) AS cusip,
    i.isin,
    i.ticker,
    nport_num(h.balance) AS balance,
    nport_text(h.unit) AS unit,
    nport_text(h.other_unit_desc) AS other_unit_desc,
    nport_text(h.currency_code) AS currency_code,
    nport_num(h.currency_value) AS value_usd,
    nport_num(h.exchange_rate) AS exchange_rate,
    nport_num(h.percentage) AS pct_nav,
    nport_text(h.payoff_profile) AS payoff_profile,
    nport_text(h.asset_cat) AS asset_cat,
    nport_text(h.other_asset) AS other_asset,
    nport_text(h.issuer_type) AS issuer_type,
    nport_text(h.other_issuer) AS other_issuer,
    nport_text(h.investment_country) AS country,
    nport_flag(h.is_restricted_security) AS is_restricted,
    nport_text(h.fair_value_level) AS fair_value_level,
    nport_text(h.derivative_cat) AS derivative_cat,
    nport_date(d.maturity_date) AS maturity_date,
    nport_text(d.coupon_type) AS coupon_type,
    nport_num(d.annualized_rate) AS annualized_rate_pct,
    nport_flag(d.is_default) AS is_default,
    nport_flag(d.are_any_interest_payment) AS interest_in_arrears,
    nport_flag(d.is_any_portion_interest_paid) AS paid_in_kind,
    CASE
        WHEN h.unit = 'PA' AND nport_num(h.balance) > 0
             AND (nport_text(h.currency_code) = 'USD' OR nport_num(h.exchange_rate) > 0)
        THEN nport_num(h.currency_value) * COALESCE(nport_num(h.exchange_rate), 1) / nport_num(h.balance) * 100
    END AS price_pct
FROM raw_fund_reported_holding h
JOIN stg_filing f ON f.quarter = h.quarter AND f.accession = h.accession_number AND f.status = 'current'
LEFT JOIN stg_identifier i ON i.quarter = h.quarter AND i.holding_id = TRY_CAST(h.holding_id AS BIGINT)
LEFT JOIN debt d ON d.quarter = h.quarter AND d.holding_id = h.holding_id;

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
