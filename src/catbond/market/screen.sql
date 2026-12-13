-- Cat bond screener: flags event-linked bonds among every fund's current holdings (stg_holding).
-- Inputs prepared by screen.py: ref_tbill (data/reference/tbill_3m.csv) and ref_known_catbond (identifiers
-- of the bonds v1 files under EVENT LINKED BONDS; empty when there is no v1 warehouse).
-- Rules, thresholds and how they were scored: METHODOLOGY.md §11.4. Changing a rule means a new
-- SCREENER_VERSION in screen.py and re-scored results in METHODOLOGY.md, in the same commit.

-- 3-month T-bill, converted from the quoted discount rate to an investment (coupon-equivalent) yield.
CREATE OR REPLACE TEMP TABLE _tbill AS
SELECT observation_date AS d, 365 * r / (360 - 91 * r) * 100 AS tbill_pct
FROM (SELECT observation_date::DATE AS observation_date, dtb3_discount_pct / 100 AS r FROM ref_tbill);

-- Candidates: a cat-bond-style name (R1) or an identifier already known as a cat bond (R4).
-- R1: an "Re" word (Acorn Re Ltd, Ursa Re II), "Reinsurance" (Residential Reinsurance 2025), a protected
-- cell company (London Bridge 2 PCC), "catastrophe" or "disaster relief" (development-bank disaster
-- notes), or a World Bank "CAR" note.
CREATE OR REPLACE TEMP TABLE _cand AS
WITH h AS (
    SELECT *, COALESCE(issuer_name, '') || ' | ' || COALESCE(issuer_title, '') AS name_text FROM stg_holding
)
SELECT
    *,
    regexp_matches(name_text, '(?i)\bre\b|reinsurance|\bpcc\b|protected cell|catastrophe|disaster relief')
        OR (regexp_matches(name_text, '(?i)\bibrd\b|international bank for reconstruction')
            AND regexp_matches(name_text, '(?i)\bcar\b')) AS r1_name,
    COALESCE(cusip IN (SELECT identifier FROM ref_known_catbond), FALSE)
        OR COALESCE(isin IN (SELECT identifier FROM ref_known_catbond), FALSE) AS r4_known,
    -- R1, strict (v2): a vehicle-style name: "Re" (optionally a year or Roman numeral) then Ltd, Limited,
    -- DAC, Pte or plc; or a protected cell, World Bank CAR, catastrophe or disaster-relief note. Required
    -- for medium confidence: in v1, medium-only hits were mostly company bonds abbreviating Real Estate or
    -- Resources as "RE".
    regexp_matches(name_text,
        '(?i)\bre\b(\s+(\d{4}|[ivx]+))?\s*[.,]?\s*(ltd|limited|dac|designated activity|pte|plc)\b'
        || '|reinsurance\s+\d{4}|\bpcc\b|protected cell|catastrophe|disaster relief'
        || '|(\bibrd\b|international bank for reconstruction).*\bcar\b') AS r1_vehicle
FROM h
WHERE regexp_matches(name_text, '(?i)\bre\b|reinsurance|\bpcc\b|protected cell|catastrophe|disaster relief|\bcar\b')
   OR cusip IN (SELECT identifier FROM ref_known_catbond)
   OR isin IN (SELECT identifier FROM ref_known_catbond);

