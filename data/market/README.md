# Market marts (derived, committed)

Cat bond holdings of every US-registered fund that reports them on Form N-PORT, from the SEC's quarterly
N-PORT data sets (2019 Q4 onward) and the cat bond screener. Written by
`python -m catbond.pipeline market-marts` (or `market`, which rebuilds everything from the cached zips);
a rebuild from the same zips writes byte-identical files. Rules, evidence and known limits:
METHODOLOGY.md §11.4 (screener) and §11.5 (marts).

| file | one row per |
|---|---|
| `mart_catbond_holding.parquet` | fund × report date × bond: value, % of net assets, price, coupon, maturity, the screener's rules and confidence, `flagged_by` (`rules` or `known_identifier`) |
| `mart_bond.parquet` | bond: identifiers, name, scheduled maturity (`maturity_date`) and final maturity where funds report a later one, first and last period, funds holding it, and v1's deal, class, region and peril where v1 knows the bond |
| `mart_fund.parquet` | fund that held a cat bond in any period: series ID, CIK, names, peak and latest holdings |
| `mart_fund_period.parquet` | such a fund × each period it reported: net assets and cat bond value (0 when it held none) |
| `mart_period.parquet` | period: funds reporting and holding, bonds, holdings, value, and whether the period is complete |

- `analytics/`: tables derived from these by `market-analytics` (METHODOLOGY.md §11.7 and, for `pricing_*`, §11.9).
- **Period** is the calendar quarter of the report date (`2026Q3`). A period is partial when the zip for
  it or the next quarter is not loaded yet, so some funds' reports for it are missing. Period totals add
  each fund's latest report in the quarter, so they blend report dates (2026Q2: Stone Ridge's interval
  fund at April 30, most funds at June 30). Compare marks across funds on the same `report_date` only.
- **`price_pct`** is value ÷ balance × 100. For 81 rows (Sector Re V series notes) the balance is a count
  of notes, so it comes out between 347 and 19,157 and is not a price; leave out rows over 200.
- **Restatement.** The screener's R6 and R7 use evidence from every loaded quarter, so loading a new
  quarter can reclassify earlier holdings and change past periods' totals.
- **`bond_key`** is v1's `bond_id` for bonds v1 knows, else the bond's CUSIP or ISIN, else `H` + a hash of
  its name and maturity.
- **Region and peril** come only from v1 (Stone Ridge's printed schedules). Bonds v1 does not know have
  none: they are unclassified, not guessed.
- Values are in US dollars as filed (`CURRENCY_VALUE`). Funds mark the same bond independently, so
  values and prices can differ between funds on the same date.
