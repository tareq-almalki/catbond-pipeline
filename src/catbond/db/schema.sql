-- Warehouse schema. DuckDB is the primary target; types and syntax are kept Postgres-compatible.

CREATE TABLE IF NOT EXISTS filings (
  accession TEXT PRIMARY KEY,
  cik TEXT,
  form_type TEXT,
  filed_date DATE,
  period_date DATE,
  series_id TEXT,
  is_amendment BOOLEAN,
  superseded BOOLEAN,
  used_as TEXT,                       -- xml | html | fallback | NULL (not used)
  net_assets_usd DOUBLE PRECISION,    -- from the N-PORT XML (NPORT-P only)
  total_assets_usd DOUBLE PRECISION,
  source_url TEXT,
  ingested_at TIMESTAMP
);

-- One row per quarter-end: the documents chosen and the totals the schedule reports.
CREATE TABLE IF NOT EXISTS periods (
  period_date DATE PRIMARY KEY,
  accession TEXT,                     -- primary filing: NPORT-P, else the schedule's filing
  xml_accession TEXT,
  html_accession TEXT,
  html_source TEXT,                   -- NPORT Part F | NPORT-EX | N-CSR | N-CSRS
  net_assets_usd DOUBLE PRECISION,    -- schedule TOTAL NET ASSETS (consistent with fair_value_usd)
  net_assets_xml_usd DOUBLE PRECISION,
  total_investments_usd DOUBLE PRECISION,
  elb_value_reported_usd DOUBLE PRECISION,
  elb_pct_nav_reported DOUBLE PRECISION,
  xml_holdings_value_usd DOUBLE PRECISION
);

CREATE TABLE IF NOT EXISTS bonds (
  bond_id TEXT PRIMARY KEY,
  id_source TEXT,                     -- cusip | isin | hash
  deal_name TEXT,
  class TEXT,
  description TEXT,                   -- latest schedule description
  name_key TEXT,
  cusip TEXT,
  isin TEXT,
  maturity_date DATE,
  currency TEXT,
  coupon_index TEXT,
  spread_bps DOUBLE PRECISION,
  region TEXT,
  peril TEXT,
  section TEXT,
  first_period DATE,
  last_period DATE,
  n_periods INTEGER
);

CREATE TABLE IF NOT EXISTS holdings (
  accession TEXT,
  bond_id TEXT,
  period_date DATE,
  section TEXT,                       -- EVENT LINKED BONDS, etc.
  subsection TEXT,
  region TEXT,
  peril TEXT,
  description TEXT,
  currency TEXT,
  units TEXT,                         -- PRINCIPAL | SHARES
  principal DOUBLE PRECISION,         -- local currency (or shares)
  fx_rate DOUBLE PRECISION,           -- local units per USD (1 for USD)
  principal_usd DOUBLE PRECISION,
  fair_value_usd DOUBLE PRECISION,    -- schedule value (canonical)
  xml_value_usd DOUBLE PRECISION,
  cost_usd DOUBLE PRECISION,
  price_pct DOUBLE PRECISION,         -- fair_value / principal * 100 (FX-adjusted)
  pct_nav DOUBLE PRECISION,
  acquisition_date DATE,
  maturity_date DATE,
  coupon_index TEXT,
  spread_bps DOUBLE PRECISION,
  fixed_rate_pct DOUBLE PRECISION,
  current_rate_pct DOUBLE PRECISION,
  coupon_parsed BOOLEAN,
  fair_value_level TEXT,
  footnotes TEXT,
  match_method TEXT,
  match_score DOUBLE PRECISION,
  bond_id_source TEXT,                -- cusip | isin | alias | name | hash
  html_accession TEXT,
  PRIMARY KEY (accession, bond_id)
);

CREATE TABLE IF NOT EXISTS bond_alias (
  alias_key TEXT,
  bond_id TEXT,
  n_obs INTEGER,
  PRIMARY KEY (alias_key, bond_id)
);

CREATE TABLE IF NOT EXISTS deal_metadata (            -- loaded from data/reference/deal_metadata.csv
  deal_key TEXT PRIMARY KEY,                          -- name_key of deal + class
  deal_name TEXT,
  class TEXT,
  sponsor TEXT,
  trigger_type TEXT,                                  -- indemnity / industry_index / parametric / modeled_loss
  expected_loss_pct DOUBLE PRECISION,                 -- annual EL at issuance, as published
  attachment_prob_pct DOUBLE PRECISION,
  exhaustion_prob_pct DOUBLE PRECISION,
  issue_size_usd DOUBLE PRECISION,
  issue_date DATE,
  covered_area TEXT,
  source_url TEXT,
  verified BOOLEAN,
  notes TEXT
);

CREATE TABLE IF NOT EXISTS reconcile_issues (
  accession TEXT,
  period_date DATE,
  side TEXT,                          -- html | xml | both
  raw_text TEXT,
  issue TEXT,
  detail TEXT
);

CREATE TABLE IF NOT EXISTS dq_results (
  run_at TIMESTAMP,
  check_name TEXT,
  severity TEXT,                      -- critical | warning | info
  accession TEXT,
  period_date DATE,
  passed BOOLEAN,
  detail TEXT
);

-- Which deal_metadata row (if any) describes each bond; written by enrich/metadata.py.
CREATE TABLE IF NOT EXISTS bond_metadata (
  bond_id TEXT PRIMARY KEY,
  deal_key TEXT,
  match_method TEXT,
  match_score DOUBLE PRECISION
);