CREATE OR REPLACE TABLE mart_screen AS
WITH f AS (
    SELECT
        c.*,
        -- R2: a debt security of a corporate, other or non-US sovereign/supranational issuer (drops equity,
        -- municipal and US government debt).
        c.asset_cat = 'DBT' AND c.issuer_type IN ('CORP', 'OTHER', 'NUSS') AS r2_debt,
        date_diff('month', c.report_date, c.maturity_date) AS months_to_maturity,
        COALESCE(c.coupon_type IN ('Floating', 'Variable'), FALSE) AS floating,
        t.tbill_pct,  -- the latest T-bill on or before the report date
        -- R5: reinsurers' and insurers' own corporate debt, which shares the "Re" names.
        regexp_matches(c.name_text,
            '(?i)reinsurance gr(ou)?p\.?( of)?|everest re(insurance)? ?(group|grp|holdings?|hldg)|swiss re '
            || '(finance|sub|america|ltd)|argentum netherlands|munich re\b|muenchener|hannover|\bscor\b|wilton re'
            || '|partnerre|renaissancere|arch capital|axis specialty|fidelis insurance|hamilton insurance'
        ) AS r5_issuer,
        -- R5: no positive coupon (sidecar and collateral notes report 0% or none).
        COALESCE(c.annualized_rate_pct, 0) <= 0 AS r5_no_coupon
    FROM _cand c
    ASOF LEFT JOIN _tbill t ON c.report_date >= t.d
),
g AS (
    SELECT
        f.*,
        CASE WHEN f.floating AND f.currency_code = 'USD' THEN f.annualized_rate_pct - f.tbill_pct END AS margin_pct,
        -- R3: matures within 8 years (or matured up to 2 years ago and still held, as in an extension).
        COALESCE(f.months_to_maturity BETWEEN -24 AND 96, FALSE) AS r3_term
    FROM f
),
r AS (
    SELECT
        g.*,
        -- R3, rate: a floating coupon 1-30 points over the T-bill (USD; other currencies have no T-bill).
        g.floating AND (g.currency_code <> 'USD' OR g.margin_pct BETWEEN 1 AND 30) AS r3_rate,
        g.r5_issuer OR g.r5_no_coupon AS r5_excluded
    FROM g
)
SELECT
    r.quarter, r.accession, r.holding_id, r.fund_key, r.cik, r.report_date,
    r.issuer_name, r.issuer_title, r.issuer_lei, r.cusip, r.isin, r.ticker,
    r.asset_cat, r.issuer_type, r.country, r.currency_code, r.balance, r.unit, r.value_usd, r.pct_nav,
    r.price_pct, r.is_restricted, r.fair_value_level, r.maturity_date, r.months_to_maturity,
    r.coupon_type, r.annualized_rate_pct, r.tbill_pct, r.margin_pct,
    r.r1_name, r.r1_vehicle, r.r2_debt, r.r3_term, r.r3_rate, r.r4_known, r.r5_issuer, r.r5_no_coupon,
    CASE
        WHEN r.r1_name AND r.r2_debt AND r.r3_term AND r.r3_rate AND NOT r.r5_excluded THEN 'high'
        WHEN r.r1_vehicle AND r.r2_debt AND r.r3_term AND NOT r.r5_excluded THEN 'medium'
    END AS confidence,
    list_filter([
        CASE WHEN r.r1_name THEN 'R1' END, CASE WHEN r.r1_vehicle THEN 'R1vehicle' END,
        CASE WHEN r.r2_debt THEN 'R2' END,
        CASE WHEN r.r3_term THEN 'R3term' END, CASE WHEN r.r3_rate THEN 'R3rate' END,
        CASE WHEN r.r4_known THEN 'R4' END, CASE WHEN r.r5_issuer THEN 'R5issuer' END,
        CASE WHEN r.r5_no_coupon THEN 'R5nocoupon' END
    ], lambda x: x IS NOT NULL) AS rules
FROM r;

-- flag_rules: what the rules alone say (scored for recall); flag: rules or an already-known identifier.
ALTER TABLE mart_screen ADD COLUMN flag_rules BOOLEAN;
ALTER TABLE mart_screen ADD COLUMN flag BOOLEAN;
-- R4 counts only on a debt security: one fund reports four cat bond ISINs against private-equity
-- partnership interests (asset category OTHER, issuer type PF).
UPDATE mart_screen SET flag_rules = confidence IS NOT NULL, flag = confidence IS NOT NULL OR (r4_known AND r2_debt);
