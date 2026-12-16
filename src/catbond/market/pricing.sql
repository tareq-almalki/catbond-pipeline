-- Cat bond pricing over the marts (METHODOLOGY.md §11.9). Inputs: h, b, p and fund_manager (analytics.connect).

-- Holdings with a margin: USD floating or variable coupons, 1 to 30 points over the 3-month T-bill (the
-- screener's range). Under 1 point is a discount note, a bond past its scheduled date, or a new bond whose
-- first coupon is not set yet.
CREATE OR REPLACE TABLE _margin_all AS
SELECT h.bond_key, h.period, h.report_date, h.fund_key, m.manager_key, h.value_usd, h.annualized_rate_pct,
       h.margin_pct, CASE WHEN h.price_pct <= {PAR_PRICE_MAX} THEN h.price_pct END AS price_pct
FROM h JOIN fund_manager m USING (fund_key)
WHERE h.latest_in_period AND h.currency_code = 'USD' AND h.margin_pct IS NOT NULL;

-- Funds that report the spread alone as the coupon rate, so rate minus T-bill is too low by the T-bill: over
-- bond-periods other managers also report, with the T-bill above 1%, the fund's whole rate is within 0.3
-- points of their median margin more than half the time (at least 20 comparisons).
CREATE OR REPLACE TABLE pricing_spread_only_fund AS
WITH pairs AS (
    SELECT a.fund_key, a.bond_key, a.period, a.annualized_rate_pct, MEDIAN(o.margin_pct) AS others
    FROM _margin_all a JOIN _margin_all o
      ON o.bond_key = a.bond_key AND o.period = a.period AND o.manager_key <> a.manager_key
    WHERE a.annualized_rate_pct - a.margin_pct > 1 AND o.margin_pct BETWEEN 1 AND 30
    GROUP BY ALL
)
SELECT fund_key, COUNT(*) AS n_compared,
       ROUND(AVG((abs(annualized_rate_pct - others) <= 0.3)::INT), 4) AS share_spread_only
FROM pairs GROUP BY fund_key
HAVING COUNT(*) >= 20 AND AVG((abs(annualized_rate_pct - others) <= 0.3)::INT) > 0.5
ORDER BY fund_key;

-- One row per bond and period. Each manager counts once (the median of its funds), then the median of managers.
-- spread_at_mark = margin + (100 - price) / years to scheduled maturity: a simple spread at the funds' prices,
-- for bonds priced 80 or more with at least a year to go.
CREATE OR REPLACE TABLE pricing_bond_period AS
WITH by_manager AS (
    SELECT bond_key, period, manager_key, MEDIAN(margin_pct) AS margin_pct, MEDIAN(price_pct) AS price_pct,
           SUM(value_usd) AS value_usd, MAX(report_date) AS report_date
    FROM _margin_all
    WHERE margin_pct BETWEEN 1 AND 30
      AND fund_key NOT IN (SELECT fund_key FROM pricing_spread_only_fund)
    GROUP BY ALL
),
by_bond AS (
    SELECT bond_key, period, MAX(report_date) AS report_date, COUNT(*) AS n_managers,
           MEDIAN(margin_pct) AS margin_pct, MIN(margin_pct) AS min_margin_pct, MAX(margin_pct) AS max_margin_pct,
           MEDIAN(price_pct) AS price_pct, SUM(value_usd) AS value_usd
    FROM by_manager GROUP BY ALL
),
with_term AS (
    SELECT x.*, date_diff('day', x.report_date, b.maturity_date) / 365.25 AS years_to_maturity,
           COALESCE(b.peril, 'Unclassified') AS peril
    FROM by_bond x JOIN b USING (bond_key)
)
SELECT bond_key, period, report_date, peril, n_managers, ROUND(value_usd, 2) AS value_usd,
       ROUND(margin_pct, 4) AS margin_pct, ROUND(min_margin_pct, 4) AS min_margin_pct,
       ROUND(max_margin_pct, 4) AS max_margin_pct, ROUND(price_pct, 4) AS price_pct,
       ROUND(years_to_maturity, 3) AS years_to_maturity,
       CASE WHEN price_pct >= 80 AND years_to_maturity >= 1
            THEN ROUND(margin_pct + (100 - price_pct) / years_to_maturity, 4) END AS spread_at_mark_pct
FROM with_term ORDER BY bond_key, period;

-- Medians by period, for all bonds and by peril. Both medians use the same bonds (those with a spread at mark).
CREATE OR REPLACE TABLE pricing_by_period AS
SELECT x.period, p.complete, COALESCE(x.peril, 'All') AS peril, COUNT(*) AS n_bonds,
       ROUND(MEDIAN(x.margin_pct), 4) AS median_margin_pct,
       ROUND(MEDIAN(x.spread_at_mark_pct), 4) AS median_spread_at_mark_pct,
       ROUND(quantile_cont(x.spread_at_mark_pct, 0.25), 4) AS p25_spread_at_mark_pct,
       ROUND(quantile_cont(x.spread_at_mark_pct, 0.75), 4) AS p75_spread_at_mark_pct
FROM pricing_bond_period x JOIN p USING (period)
WHERE x.spread_at_mark_pct IS NOT NULL
GROUP BY GROUPING SETS ((x.period, p.complete), (x.period, p.complete, x.peril))
ORDER BY x.period, COALESCE(x.peril, 'All');

-- New bonds: first held by any fund in a complete period from 2020Q1 (2019Q4 is the first one, so everything
-- in it looks new), at least 300 days before the scheduled maturity. Margin at issue: the median of the
-- bond's margins in its first four periods, which steps over a first coupon not set yet.
CREATE OR REPLACE TABLE pricing_new_bond AS
WITH firsts AS (
    SELECT *, ROW_NUMBER() OVER (PARTITION BY bond_key ORDER BY period) AS k FROM pricing_bond_period
)
SELECT b.bond_key, b.first_period AS period, left(b.first_period, 4) AS year,
       COALESCE(b.peril, 'Unclassified') AS peril, b.maturity_date,
       ROUND(MEDIAN(f.margin_pct), 4) AS issue_margin_pct, COUNT(*) AS n_periods_used
FROM b JOIN p ON p.period = b.first_period AND p.complete
JOIN firsts f ON f.bond_key = b.bond_key AND f.k <= 4
WHERE b.first_period >= '2020Q1' AND date_diff('day', b.first_report_date, b.maturity_date) >= 300
GROUP BY ALL ORDER BY b.bond_key;

CREATE OR REPLACE TABLE pricing_new_by_year AS
SELECT year, COALESCE(peril, 'All') AS peril, COUNT(*) AS n_bonds, MAX(period) AS last_period,
       ROUND(MEDIAN(issue_margin_pct), 4) AS median_margin_pct,
       ROUND(quantile_cont(issue_margin_pct, 0.25), 4) AS p25_margin_pct,
       ROUND(quantile_cont(issue_margin_pct, 0.75), 4) AS p75_margin_pct
FROM pricing_new_bond GROUP BY GROUPING SETS ((year), (year, peril))
ORDER BY year, COALESCE(peril, 'All');
