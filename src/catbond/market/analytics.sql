-- Market analytics over the marts (Phase 13; METHODOLOGY.md §11.7). Run by market/analytics.py on an in-memory
-- database where h, b, f, fp and p are the five marts read from data/market/ and fund_manager maps each fund
-- to a manager key. {PAR_PRICE_MAX} and {MIN_PAR} are filled in from marts.PAR_PRICE_MAX and
-- analytics.MIN_PAR.

-- Marks: every fund × report date × bond with a price per 100 of par.
CREATE OR REPLACE TEMP VIEW par_marks AS
SELECT h.fund_key, m.manager_key, h.report_date, DATE_TRUNC('month', h.report_date)::DATE AS mark_month,
       h.period, h.bond_key, h.price_pct, h.value_usd, h.balance, h.fair_value_level
FROM h JOIN fund_manager m USING (fund_key)
WHERE h.price_pct >= 0 AND h.price_pct <= {PAR_PRICE_MAX};  -- 0 is a total loss, a real mark

-- Mark dispersion: a bond marked by two or more funds in the same report month. Report dates are month-ends,
-- calendar or last business day (Pioneer 2022-07-29, Stone Ridge 2022-07-31: one valuation day), so the
-- month is the comparison key. Funds of one manager usually mark alike, so the cross-manager range compares
-- managers' average marks. Positions under {MIN_PAR} of par are left out: they are what is left of a note after
-- its principal was paid back or written off, and their "price" is not a view of the bond.
CREATE OR REPLACE TEMP VIEW dispersion_marks AS SELECT * FROM par_marks WHERE balance >= {MIN_PAR};

CREATE OR REPLACE TABLE dispersion_bond_month AS
WITH by_manager AS (
    SELECT bond_key, mark_month, manager_key, AVG(price_pct) AS price_pct
    FROM dispersion_marks GROUP BY ALL
),
mgr AS (
    SELECT bond_key, mark_month, COUNT(*) AS n_managers,
           MAX(price_pct) - MIN(price_pct) AS manager_range_pts
    FROM by_manager GROUP BY ALL
)
SELECT pm.bond_key, pm.mark_month, MIN(pm.report_date) AS first_report_date,
       MAX(pm.report_date) AS last_report_date, ANY_VALUE(pm.period) AS period,
       COUNT(*) AS n_funds, ANY_VALUE(mgr.n_managers) AS n_managers,
       ROUND(MIN(pm.price_pct), 6) AS min_price, ROUND(MAX(pm.price_pct), 6) AS max_price,
       ROUND(MEDIAN(pm.price_pct), 6) AS median_price,
       ROUND(MAX(pm.price_pct) - MIN(pm.price_pct), 6) AS range_pts,
       ROUND(STDDEV_SAMP(pm.price_pct), 6) AS sd_pts,
       ROUND(CASE WHEN ANY_VALUE(mgr.n_managers) >= 2 THEN ANY_VALUE(mgr.manager_range_pts) END, 6)
           AS manager_range_pts,
       COUNT(DISTINCT pm.fair_value_level) > 1 AS mixed_levels,
       ROUND(SUM(pm.value_usd), 2) AS value_usd
FROM dispersion_marks pm JOIN mgr USING (bond_key, mark_month)
GROUP BY pm.bond_key, pm.mark_month
HAVING COUNT(*) >= 2
ORDER BY pm.mark_month, pm.bond_key;

-- Fund flows: each fund's reports in period order, with the change since its previous report.
CREATE OR REPLACE TABLE fund_flows AS
WITH ordered AS (
    SELECT fp.fund_key, f.series_name, fp.period, fp.report_date, fp.net_assets_usd, fp.catbond_usd,
           fp.catbond_pct_nav, fp.n_bonds, p.complete,
           LAG(fp.period) OVER w AS prev_period,
           LAG(fp.net_assets_usd) OVER w AS prev_net_assets_usd,
           LAG(fp.catbond_usd) OVER w AS prev_catbond_usd
    FROM fp JOIN f USING (fund_key) JOIN p USING (period)
    WINDOW w AS (PARTITION BY fp.fund_key ORDER BY fp.period)
)
SELECT *,
       net_assets_usd - prev_net_assets_usd AS d_net_assets_usd,
       catbond_usd - prev_catbond_usd AS d_catbond_usd,
       CASE WHEN catbond_usd > 0 AND COALESCE(prev_catbond_usd, 0) = 0 THEN 'entry'
            WHEN catbond_usd = 0 AND prev_catbond_usd > 0 THEN 'exit'
            WHEN catbond_usd > 0 THEN 'holding'
            ELSE 'none' END AS status
FROM ordered
ORDER BY fund_key, period;

-- Same fund, consecutive reports: price changes of bonds held at both (alerts use the >= 10 point drops).
CREATE OR REPLACE TABLE mark_changes AS
WITH latest AS (
    SELECT h.* FROM h JOIN par_marks USING (fund_key, report_date, bond_key) WHERE h.latest_in_period
),
paired AS (
    SELECT fund_key, bond_key, period, report_date, price_pct, value_usd,
           LAG(period) OVER w AS prev_period, LAG(report_date) OVER w AS prev_report_date,
           LAG(price_pct) OVER w AS prev_price_pct
    FROM latest
    WINDOW w AS (PARTITION BY fund_key, bond_key ORDER BY period)
)
SELECT fund_key, bond_key, period, report_date, prev_period, prev_report_date, prev_price_pct, price_pct,
       ROUND(price_pct - prev_price_pct, 6) AS d_price, value_usd
FROM paired
WHERE prev_period IS NOT NULL
ORDER BY period, fund_key, bond_key;
