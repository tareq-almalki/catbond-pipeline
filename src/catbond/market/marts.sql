-- Market marts, rebuilt from the screener's flagged holdings (mart_screen.flag) and the bond key marts.py
-- gave each of them (mart_holding_bond). Inputs also: stg_filing, stg_fund, ref_v1_bond (v1's bonds and
-- labels; empty without a v1 warehouse) and _loaded_quarter (zip quarters in the raw layer).
-- Rules and the evidence for them: METHODOLOGY.md §11.5.

-- Every current report of every fund: period (calendar quarter of the report date) and whether it is the
-- fund's latest report in that period. A report filed in several parts has one row.
CREATE OR REPLACE TEMP TABLE _report AS
WITH r AS (
    SELECT fund_key, report_date,
           strftime(report_date, '%Y') || 'Q' || quarter(report_date) AS period,
           ARG_MAX(cik, accession) AS cik,
           MAX(net_assets_usd) AS net_assets_usd,
           STRING_AGG(DISTINCT accession, ' ' ORDER BY accession) AS accessions
    FROM stg_filing
    WHERE status = 'current' AND report_date IS NOT NULL
    GROUP BY fund_key, report_date
)
SELECT *, report_date = MAX(report_date) OVER (PARTITION BY fund_key, period) AS latest_in_period
FROM r;

CREATE OR REPLACE TEMP TABLE _cb AS
SELECT s.*, b.bond_key, b.id_method
FROM mart_screen s
JOIN mart_holding_bond b USING (quarter, holding_id)
WHERE s.flag;

-- One row per fund × report date × bond. Lots of the same bond in one report are summed; the price is the
-- balance-weighted price of the lots (only when all lots have one and share a currency). Text fields come
-- from the largest lot. Sums are rounded (dollars to the cent) so a rebuild gives identical files: the
-- order in which DuckDB adds floating-point values varies between runs.
CREATE OR REPLACE TABLE mart_catbond_holding AS
SELECT
    r.period,
    c.report_date,
    c.fund_key,
    ANY_VALUE(r.cik) AS cik,
    c.bond_key,
    r.latest_in_period,
    FIRST(c.issuer_name ORDER BY c.value_usd DESC NULLS LAST, c.holding_id) AS issuer_name,
    FIRST(c.issuer_title ORDER BY c.value_usd DESC NULLS LAST, c.holding_id) AS issuer_title,
    MIN(c.cusip) AS cusip,
    MIN(c.isin) AS isin,
    COUNT(*) AS n_lots,
    STRING_AGG(DISTINCT c.accession, ' ' ORDER BY c.accession) AS accessions,
    CASE WHEN COUNT(DISTINCT c.currency_code) <= 1 THEN ANY_VALUE(c.currency_code) END AS currency_code,
    CASE WHEN COUNT(DISTINCT c.unit) <= 1 THEN ANY_VALUE(c.unit) END AS unit,
    CASE WHEN COUNT(DISTINCT c.unit) <= 1 AND COUNT(DISTINCT c.currency_code) <= 1
         THEN ROUND(SUM(c.balance), 4) END AS balance,
    ROUND(SUM(c.value_usd), 2) AS value_usd,
    ROUND(SUM(c.pct_nav), 8) AS pct_nav,
    CASE WHEN COUNT(c.price_pct) = COUNT(*) AND COUNT(DISTINCT c.currency_code) <= 1
         THEN ROUND(SUM(c.price_pct * c.balance) / NULLIF(SUM(c.balance), 0), 6) END AS price_pct,
    MIN(c.maturity_date) AS maturity_date,
    FIRST(c.coupon_type ORDER BY c.value_usd DESC NULLS LAST, c.holding_id) AS coupon_type,
    FIRST(c.annualized_rate_pct ORDER BY c.value_usd DESC NULLS LAST, c.holding_id) AS annualized_rate_pct,
    FIRST(c.margin_pct ORDER BY c.value_usd DESC NULLS LAST, c.holding_id) AS margin_pct,
    STRING_AGG(DISTINCT c.fair_value_level, ' ' ORDER BY c.fair_value_level) AS fair_value_level,
    BOOL_OR(c.is_restricted) AS is_restricted,
    CASE WHEN BOOL_OR(c.confidence = 'high') THEN 'high'
         WHEN BOOL_OR(c.confidence = 'medium') THEN 'medium' END AS confidence,
    -- 'rules': the screener's rules flagged it; 'known_identifier': only its CUSIP/ISIN (R4) did.
    CASE WHEN BOOL_OR(c.flag_rules) THEN 'rules' ELSE 'known_identifier' END AS flagged_by,
    list_sort(list_distinct(flatten(LIST(c.rules)))) AS rules,
    CASE WHEN BOOL_OR(c.id_method = 'identifier') THEN 'identifier'
         WHEN BOOL_OR(c.id_method = 'name+maturity') THEN 'name+maturity'
         ELSE 'name_only' END AS id_method,
    ANY_VALUE(c.screener_version) AS screener_version
