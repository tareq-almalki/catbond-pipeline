-- Analytics views. Plain SQL that runs on DuckDB and Postgres (window functions, no vendor extensions).

-- Event-linked bonds only, from each period's chosen (non-superseded) documents, with bond and deal metadata.
CREATE OR REPLACE VIEW v_catbond_holdings AS
SELECT
  h.period_date,
  h.accession,
  h.bond_id,
  h.description,
  b.deal_name,
  b.class,
  b.cusip,
  b.isin,
  h.region,
  -- one 2024-04-30 heading reads 'Mortality/Longevity'; every other period uses the longer label
  CASE WHEN h.peril = 'Mortality/Longevity' THEN 'Mortality/Longevity/Disease' ELSE h.peril END AS peril,
  h.region || ' / ' || CASE WHEN h.peril = 'Mortality/Longevity' THEN 'Mortality/Longevity/Disease' ELSE h.peril END
    AS region_peril,
  h.currency,
  h.fx_rate,
  h.principal,
  h.principal_usd,
  h.fair_value_usd,
  h.xml_value_usd,
  h.cost_usd,
  h.price_pct,
  h.pct_nav,
  h.acquisition_date,
  h.maturity_date,
  h.coupon_index,
  h.spread_bps,
  h.fixed_rate_pct,
  h.current_rate_pct,
  h.coupon_parsed,
  (h.spread_bps = 0) AS zero_margin,
  h.fair_value_level,
  h.match_method,
  h.bond_id_source,
  p.net_assets_usd,
  bm.deal_key,
  m.sponsor,
  m.trigger_type,
  m.expected_loss_pct,
  m.attachment_prob_pct,
  m.exhaustion_prob_pct,
  m.covered_area,
  m.source_url AS metadata_source_url,
  m.verified AS metadata_verified,
  (m.deal_key IS NULL) AS metadata_missing
FROM holdings h
JOIN periods p ON p.period_date = h.period_date AND p.accession = h.accession
JOIN bonds b ON b.bond_id = h.bond_id
LEFT JOIN bond_metadata bm ON bm.bond_id = h.bond_id
LEFT JOIN deal_metadata m ON m.deal_key = bm.deal_key
WHERE h.section = 'EVENT LINKED BONDS';

-- Period x region x peril: fair value, share of the cat bond book, share of NAV.
CREATE OR REPLACE VIEW v_exposure_by_region_peril AS
SELECT
  period_date,
  region,
  peril,
  COUNT(*) AS n_bonds,
  SUM(fair_value_usd) AS fair_value_usd,
  100.0 * SUM(fair_value_usd) / SUM(SUM(fair_value_usd)) OVER (PARTITION BY period_date) AS pct_book,
  100.0 * SUM(fair_value_usd) / MAX(net_assets_usd) AS pct_nav
FROM v_catbond_holdings
GROUP BY period_date, region, peril;

-- Same by peril only and by region only (convenient for stacked charts).
CREATE OR REPLACE VIEW v_exposure_by_peril AS
SELECT
  period_date,
  peril,
  COUNT(*) AS n_bonds,
  SUM(fair_value_usd) AS fair_value_usd,
  100.0 * SUM(fair_value_usd) / SUM(SUM(fair_value_usd)) OVER (PARTITION BY period_date) AS pct_book
FROM v_catbond_holdings
GROUP BY period_date, peril;

CREATE OR REPLACE VIEW v_exposure_by_region AS
SELECT
  period_date,
  region,
  COUNT(*) AS n_bonds,
  SUM(fair_value_usd) AS fair_value_usd,
  100.0 * SUM(fair_value_usd) / SUM(SUM(fair_value_usd)) OVER (PARTITION BY period_date) AS pct_book
FROM v_catbond_holdings
GROUP BY period_date, region;

-- Trigger type, where deal metadata exists ('unknown' otherwise).
CREATE OR REPLACE VIEW v_exposure_by_trigger AS
SELECT
  period_date,
  COALESCE(trigger_type, 'unknown') AS trigger_type,
  COUNT(*) AS n_bonds,
  SUM(fair_value_usd) AS fair_value_usd,
  100.0 * SUM(fair_value_usd) / SUM(SUM(fair_value_usd)) OVER (PARTITION BY period_date) AS pct_book
FROM v_catbond_holdings
GROUP BY period_date, COALESCE(trigger_type, 'unknown');

-- Concentration of bond weights within the cat bond book: top-10 share and Herfindahl index.
CREATE OR REPLACE VIEW v_concentration AS
WITH w AS (
  SELECT
    period_date,
    bond_id,
    fair_value_usd / SUM(fair_value_usd) OVER (PARTITION BY period_date) AS weight,
    ROW_NUMBER() OVER (PARTITION BY period_date ORDER BY fair_value_usd DESC, bond_id) AS rnk
  FROM v_catbond_holdings
)
SELECT
  period_date,
  COUNT(*) AS n_bonds,
  100.0 * SUM(CASE WHEN rnk <= 10 THEN weight ELSE 0 END) AS top10_pct,
  SUM(weight * weight) AS hhi,
  1.0 / NULLIF(SUM(weight * weight), 0) AS effective_n
FROM w
GROUP BY period_date;

