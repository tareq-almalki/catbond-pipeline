-- Typing helpers and per-quarter table macros for the N-PORT staging layer (run first on every stage).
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
-- CUSIP: 8 characters + check digit; '*', '@', '#' occur in private placement numbers. 000000000 and 999999999
-- are placeholders (999999999 is reported by 9,666 different issuers in 2026q3).
CREATE OR REPLACE MACRO nport_cusip(x) AS
    CASE WHEN regexp_full_match(UPPER(TRIM(x)), '[0-9A-Z*@#]{8}[0-9]') AND TRIM(x) NOT IN ('000000000', '999999999')
         THEN UPPER(TRIM(x)) END;
CREATE OR REPLACE MACRO nport_isin(x) AS
    CASE WHEN regexp_full_match(UPPER(TRIM(x)), '[A-Z]{2}[0-9A-Z]{9}[0-9]') THEN UPPER(TRIM(x)) END;

-- ---- per-quarter tables ------------------------------------------------------------------------------
-- A holding's own fields depend only on its quarter's files (HOLDING_ID is unique within, and so far across,
-- quarters), so these are built once per quarter and kept: stage.py appends a quarter when its raw rows
-- are new or reloaded. Called as table macros so the column list is written once.

-- Up to three identifier rows per holding (ISIN, ticker, other): collapsed to one before any join.
CREATE OR REPLACE MACRO stg_identifier_q(q) AS TABLE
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
WHERE quarter = q
GROUP BY ALL;

-- Every holding of every filing in the quarter, typed. CURRENCY_VALUE is in US dollars; EXCHANGE_RATE is
-- local currency per dollar. price_pct is only computed for principal amounts (unit PA).
CREATE OR REPLACE MACRO stg_holding_q(q) AS TABLE
WITH debt AS (
    SELECT * FROM raw_debt_security
    WHERE quarter = q
    QUALIFY ROW_NUMBER() OVER (PARTITION BY holding_id ORDER BY maturity_date, annualized_rate) = 1
)
SELECT
    h.quarter,
    h.accession_number AS accession,
    TRY_CAST(h.holding_id AS BIGINT) AS holding_id,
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
-- Only this quarter's identifiers: joining the whole table made each quarter slower than the last.
LEFT JOIN (SELECT * FROM stg_identifier WHERE quarter = q) i ON i.holding_id = TRY_CAST(h.holding_id AS BIGINT)
LEFT JOIN debt d ON d.holding_id = h.holding_id
WHERE h.quarter = q;