FROM _cb c
JOIN _report r USING (fund_key, report_date)
GROUP BY r.period, c.report_date, c.fund_key, c.bond_key, r.latest_in_period;

-- Scheduled and final maturity per bond (METHODOLOGY §11.5). Funds report either date for the same bond.
-- A report is set aside when the same fund reported a date over 31 days later both before and after it, and no
-- other report supports it. maturity_date: the most-reported date within 31 days of the earliest one left.
-- final_maturity_date: the same at the latest one, NULL when that is within 31 days of maturity_date.
CREATE OR REPLACE TEMP TABLE _bond_maturity AS
WITH fund_dates AS (
    SELECT *,
        MAX(maturity_date) OVER (PARTITION BY bond_key, fund_key ORDER BY report_date
            RANGE BETWEEN UNBOUNDED PRECEDING AND INTERVAL 1 DAY PRECEDING) AS before_max,
        MAX(maturity_date) OVER (PARTITION BY bond_key, fund_key ORDER BY report_date
            RANGE BETWEEN INTERVAL 1 DAY FOLLOWING AND UNBOUNDED FOLLOWING) AS after_max
    FROM (SELECT DISTINCT bond_key, fund_key, report_date, maturity_date
          FROM mart_catbond_holding WHERE maturity_date IS NOT NULL)
),
marked AS (
    SELECT *, COALESCE(before_max > maturity_date + 31 AND after_max > maturity_date + 31, FALSE) AS reverted
    FROM fund_dates
),
kept AS (
    SELECT * FROM marked m
    WHERE NOT reverted OR EXISTS (
        SELECT 1 FROM marked o
        WHERE o.bond_key = m.bond_key AND NOT o.reverted
          AND abs(date_diff('day', o.maturity_date, m.maturity_date)) <= 31)
),
counted AS (
    SELECT bond_key, maturity_date, COUNT(*) AS n,
           MIN(maturity_date) OVER (PARTITION BY bond_key) AS lo,
           MAX(maturity_date) OVER (PARTITION BY bond_key) AS hi
    FROM kept GROUP BY bond_key, maturity_date
),
ends AS (
    SELECT bond_key,
        FIRST(maturity_date ORDER BY n DESC, maturity_date) FILTER (WHERE maturity_date <= lo + 31) AS scheduled,
        FIRST(maturity_date ORDER BY n DESC, maturity_date) FILTER (WHERE maturity_date >= hi - 31) AS final
    FROM counted GROUP BY bond_key
)
SELECT bond_key, scheduled AS maturity_date,
       CASE WHEN final > scheduled + 31 THEN final END AS final_maturity_date
FROM ends;