-- Bond x period marks with the change since the bond's previous observation.
CREATE OR REPLACE VIEW v_mark_history AS
SELECT
  bond_id,
  description,
  region,
  peril,
  period_date,
  price_pct,
  fair_value_usd,
  principal_usd,
  LAG(period_date) OVER (PARTITION BY bond_id ORDER BY period_date) AS prev_period_date,
  LAG(price_pct) OVER (PARTITION BY bond_id ORDER BY period_date) AS prev_price_pct,
  price_pct - LAG(price_pct) OVER (PARTITION BY bond_id ORDER BY period_date) AS price_change_pct,
  maturity_date,
  (maturity_date < period_date) AS past_maturity,
  (price_pct < 80) AS impaired
FROM v_catbond_holdings;

-- Weighted-average coupon margin of the book, and of the quarter's new acquisitions.
-- Zero-margin (discount) notes and fixed coupons are excluded from the averages and counted separately.
CREATE OR REPLACE VIEW v_spread_history AS
WITH h AS (
  SELECT
    v.*,
    LAG(v.period_date) OVER (PARTITION BY v.bond_id ORDER BY v.period_date) AS prev_held,
    (SELECT MAX(p2.period_date) FROM periods p2 WHERE p2.period_date < v.period_date) AS prev_period
  FROM v_catbond_holdings v
)
SELECT
  period_date,
  SUM(CASE WHEN spread_bps > 0 THEN fair_value_usd * spread_bps END)
    / NULLIF(SUM(CASE WHEN spread_bps > 0 THEN fair_value_usd END), 0) AS book_wavg_spread_bps,
  COUNT(CASE WHEN spread_bps > 0 THEN 1 END) AS book_n_with_spread,
  COUNT(CASE WHEN spread_bps = 0 THEN 1 END) AS book_n_zero_margin,
  SUM(CASE WHEN spread_bps > 0 AND is_new THEN fair_value_usd * spread_bps END)
    / NULLIF(SUM(CASE WHEN spread_bps > 0 AND is_new THEN fair_value_usd END), 0)
    AS new_wavg_spread_bps,
  COUNT(CASE WHEN is_new THEN 1 END) AS new_n_bonds,
  SUM(CASE WHEN is_new THEN fair_value_usd ELSE 0 END) AS new_fair_value_usd
FROM (
  -- New purchase: acquired after the previous period AND not held at the previous period. Early (2019-2020)
  -- schedules give the latest add-on date as the acquisition date, so the date alone counts top-ups as new.
  SELECT *, COALESCE(acquisition_date > prev_period AND prev_held IS DISTINCT FROM prev_period, FALSE) AS is_new
  FROM h
)
GROUP BY period_date;

-- Fair value by year of scheduled maturity.
CREATE OR REPLACE VIEW v_maturity_ladder AS
SELECT
  period_date,
  EXTRACT(YEAR FROM maturity_date) AS maturity_year,
  COUNT(*) AS n_bonds,
  SUM(fair_value_usd) AS fair_value_usd,
  100.0 * SUM(fair_value_usd) / SUM(SUM(fair_value_usd)) OVER (PARTITION BY period_date) AS pct_book
FROM v_catbond_holdings
GROUP BY period_date, EXTRACT(YEAR FROM maturity_date);

-- One line per period: size, share of NAV, spread, EL where known, marks, metadata coverage.
CREATE OR REPLACE VIEW v_book_summary AS
SELECT
  v.period_date,
  COUNT(*) AS n_bonds,
  SUM(v.fair_value_usd) AS catbond_value_usd,
  MAX(v.net_assets_usd) AS net_assets_usd,
  100.0 * SUM(v.fair_value_usd) / MAX(v.net_assets_usd) AS catbond_pct_nav,
  MAX(p.elb_pct_nav_reported) AS catbond_pct_nav_reported,
  SUM(CASE WHEN v.spread_bps > 0 THEN v.fair_value_usd * v.spread_bps END)
    / NULLIF(SUM(CASE WHEN v.spread_bps > 0 THEN v.fair_value_usd END), 0) AS wavg_spread_bps,
  SUM(CASE WHEN v.expected_loss_pct IS NOT NULL THEN v.fair_value_usd * v.expected_loss_pct END)
    / NULLIF(SUM(CASE WHEN v.expected_loss_pct IS NOT NULL THEN v.fair_value_usd END), 0) AS wavg_el_pct,
  100.0 * SUM(CASE WHEN NOT v.metadata_missing THEN v.fair_value_usd ELSE 0 END) / SUM(v.fair_value_usd)
    AS metadata_coverage_pct,
  SUM(v.fair_value_usd * v.price_pct) / NULLIF(SUM(CASE WHEN v.price_pct IS NOT NULL THEN v.fair_value_usd END), 0)
    AS wavg_price_pct,
  -- Aggregate price: total fair value / total principal (USD), so written-down bonds count at their par.
  100.0 * SUM(CASE WHEN v.price_pct IS NOT NULL THEN v.fair_value_usd END)
    / NULLIF(SUM(CASE WHEN v.price_pct IS NOT NULL THEN v.principal_usd END), 0) AS par_price_pct,
  COUNT(CASE WHEN v.price_pct < 80 THEN 1 END) AS n_impaired,
  COUNT(CASE WHEN v.maturity_date < v.period_date THEN 1 END) AS n_past_maturity
FROM v_catbond_holdings v
JOIN periods p ON p.period_date = v.period_date
GROUP BY v.period_date;
