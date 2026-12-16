-- Cat bond screener: flags event-linked bonds among every fund's current holdings (stg_holding).
-- Inputs prepared by screen.py: ref_tbill (data/reference/tbill_3m.csv), ref_known_catbond (identifiers
-- of the bonds v1 files under EVENT LINKED BONDS; empty when there is no v1 warehouse) and
-- ref_dedicated_fund (funds whose name says they hold cat bonds, other than Stone Ridge's own).
-- Rules, thresholds and how they were scored: METHODOLOGY.md §11.4. Changing a rule means a new
-- SCREENER_VERSION in screen.py and re-scored results in METHODOLOGY.md, in the same commit.

-- 3-month T-bill, converted from the quoted discount rate to an investment (coupon-equivalent) yield.
CREATE OR REPLACE TEMP TABLE _tbill AS
SELECT observation_date AS d, 365 * r / (360 - 91 * r) * 100 AS tbill_pct
FROM (SELECT observation_date::DATE AS observation_date, dtb3_discount_pct / 100 AS r FROM ref_tbill);

-- R7 evidence (v3): every CUSIP and ISIN that a fund named for cat bonds has reported, in any report.
-- Stone Ridge's funds are left out so that recall on Stone Ridge (the answer key) stays a test of the rules.
CREATE OR REPLACE TEMP TABLE _dedicated_id AS
SELECT DISTINCT id FROM (
    SELECT UNNEST([h.cusip, h.isin]) AS id
    FROM stg_holding h JOIN ref_dedicated_fund d USING (fund_key)
) WHERE id IS NOT NULL;

-- Candidates: a cat-bond-style name (R1), an identifier already known as a cat bond (R4), or one a cat
-- bond fund holds (R7).
-- R1: an "Re" word (Acorn Re Ltd, Ursa Re II), "Reinsurance" (Residential Reinsurance 2025), a protected
-- cell company (London Bridge 2 PCC), "catastrophe" or "disaster relief" (development-bank disaster
-- notes), a World Bank "CAR" note, or (v3) an older "Capital" vehicle: "Capital" with a year or Roman
-- numeral and then Ltd, DAC, plc or Pte (Atlas Capital UK 2019 PLC, Vita Capital VI Ltd, Horse Capital
-- I DAC, Atlas IX Capital DAC). Bank trust preferreds (USB Capital IX, KeyCorp Capital I) have no Ltd.
-- Development banks' notes are candidates whatever their title (v4): some funds report a World Bank cat bond
-- without "CAR", and R6 can recognise it only if it gets this far. Their ordinary debt is not flagged.
-- Identifiers of R4 (known) and R7 (held by a cat bond fund), for one lookup per identifier column.
CREATE OR REPLACE TEMP TABLE _ref_id AS
SELECT id, bool_or(known) AS known, bool_or(dedicated) AS dedicated FROM (
    SELECT identifier AS id, TRUE AS known, FALSE AS dedicated FROM ref_known_catbond
    UNION ALL SELECT id, FALSE, TRUE FROM _dedicated_id
) GROUP BY id;

-- The first filter runs over every holding (133 million in 28 quarters), so it is one simple regular
-- expression ("capital" as a plain word: the full "Capital" vehicle pattern over every row tripled the
-- screener's run time) and the identifier lookups; the rules' own expressions run on the 2 million or so
-- rows it keeps.
CREATE OR REPLACE TEMP TABLE _pre AS
    SELECT *, COALESCE(issuer_name, '') || ' | ' || COALESCE(issuer_title, '') AS name_text,
           FALSE AS same_id
    FROM stg_holding
    WHERE regexp_matches(COALESCE(issuer_name, '') || ' | ' || COALESCE(issuer_title, ''),
            '(?i)\bre\b|reinsurance|\bpcc\b|protected cell|catastrophe|disaster relief|\bcar\b|capital'
            || '|\bibrd\b|bank for reconstruction|bk recon|development bank')
       OR cusip IN (SELECT id FROM _ref_id) OR isin IN (SELECT id FROM _ref_id);

-- Second pass (v4): the same security under a title the filter does not catch ("Atlas Capital UK PLC" for Atlas
-- Capital UK 2018 PLC). Identifiers come from floating corporate debt with a vehicle-style name; R6 decides.
CREATE OR REPLACE TEMP TABLE _vehicle_id AS
SELECT DISTINCT id FROM (
    SELECT UNNEST([cusip, isin]) AS id FROM _pre
    WHERE asset_cat = 'DBT' AND issuer_type IN ('CORP', 'OTHER', 'NUSS') AND coupon_type IN ('Floating', 'Variable')
      AND regexp_matches(name_text,
          '(?i)\bre\b|reinsurance|\bpcc\b|(\b[ivx]+\s+capital|\bcapital\s+(uk\s+)?(\d{4}|[ivx]+))\b[^|]*'
          || '\b(ltd|limited|dac|designated activity|plc|pte)\b')
) WHERE id IS NOT NULL;

INSERT INTO _pre
SELECT h.*, COALESCE(h.issuer_name, '') || ' | ' || COALESCE(h.issuer_title, ''), TRUE
FROM stg_holding h
WHERE (h.cusip IN (SELECT id FROM _vehicle_id) OR h.isin IN (SELECT id FROM _vehicle_id))
  AND (h.quarter, h.holding_id) NOT IN (SELECT (quarter, holding_id) FROM _pre);

-- A first-pass row dropped by the name rules below comes back when it carries one of those identifiers.
UPDATE _pre SET same_id = TRUE
WHERE cusip IN (SELECT id FROM _vehicle_id) OR isin IN (SELECT id FROM _vehicle_id);

CREATE OR REPLACE TEMP TABLE _cand AS
WITH h AS (SELECT * FROM _pre),
n AS (
    SELECT h.*,
        COALESCE(h.coupon_type IN ('Floating', 'Variable'), FALSE) AS is_floating,
        regexp_matches(h.name_text,
            '(?i)(\b[ivx]+\s+capital|\bcapital\s+(uk\s+)?(\d{4}|[ivx]+))\b[^|]*'
            || '\b(ltd|limited|dac|designated activity|plc|pte)\b') AS capital_vehicle,
        COALESCE(rc.dedicated, FALSE) OR COALESCE(ri.dedicated, FALSE) AS r7_held,
        COALESCE(rc.known, FALSE) OR COALESCE(ri.known, FALSE) AS r4_known
    FROM h
    LEFT JOIN _ref_id rc ON rc.id = h.cusip
    LEFT JOIN _ref_id ri ON ri.id = h.isin
)
SELECT
    *,
    regexp_matches(name_text, '(?i)\bre\b|reinsurance|\bpcc\b|protected cell|catastrophe|disaster relief')
        OR (regexp_matches(name_text, '(?i)\bibrd\b|international bank for reconstruction|intl bk recon')
            AND regexp_matches(name_text, '(?i)\b(car|cat)\b'))
        OR capital_vehicle AS r1_name,
    -- R1, strict: a vehicle-style name: "Re" (optionally a year or Roman numeral) then Ltd, Limited, DAC,
    -- Pte or plc; "Reinsurance" and a year; "PCC Ltd" or a protected cell (v3: "PCC" alone also named
    -- PCC Global plc, a company); a World Bank CAR, catastrophe or disaster-relief note; or (v3) a
    -- floating "Capital" vehicle. Required for medium confidence: in v1, medium-only hits were mostly
    -- company bonds abbreviating Real Estate or Resources as "RE".
    regexp_matches(name_text,
        '(?i)\bre\b(\s+(\d{4}|[ivx]+))?\s*[.,]?\s*(ltd|limited|dac|designated activity|pte|plc)\b'
        || '|reinsurance\s+\d{4}|\bpcc\.?\s*(ltd|limited)\b|protected cell|catastrophe|disaster relief'
        || '|(\bibrd\b|international bank for reconstruction|intl bk recon).*\b(car|cat)\b')
        OR (capital_vehicle AND is_floating) AS r1_vehicle
FROM n
WHERE regexp_matches(name_text, '(?i)\bre\b|reinsurance|\bpcc\b|protected cell|catastrophe|disaster relief|\bcar\b'
        || '|\bibrd\b|bank for reconstruction|bk recon|development bank')
   OR capital_vehicle OR r4_known OR r7_held OR same_id;

CREATE OR REPLACE TABLE mart_screen AS
WITH f AS (
    SELECT
        c.*,
        -- R2: a debt security of a corporate, other or non-US sovereign/supranational issuer (drops equity,
        -- municipal and US government debt).
        c.asset_cat = 'DBT' AND c.issuer_type IN ('CORP', 'OTHER', 'NUSS') AS r2_debt,
        date_diff('month', c.report_date, c.maturity_date) AS months_to_maturity,
        t.tbill_pct,  -- the latest T-bill on or before the report date
        -- R5: reinsurers' and insurers' own corporate debt, which shares the "Re" names; v3 adds Swiss Re
        -- AG (a bank's note linked to Swiss Re shares) and Crédito Real, a Mexican lender whose name ends
        -- "Entidad Re[gulada]" (SOFOM E.R.). v4 adds company debt found by reading every bond only the rules
        -- had identified: Reynolds Group ("/ RE"), the property trusts GPT RE and Vicinity Centres RE,
        -- Greenlight Capital Re's convertible notes and Peak Re's own notes; and Sector Re V, Swiss Re's
        -- sidecar, which Stone Ridge's schedules print under participation notes and quota shares.
        regexp_matches(c.name_text,
            '(?i)reinsurance gr(ou)?p\.?( of)?|everest re(insurance)? ?(group|grp|holdings?|hldg)|swiss re '
            || '(ag|finance|sub|america|ltd)|argentum netherlands|munich re\b|muenchener|hannover|\bscor\b'
            || '|wilton re|partnerre|renaissancere|arch capital|axis specialty|fidelis insurance'
            || '|reynolds group|\bgpt re\b|vicinity c(entres|ntrs)|greenlight capital re\b|peak re bvi'
            || '|sector re v\b|hamilton insurance|cr[eé]dito real|entidad re(gulada)?\b|\bsofom\b'
        ) AS r5_issuer,
        -- R6's security test (v4): any debt-like category. Some funds file cat bonds as asset-backed or
        -- structured notes, or a World Bank note's issuer as a US agency; equity, partnership interests
        -- and other assets stay out.
        COALESCE(c.asset_cat IN ('DBT', 'SN', 'ABS-O', 'ABS-MBS', 'ABS-CBDO'), FALSE) AS debt_like,
        -- R5: no positive coupon (sidecar and collateral notes report 0% or none).
        COALESCE(c.annualized_rate_pct, 0) <= 0 AS r5_no_coupon
    FROM _cand c
    ASOF LEFT JOIN _tbill t ON c.report_date >= t.d
),
g AS (
    SELECT
        f.*,
        CASE WHEN f.is_floating AND f.currency_code = 'USD' THEN f.annualized_rate_pct - f.tbill_pct END
            AS margin_pct,
        -- R3: matures within 8 years (or matured up to 2 years ago and still held, as in an extension).
        COALESCE(f.months_to_maturity BETWEEN -24 AND 96, FALSE) AS r3_term
    FROM f
),
r AS (
    SELECT
        g.*,
        -- R3, rate: a floating coupon 1-30 points over the T-bill (USD; other currencies have no T-bill).
        g.is_floating AND (g.currency_code <> 'USD' OR g.margin_pct BETWEEN 1 AND 30) AS r3_rate,
        g.r5_issuer OR g.r5_no_coupon AS r5_excluded
    FROM g
),
c AS (
    SELECT
        r.*,
        CASE
            WHEN (r.r1_name OR r.r7_held) AND r.r2_debt AND r.r3_term AND r.r3_rate AND NOT r.r5_excluded
                THEN 'high'
            WHEN r.r1_vehicle AND r.r2_debt AND r.r3_term AND NOT r.r5_excluded THEN 'medium'
        END AS rule_confidence
    FROM r
),
-- R6 evidence (v3): how many holdings (any fund, any report) the rules flag with high confidence, per
-- identifier. R6 holds when another holding than the row itself is one of them.
peer AS (
    SELECT id, COUNT(*) AS n_high FROM (
        SELECT cusip AS id FROM c WHERE rule_confidence = 'high'
        UNION ALL SELECT isin FROM c WHERE rule_confidence = 'high'
    ) WHERE id IS NOT NULL GROUP BY id
),
-- R8 evidence (v5): issuers with a floating note flagged high, by the issuer's name up to "Re" or
-- "Reinsurance" ("Matterhorn Re", "Residential Reinsurance" = "Residential Re").
s AS (
    SELECT c.*, NULLIF(regexp_replace(regexp_extract(
        trim(regexp_replace(lower(COALESCE(c.issuer_name, '')), '[^a-z0-9]+', ' ', 'g')),
        '^(.+? (re|reinsurance))\b', 1), ' reinsurance$', ' re'), '') AS vehicle
    FROM c
),
vehicles AS (SELECT DISTINCT vehicle FROM s WHERE rule_confidence = 'high' AND r1_name AND vehicle IS NOT NULL),
p AS (
    SELECT
        c.*,
        c.r5_no_coupon AND c.vehicle IN (SELECT vehicle FROM vehicles) AS r8_issuer,
        GREATEST(COALESCE(pc.n_high, 0), COALESCE(pi.n_high, 0))
            - CASE WHEN c.rule_confidence = 'high' THEN 1 ELSE 0 END > 0 AS r6_peer
    FROM s c
    LEFT JOIN peer pc ON pc.id = c.cusip
    LEFT JOIN peer pi ON pi.id = c.isin
)
SELECT
    p.quarter, p.accession, p.holding_id, p.fund_key, p.cik, p.report_date,
    p.issuer_name, p.issuer_title, p.issuer_lei, p.cusip, p.isin, p.ticker,
    p.asset_cat, p.issuer_type, p.country, p.currency_code, p.balance, p.unit, p.value_usd, p.pct_nav,
    p.price_pct, p.is_restricted, p.fair_value_level, p.maturity_date, p.months_to_maturity,
    p.coupon_type, p.annualized_rate_pct, p.tbill_pct, p.margin_pct,
    p.r1_name, p.r1_vehicle, p.r2_debt, p.r3_term, p.r3_rate, p.r4_known, p.r5_issuer, p.r5_no_coupon,
    p.r6_peer, p.r7_held, p.debt_like,
    COALESCE(p.r8_issuer, FALSE) AS r8_issuer,
    -- High: an R1 name or R7 holder, debt, term and rate, not R5. Medium: a vehicle name, debt and term,
    -- not R5 (the rate test failed); or (R6) any debt-like security whose identifier is flagged high in
    -- another holding. It is the same bond, so one fund's category, maturity (some give the final date),
    -- title or missing coupon does not decide whether it counts (v4; v3 only lifted the no-coupon test);
    -- or (R8, v5) a note with no coupon from an issuer whose other notes are flagged high: a cat bond sold at a
    -- discount (Gateway Re 2023-2 Class C, Matterhorn Re, Residential Re Class 1). Sidecars issue no such notes.
    CASE
        WHEN p.rule_confidence IS NOT NULL THEN p.rule_confidence
        WHEN p.r6_peer AND p.debt_like AND NOT p.r5_issuer THEN 'medium'
        WHEN p.r8_issuer AND p.r1_name AND p.r2_debt AND p.r3_term AND NOT p.r5_issuer THEN 'medium'
    END AS confidence,
    list_filter([
        CASE WHEN p.r1_name THEN 'R1' END, CASE WHEN p.r1_vehicle THEN 'R1vehicle' END,
        CASE WHEN p.r2_debt THEN 'R2' END,
        CASE WHEN p.r3_term THEN 'R3term' END, CASE WHEN p.r3_rate THEN 'R3rate' END,
        CASE WHEN p.r4_known THEN 'R4' END, CASE WHEN p.r5_issuer THEN 'R5issuer' END,
        CASE WHEN p.r5_no_coupon THEN 'R5nocoupon' END, CASE WHEN p.r6_peer THEN 'R6' END,
        CASE WHEN p.r7_held THEN 'R7' END,
        CASE WHEN p.r8_issuer THEN 'R8' END
    ], lambda x: x IS NOT NULL) AS rules
FROM p;

-- flag_rules: what the rules alone say (scored for recall); flag: rules or an already-known identifier.
ALTER TABLE mart_screen ADD COLUMN flag_rules BOOLEAN;
ALTER TABLE mart_screen ADD COLUMN flag BOOLEAN;
-- R4 counts only on a debt-like security (v4: in any of R6's categories): one fund reports four cat bond
-- ISINs against private-equity partnership interests (asset category OTHER, issuer type PF).
UPDATE mart_screen SET flag_rules = confidence IS NOT NULL, flag = confidence IS NOT NULL OR (r4_known AND debt_like);