-- One row per bond: identifiers, the most-reported name, currency and coupon type, its scheduled and final
-- maturity, when and by how many funds it was held, and v1's labels (deal, class, region, peril) when Stone
-- Ridge holds or held it.
-- Region and peril are never guessed: a bond v1 does not know has none ("unclassified").
CREATE OR REPLACE TABLE mart_bond AS
WITH top_name AS (
    SELECT bond_key, issuer_name, issuer_title FROM (
        SELECT bond_key, issuer_name, issuer_title, COUNT(*) AS n FROM _cb GROUP BY ALL
    )
    QUALIFY ROW_NUMBER() OVER (PARTITION BY bond_key ORDER BY n DESC, issuer_title, issuer_name) = 1
),
top_terms AS (
    SELECT bond_key, currency_code, coupon_type FROM (
        SELECT bond_key, currency_code, coupon_type, COUNT(*) AS n FROM _cb GROUP BY ALL
    )
    QUALIFY ROW_NUMBER() OVER (PARTITION BY bond_key ORDER BY n DESC, currency_code, coupon_type) = 1
),
v1 AS (
    SELECT b.bond_key, v.bond_id AS v1_bond_id, v.deal_name, v.class, v.region, v.peril, v.section AS v1_section
    FROM (SELECT DISTINCT bond_key, cusip, isin FROM _cb) b
    JOIN ref_v1_bond v ON v.bond_id = b.bond_key OR v.cusip = b.cusip OR v.isin = b.isin
    QUALIFY ROW_NUMBER() OVER (
        PARTITION BY b.bond_key
        ORDER BY (v.bond_id = b.bond_key) DESC, (v.section = 'EVENT LINKED BONDS') DESC, v.bond_id) = 1
),
held AS (
    SELECT bond_key,
           MIN(period) AS first_period, MAX(period) AS last_period,
           MIN(report_date) AS first_report_date, MAX(report_date) AS last_report_date,
           COUNT(DISTINCT period) AS n_periods,
           COUNT(DISTINCT fund_key) AS n_funds,
           COUNT(*) AS n_fund_reports,
           MAX(value_usd) AS max_position_usd
    FROM mart_catbond_holding
    WHERE latest_in_period
    GROUP BY bond_key
),
per_period AS (
    SELECT bond_key, period, COUNT(DISTINCT fund_key) AS funds, ROUND(SUM(value_usd), 2) AS usd
    FROM mart_catbond_holding WHERE latest_in_period GROUP BY ALL
),
ids AS (
    SELECT bond_key,
           list_sort(list_distinct(LIST(cusip))) AS cusips,
           list_sort(list_distinct(LIST(isin))) AS isins,
           COUNT(DISTINCT maturity_date) AS n_maturities,
           CASE WHEN BOOL_OR(id_method = 'identifier') THEN 'identifier'
                WHEN BOOL_OR(id_method = 'name+maturity') THEN 'name+maturity'
                ELSE 'name_only' END AS id_method
    FROM _cb GROUP BY bond_key
)
SELECT
    i.bond_key,
    CASE WHEN i.bond_key LIKE 'H%' AND length(i.bond_key) = 13 THEN 'name'
         WHEN length(i.bond_key) = 9 THEN 'cusip' ELSE 'isin' END AS id_source,
    i.id_method,
    i.cusips, i.isins,
    n.issuer_name, n.issuer_title,
    m.maturity_date, m.final_maturity_date, i.n_maturities, t.currency_code, t.coupon_type,
    v1.v1_bond_id, v1.deal_name, v1.class, v1.region, v1.peril, v1.v1_section,
    h.first_period, h.last_period, h.first_report_date, h.last_report_date, h.n_periods, h.n_funds,
    h.n_fund_reports, h.max_position_usd,
    (SELECT MAX(funds) FROM per_period p WHERE p.bond_key = i.bond_key) AS max_funds_in_period,
    (SELECT usd FROM per_period p WHERE p.bond_key = i.bond_key AND p.period = h.last_period) AS last_period_usd
FROM ids i
JOIN top_name n USING (bond_key)
JOIN top_terms t USING (bond_key)
LEFT JOIN _bond_maturity m USING (bond_key)
LEFT JOIN v1 USING (bond_key)
LEFT JOIN held h USING (bond_key);

-- One row per fund × period, for every fund that held a cat bond in any period: its latest report in the
-- period, net assets, and cat bond value (0 when it reported and held none, so exits show).
CREATE OR REPLACE TABLE mart_fund_period AS
WITH funds AS (SELECT DISTINCT fund_key FROM _cb),
cb AS (
    SELECT h.fund_key, h.report_date,
           ROUND(SUM(h.value_usd), 2) AS catbond_usd,
           COUNT(*) AS n_bonds,
           SUM(h.n_lots) AS n_lots,
           ROUND(SUM(h.value_usd) FILTER (WHERE h.flagged_by = 'rules'), 2) AS usd_by_rules,
           ROUND(SUM(h.value_usd) FILTER (WHERE b.region IS NOT NULL), 2) AS usd_classified
    FROM mart_catbond_holding h JOIN mart_bond b USING (bond_key)
    GROUP BY ALL
)
SELECT
    r.fund_key, r.period, r.report_date, r.cik, r.accessions, r.net_assets_usd,
    COALESCE(cb.catbond_usd, 0) AS catbond_usd,
    ROUND(100 * COALESCE(cb.catbond_usd, 0) / NULLIF(r.net_assets_usd, 0), 8) AS catbond_pct_nav,
    COALESCE(cb.n_bonds, 0) AS n_bonds,
    COALESCE(cb.n_lots, 0) AS n_lots,
    COALESCE(cb.usd_by_rules, 0) AS usd_by_rules,
    COALESCE(cb.usd_classified, 0) AS usd_classified
FROM _report r
JOIN funds USING (fund_key)
LEFT JOIN cb USING (fund_key, report_date)
WHERE r.latest_in_period;

-- One row per fund that ever held a cat bond.
CREATE OR REPLACE TABLE mart_fund AS
SELECT
    p.fund_key,
    s.series_id, s.cik, s.registrant_name, s.series_name, s.series_lei,
    MIN(p.period) FILTER (WHERE p.catbond_usd > 0) AS first_period,
    MAX(p.period) FILTER (WHERE p.catbond_usd > 0) AS last_period,
    COUNT(*) FILTER (WHERE p.catbond_usd > 0) AS n_periods_holding,
    COUNT(*) AS n_periods_reported,
    MAX(p.catbond_usd) AS peak_catbond_usd,
    FIRST(p.period ORDER BY p.catbond_usd DESC, p.period) AS peak_period,
    MAX(p.period) AS latest_period,
    FIRST(p.catbond_usd ORDER BY p.period DESC) AS latest_catbond_usd,
    FIRST(p.catbond_pct_nav ORDER BY p.period DESC) AS latest_catbond_pct_nav
FROM mart_fund_period p
JOIN stg_fund s USING (fund_key)
GROUP BY ALL;

-- One row per period with cat bond holdings. complete: the zips for the period's quarter and the next one
-- are loaded, so (late filings aside) every fund's report for it is in.
CREATE OR REPLACE TABLE mart_period AS
WITH rep AS (
    SELECT period, COUNT(*) AS n_funds_reporting FROM _report WHERE latest_in_period GROUP BY period
),
h AS (
    SELECT h.period,
           COUNT(DISTINCT h.fund_key) FILTER (WHERE h.value_usd > 0) AS n_funds_holding,
           COUNT(DISTINCT h.bond_key) AS n_bonds,
           COUNT(*) AS n_holdings,
           ROUND(SUM(h.value_usd), 2) AS catbond_usd,
           ROUND(COALESCE(SUM(h.value_usd) FILTER (WHERE h.flagged_by = 'rules'), 0), 2) AS usd_by_rules,
           ROUND(COALESCE(SUM(h.value_usd) FILTER (WHERE b.v1_bond_id IS NOT NULL), 0), 2) AS usd_known_to_v1,
           ROUND(COALESCE(SUM(h.value_usd) FILTER (WHERE b.region IS NOT NULL), 0), 2) AS usd_classified
    FROM mart_catbond_holding h JOIN mart_bond b USING (bond_key)
    WHERE h.latest_in_period
    GROUP BY h.period
),
nxt AS (
    SELECT period,
           CASE WHEN right(period, 1) = '4' THEN (CAST(left(period, 4) AS INTEGER) + 1)::VARCHAR || 'Q1'
                ELSE left(period, 5) || (CAST(right(period, 1) AS INTEGER) + 1)::VARCHAR END AS next_period
    FROM h
)
SELECT
    h.period,
    h.period IN (SELECT q FROM _loaded_quarter) AND x.next_period IN (SELECT q FROM _loaded_quarter) AS complete,
    rep.n_funds_reporting,
    h.n_funds_holding, h.n_bonds, h.n_holdings, h.catbond_usd, h.usd_by_rules, h.usd_known_to_v1,
    h.usd_classified
FROM h
JOIN nxt x USING (period)
LEFT JOIN rep USING (period);
