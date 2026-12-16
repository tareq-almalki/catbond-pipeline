# Methodology

Every assumption, formula and source used by the pipeline. Updated in the same change that introduces
an assumption.

## 1. Source

- **Fund:** Stone Ridge Reinsurance Risk Premium Interval Fund, the series of Stone Ridge Trust II
  (SEC CIK 1581005).
- **Filings:** Form NPORT-P (and NPORT-P/A) from SEC EDGAR. Every number in the warehouse traces to an
  accession number and a document inside it.

## 2. EDGAR access

- All requests carry a descriptive User-Agent with a contact email (`SEC_USER_AGENT`), are throttled
  by a token bucket at 5 requests/second (SEC's limit is 10), and retry 429/5xx/connection errors with
  exponential backoff (1 s, 2 s, 4 s, ...; 5 retries). When a 429 or 503 carries `Retry-After`
  (seconds or an HTTP date), the wait is the longer of that and the backoff, capped at 120 s; every
  retry still passes the 5 requests/second limiter.
- Documents inside a filing folder are cached forever under `data/cache/filings/<accession>/`, since
  filed content does not change. The company submissions index is refreshed when older than a day.

## 3. Periods and documents (coverage)

The fund's fiscal year ends **October 31** (EDGAR `fiscalYearEnd` 1031), so its quarter-ends are Jan 31,
Apr 30, Jul 31 and Oct 31. Only the quarter-end N-PORT reports are public. `data/coverage/coverage.csv`
lists, per period, the documents used; `data/coverage/manifest.json` adds their URLs.

| Document | What it gives | Where it comes from |
|---|---|---|
| N-PORT XML (`primary_doc.xml`) | every holding's name, title, CUSIP/ISIN, balance, currency, USD value, % of NAV, asset/issuer category, fair-value level, maturity, coupon kind, annualised rate; fund total and net assets | NPORT-P, all quarter-ends from 2019-10-31 |
| HTML Consolidated Schedule of Investments | section (EVENT LINKED BONDS, …), region, peril, coupon index + spread, maturity, cost, acquisition date, principal and value as displayed | **Jan 31 / Jul 31:** the Part F exhibit inside the NPORT-P filing. **Apr 30 / Oct 31:** N-PORT does not attach it (Part F is only required for fiscal Q1 and Q3), so it is taken from the same fund's semi-annual / annual report on Form N-CSRS / N-CSR. **2019-07-31:** a standalone NPORT-EX filing (before the fund's first public NPORT-P XML). |

**Why N-CSR(S) is used.** Without it, Apr and Oct periods (including the Hurricane Ian "post" snapshot,
2022-10-31) would have values but no region/peril/coupon terms. The N-CSR schedule is the same audited
schedule of investments for the same fund, from the same SEC source; it is used only for classification
and terms, and reconciled against the N-PORT XML values like the Part F exhibits.

**Amendments.** When an amendment exists for the same period and document kind, the latest-filed one is
used and the original is recorded as superseded (2022-10-31: N-CSR/A 0001193125-23-032768 supersedes
N-CSR 0001193125-23-004677; the original is kept as a fallback document).

**Coverage (as of 2026-12-10):** 29 periods, 2019-07-31 → 2026-07-31. 28 have XML (all but 2019-07-31),
29 have an HTML schedule. No quarter-end is missing in that range. The 2026-10-31 NPORT-P is not yet due
(60 days after quarter-end).

Pre-2019 history (Form N-Q for Jan/Jul and N-CSR(S) for Apr/Oct, back to 2014) exists on EDGAR but has no
XML and is outside the plan's N-PORT scope; it is not ingested.

## 4. Parsing

### 4.1 HTML schedule (`parse/schedule_html.py`)
A state machine walks every table row from the `EVENT LINKED BONDS - x%` header to `TOTAL NET ASSETS`.
- **Headers** `<label> - <pct>%` are classified by vocabulary: sections (EVENT LINKED BONDS, QUOTA SHARES AND
  OTHER REINSURANCE-RELATED SECURITIES, LIMITED LIABILITY PARTNERSHIP(S), SHORT-TERM INVESTMENTS),
  subsections (PARTICIPATION NOTES, PREFERENCE SHARES, PRIVATE FUND UNITS, Money Market Fund(s), U.S.
  Treasury Bills, Operating Companies), perils (Earthquake, Windstorm, Multiperil, Flood, Fire, Brushfire,
  Cyber, Terrorism, Marine/Energy, Mortality/Longevity(/Disease), Other) and regions (United States,
  Global, Japan, Europe, Mexico, Chile, Canada, New Zealand, Great Britain, Jamaica, Israel, Tajikistan).
  An unknown label is logged (`unknown_labels`) and treated as a region, or a peril if a region is open.
- A `TOTAL <section>` row closes that section, so blocks that follow (e.g. PARTICIPATION NOTES printed as a
  top-level block in 2019-2021) never inherit `EVENT LINKED BONDS`. A total row printed without the word
  TOTAL (2023-01-31, quota shares) is recognised by its `(Cost $...)` and a known section label.
- **Holding text and numbers may be split** over consecutive rows (name row then terms row; terms row then
  numbers row; name row with numbers then terms row). Text is buffered until its numbers arrive; a
  numbers-only row after a complete holding is a subtotal and is skipped.
- Page furniture of the shareholder reports ("The accompanying Notes...", "Stone Ridge Funds | Annual
  Report | ...", page numbers) is skipped. Rows between TOTAL INVESTMENTS and TOTAL NET ASSETS are not holdings.
- Text: cp1252 characters mis-decoded as C1 controls are repaired (`\x97` em dash = zero value), zero-width
  spaces removed, and dates broken by a line wrap inside the year (`04/30/202 7`) re-joined.
- **Validation:** for all 29 periods the parsed event-linked total equals the schedule's TOTAL EVENT LINKED
  BONDS row (max difference $1, the schedule's own rounding in 2026-01-31) and all holdings sum to TOTAL
  INVESTMENTS.

### 4.2 Coupon terms (`normalize/coupon.py`)
Index codes: `TBILL_3M` (T-Bill 3 Month / 3 Month US Treasury Bill Rate / ... Money Market Yield),
`MMF` (Treasury Money Market Fund), `LIBOR_1M/3M/6M`, `EURIBOR_3M`, `SOFR`, `SOFR_1M/3M`, `TERM_SOFR_3M`
(TSFR3M), `CORRA`, `FIXED`. `spread_bps` is the margin over the index. A coupon printed as the index
alone ("(3 Month US Treasury Bill Rate)") is a zero margin. **Zero-margin notes** (e.g. Bonanza Re, Gateway
Re, Everglades Re II 2023 short-dated classes, `+ 0.000%`) are bought below par, so their coupon margin
understates their yield; analytics flag them rather than treating 0 bps as the spread. Fixed coupons
(e.g. Resilience Re zero-coupon notes) have `spread_bps = NULL` and `fixed_rate_pct`.

### 4.3 N-PORT XML (`parse/nport_xml.py`)
Per `invstOrSec`: name, title, LEI, CUSIP, ISIN / other identifier, balance and units (PA principal, NS
shares), currency and `exchangeRt` (foreign units per USD, e.g. EUR 0.97843 on 2022-07-31), `valUSD`,
`pctVal` (percent of net assets), asset / issuer category, country, fair-value level, restricted flag,
maturity, coupon kind, annualised rate, default flag. Fund level: total assets, liabilities, net assets,
series name/LEI, report date. Placeholder identifiers (`000000000`, `N/A`) are treated as missing.

### 4.4 Reconcile (`parse/reconcile.py`)
Every schedule row is paired with at most one XML holding, greedy by score: `exact` (value within $1.50
and principal/shares within 1), `value_name` (value within 0.5%, name similarity ≥ 70), `bal_name`
(principal equal, similarity ≥ 80), `fuzzy` (similarity ≥ 88). Similarity = rapidfuzz token-set ratio on
normalised names (`normalize/names.py`: upper case, punctuation, legal suffixes, "Re"/"Class"/"Series"
removed). Leftovers are kept as `html_only` / `xml_only`.
Event-linked match rate: 97.6%-100% per period (all 28 XML periods). Unmatched event-linked rows are new
issues present in the schedule but not (yet) in the N-PORT XML, or tranches the XML aggregates
(e.g. Residential Re 2020-II, 2020-10-31).

**Canonical value.** `fair_value_usd` is the schedule (HTML) value: it exists for every period, ties to the
published section totals, and for Apr/Oct comes from the reviewed shareholder report. The XML value is
kept as `xml_value_usd`; disagreements above 1% and $10,000 are logged. XML supplies identifiers, FX rate,
fair-value level and the cross-check.

## 5. Warehouse

DuckDB file `data/warehouse/catbond.duckdb` (schema `db/schema.sql`, Postgres-compatible types).
Tables: `filings` (every NPORT/N-CSR filing seen, with `used_as` and `superseded`), `periods` (chosen
documents and the schedule's reported totals per quarter-end), `bonds` (one row per `bond_id`, latest
attributes), `holdings` (one row per bond per period, PK `(accession, bond_id)`), `bond_alias`,
`deal_metadata` + `bond_metadata` (Phase 4), `reconcile_issues`, `dq_results` (append-only log).

- **Holdings = schedule rows.** Each row of the HTML schedule is a holding, enriched with its XML match.
  XML holdings with no schedule row (e.g. T-bills listed only in N-PORT) are logged as `xml_unmatched` in
  `reconcile_issues`, not inserted, so holdings tie to the published totals.
- **bond_id**: CUSIP (check digit valid) → ISIN, mapped to the CUSIP when another filing pairs them →
  hash of normalised name + maturity. Schedule-only rows take the id of the same name + maturity seen
  elsewhere (`bond_id_source = alias`), else the same unique name (`name`), else a hash.
  Result: 574 distinct event-linked bonds; event-linked holding rows keyed by CUSIP 4,003, ISIN 186,
  alias 115, name 4, hash 1.
- **Currency**: the XML currency wins for matched rows (the schedule prints the currency code only where
  it changes from the row above, so the parser carries it forward; one filing typo, Azzurro Re II
  2020-10-31 printed with `$`, is corrected by the XML and logged as `currency_mismatch`).
- **price_pct** = fair value (USD) / (principal / FX) × 100, FX = XML `exchangeRt` (foreign units per USD),
  or the period's median rate for that currency when the row has no XML match. NULL for shares and for
  2019-07-31 non-USD bonds (no XML that period).
- **pct_nav** = fair value / schedule TOTAL NET ASSETS × 100.
- **Idempotency**: one transaction deletes the keys being loaded (periods, bond_ids, accessions, alias
  keys) and inserts them again; loading twice gives identical counts (tested).

Views (`db/views.sql`): `v_catbond_holdings`, `v_exposure_by_region_peril`, `v_exposure_by_peril`,
`v_exposure_by_region`, `v_exposure_by_trigger`, `v_concentration` (top-10 share, HHI, effective N),
`v_mark_history` (price change vs the bond's previous observation), `v_spread_history`,
`v_maturity_ladder`, `v_book_summary`.
- **Spread averages** are fair-value weighted coupon margins over bonds with `spread_bps > 0`. Zero-margin
  discount notes and fixed coupons are excluded from the average and counted separately.
- **New acquisitions** in a period are event-linked holdings whose Original Acquisition Date falls after
  the previous quarter-end.

## 6. Data-quality checks (`quality/checks.py`)

| check | severity | rule |
|---|---|---|
| total_investments_tie | critical | Σ holdings within $10,000 of the schedule's TOTAL INVESTMENTS (was ±2%, which is $30m+ at today's NAV; observed gaps are rounding) |
| elb_section_total_tie | critical | Σ event-linked holdings within $10 of TOTAL EVENT LINKED BONDS (same document, so this checks the parser, not the numbers) |
| no_duplicate_holdings | critical | no duplicate `(accession, bond_id)`, and no row needed a `~n` suffix in staging |
| elb_region_peril_present | critical | every event-linked bond has region and peril |
| price_in_range | warning | event-linked price_pct in [0, 125] (observed maximum 114.85) |
| impaired_below_80 | info | lists bonds priced < 80 per period |
| coupon_parse_rate | warning | ≥ 98% of event-linked bonds |
| reconcile_match_rate | warning | ≥ 95% of event-linked bonds matched to XML (periods with XML) |
| period_continuity | warning | no missing quarter-end between first and last period |
| held_past_maturity | info | event-linked bonds with maturity before the period date |
| metadata_coverage_latest | info | % of latest book by fair value with deal metadata |
| xml_value_agreement | warning | Σ event-linked value in the separately filed N-PORT XML within 2% of the schedule's (an independent source; observed within 0.3%, except 2020-01-31 at −1.3%, trade-date timing); bonds differing > 1% and > $10k counted |

`python -m catbond.pipeline dq` writes `dq_results`, `output/dq_results.csv`, `output/dq_summary.md`, and
exits 1 if any critical check fails.

Peril labels: one 2024-04-30 heading reads "Mortality/Longevity"; `v_catbond_holdings` maps it to the label
every other period uses, "Mortality/Longevity/Disease". Coupon margins are averaged across floating indices
(T-bill, money-market fund rate, SOFR, EURIBOR): the index differences are small next to the margins, but
the averages are not margins over one rate.

## 7. Deal metadata and the EL proxy

**Source and rules** (`data/reference/README.md`). Filings carry no expected loss, attachment probability
or trigger type. `data/reference/deal_metadata.csv` holds them per deal class (or per deal for sponsor /
trigger / size), each row with a `source_url`, a `source_method` and `verified=false` until checked by a
person. Values the source does not state are left blank; conflicting per-class figures are left blank and
described in `notes`. Artemis deal-directory pages refuse automated clients (HTTP 403), so they were not
fetched; rows marked `web_search_summary` come from search results summarising the cited page and were
cross-checked against the spreads in the fund's own schedule (every available check agreed: e.g. Alamo Re
2026-1 A/B/C 5.25/7.25/10.5% vs 525/725/1,050 bps; IBRD CAR 132 A 4% risk margin + 0.22% funding margin =
422 bps).

**Matching** (`enrich/metadata.py`): CSV `deal_key = name_key("<deal> Class <class>")` against every
description a bond has had; exact key, else fuzzy (token-set ≥ 95, same class, identical numeric tokens),
else a class-blank deal row (sponsor / trigger only). The numeric-token guard exists because series names
such as `2025-1` and `2026-1` are one character apart.

**Coverage at 2026-07-31** (by fair value): 28.5% any metadata, 12.6% with EL, 11.6% with trigger type,
0% verified. Below the 60% target; the worklist
(`data/reference/metadata_worklist.csv`) lists what is left.

**EL proxy (optimizer only, `enrich/el_proxy.py`).** For bonds without a published EL:
`EL_proxy = spread / m`, `m` = median spread-to-EL multiple of bonds in the same period that have both a
published EL and a positive margin (≥ 5 such bonds; otherwise pooled across all periods). Flags:
`el_source ∈ {published, published_unverified, proxy, missing}`. Zero-margin discount notes and fixed
coupons get no proxy (`missing`) and are excluded from the optimizer. At 2026-07-31, m = 4.18 from 15
bonds (range 2.0-6.8). Limitation: the multiple falls as EL rises (Alamo Re C at 2.1x vs Sanders Re II A-2
at 6.8x), so one median overstates EL for low-risk bonds and understates it for high-risk ones. Optimizer
results are reported with and without proxied bonds. The proxy is not applied to distressed bonds in the
optimizer (price < 90, §8.4): a margin-based EL means nothing for a bond already marked down for a loss
(e.g. Hestia Re 2022-1 A at 52.5 would get 0.02%).

## 8. Analytics (`python -m catbond.pipeline analytics`)

Results are written as warehouse tables `res_*` and CSVs in `output/analytics/`, plus `headline.json`.

### 8.1 Exposure (`analytics/exposure.py`, SQL views)
Peril and region mix per period, region × peril heatmap, top holdings, concentration (top-10 share, HHI of
bond weights within the cat bond book, effective N = 1/HHI), maturity ladder, coupon-margin history and
trigger mix (trigger only where curated). All shares are of the event-linked book by schedule fair value.
New-purchase margins use bonds whose acquisition date (from the schedule) falls after the previous
quarter-end **and** that were not held at the previous quarter-end. The second condition matters for
2019-2020: those schedules give the latest add-on date as "Original Acquisition Date" (Aozora Re 2016-1 A,
held since 2019-07, shows 01/31/2020), so the date alone counted 46 of 104 top-ups as new purchases. From
2022 on the two rules agree. Charts and the report show that average only for quarters with at least five such bonds, since
a quarter with one to four purchases says more about those deals than about the market.

### 8.2 Hurricane Ian event study (`analytics/event_study.py`)
- Windows: pre 2022-07-31, post 2022-10-31 (landfall 2022-09-28), recovery 2023-01-31 and 2023-04-30.
- **Constant holdings**: bonds held at both pre and post (74 of 76 pre bonds; 2 sold or matured, 11 bought
  after). Mark change = post price − pre price (points); $ impact = Δprice/100 × pre principal (USD), i.e.
  the mark-to-market change on what was held before the event, unaffected by later trades.
- Groups by the schedule's region/peril at pre: `treated` = US Windstorm + US Multiperil; `us_other` = other
  US perils except earthquake (FloodSmart Re NFIP flood, which Ian also hit); `control` = earthquake and
  all non-US bonds. Tests: Welch t-test and one-sided Mann-Whitney, treated vs control.
- **Pre-event price ≥ 80.** Group statistics, tests, the seasonal comparison and the scenario calibration
  use only bonds priced at least 80 before the event. 9 of the 74 bonds were already written down for
  earlier events (e.g. Caelus Re 2018 and Caelus V classes, Residential Re 2016-I, priced 0.5-73.5) and
  barely move, which dilutes the group means. The fund-level $ impact keeps all 74, because those dollars
  really moved, and the all-bonds test is reported as a sensitivity (`all_bonds_*` in `headline.json`).
  Result: treated mean −6.7 vs control −1.7, Welch p = 0.020; with all bonds −4.8 vs −1.6, p = 0.10. The
  one-sided Mann-Whitney test is not significant either way (p = 0.23 / 0.46): Ian moved a few bonds a lot,
  not the typical bond.
- **Book price** in KPIs is total fair value ÷ total principal (`par_price_pct`), so written-down bonds
  count at their par (82.9 → 77.5 across Ian). The fair-value-weighted average price (`wavg_price_pct`, 96.8
  → 91.5) gives near-zero weight to written-down bonds and is kept only in the views.
- **Seasonal comparison**: the same Jul 31 → Oct 31 measurement for every year with marks at both ends
  (2019-2025), labelled with that season's major US landfalls. Marks normally rise through the season as
  risk elapses, so the relevant comparison for Ian is the usual seasonal gain, not zero.
- Caveats: quarterly marks only (no intra-quarter path, no daily secondary prices); the marks are the
  fund's own fair values (mostly Level 2, Level 3 for impaired bonds); market-wide spread widening after
  Ian moves the control group too; group labels come from the fund's region/peril headings, which are
  coarse (a "United States / Multiperil" bond may have little Florida exposure).

### 8.3 Scenarios (`analytics/scenarios.py`)
A scenario maps `region/peril` selectors (wildcard `*`, most specific wins) to relative changes in fair
value; loss = −shock × fair value, reported in $, % of book and % of NAV on the latest book. Presets:
`ian_like` (each event-study group's value-weighted relative mark change), `ian_like_severe` (each group's
10th-percentile relative change), `us_wind_minus30_multiperil_minus15` (the plan's example; the multiperil
shock applies to US multiperil only, matching the name) and
`us_quake_minus40` (illustrative; all US earthquake bonds, since the schedule does not split California out). Gains are floored at zero.
In the Ian presets the `us_other` shock (measured on 4 FloodSmart/SD Re flood bonds) goes to US Flood only;
other US perils (brushfire, mortality, fire) take the control group's shock, since nothing in Ian says how
they would move. All four presets come from `scenarios.standard_presets`; the dashboard reads them from the
saved `res_scenarios` table, so dashboard and pipeline cannot disagree (tested). Cat-in-a-Box polygon selection is not
implemented: covered areas are curated for only a handful of bonds.

### 8.4 Re-optimisation (`analytics/optimize.py`)
- Universe: latest-period event-linked bonds with a positive coupon margin, an EL (published or proxy,
  §7) and a price of at least 90 (265 of 273 bonds at 2026-07-31). Return proxy = coupon margin over the floating index; EL = annual expected loss; objective
  Σ w (spread − EL). Margins are the schedule's coupon terms, not yields: bonds trading away from par are
  not adjusted.
- Model A (LP, HiGHS via cvxpy): Σw = 1, 0 ≤ w ≤ 5%, every region/peril bucket ≤ 35%, portfolio EL ≤ the
  fund's own weighted EL on the same universe (so A and the fund are compared at equal EL).
- **Second stage.** The LP has many optimal portfolios, so every reported solution (headline, frontier,
  sweeps, dashboard) re-solves for the lowest CVaR99 among portfolios within 0.1 bp of the optimal
  margin − EL. Without it the reported CVaR is wherever HiGHS stops (61.7% for the first optimum found vs
  25.6% at the lowest).
- CVaR budget (Rockafellar-Uryasev) adds CVaR99 of annual portfolio loss ≤ a budget. A budget equal to the
  fund's own CVaR does not bind, so the trade-off is reported as a frontier at the fund's EL budget.
- **Loss simulation** (stylised dependency model, not a cat model): 10,000 years, seed 20220928.
  Each region/peril bucket has Poisson(λ = 1) events a year; each event draws a severity U ~ U(0,1)
  shared by the bucket's bonds (US Windstorm and US Multiperil share one event stream, since one hurricane
hits both); bond i triggers when U > 1 − qᵢ, qᵢ = −ln(1 − pᵢ)/λ, so its annual trigger
  probability is exactly pᵢ (attachment probability if published, else EL). A triggered bond loses
  ELᵢ/pᵢ (1 if only EL is known), at most once a year. Within a bucket bonds are comonotone in an event
  (riskier layers trigger first); other buckets are independent. This makes tails heavy: the fund's
  simulated CVaR99 is 64% of the book, an artefact of the comonotone-bucket assumption and full-loss
  severities. Losses are fractions of principal applied to market-value weights; with prices ≥ 90 that
  overstates a bond's loss share by at most ~11%.
- Outputs: optimal vs actual weights by bond and bucket; return, EL, CVaR, HHI gaps; CVaR-budget frontier
  at the fund's EL budget; US-windstorm cap sweep; maximum-weight sweep; and a decomposition of the return
  by EL source.
- **Proxy caveat:** for a proxied bond EL = spread/m, so spread − EL = (m − 1) × EL: every proxy bond earns
  the same per unit of EL. Once the EL budget binds they are interchangeable, and no portfolio of them can
  beat (m − 1) × EL budget = 3.18 × 1.80% = 5.74%. The optimum's extra return (6.19%) comes entirely from
  bonds whose published multiple exceeds m: 7 bonds with web-sourced, unverified ELs take 35% of the
  optimal book. Because m is the median of those same 15 bonds, about half beat it by construction. Only
  bonds with a published EL carry relative-value information; the published-only variant (15 bonds, max weight relaxed to 10% to be
  feasible, no bucket caps) is reported alongside. Read the results as "what these constraints imply",
  not as a view that the fund is mispositioned: it has liquidity, mandate and view constraints that are
  not visible in filings.

## 9. Outputs and delivery

- **Export** (`report/export.py`, `python -m catbond.pipeline export`): the warehouse's views and `res_*`
  tables are written to `app/snapshot/*.parquet` (committed, ~0.6 MB) plus `meta.json`. The dashboard reads
  only this snapshot, so it runs on Streamlit Community Cloud without the warehouse or EDGAR access. Tableau
  extracts (`output/tableau/*.csv`): exposure in long form, marks, spread history, book summary, Ian panel.
- **Dashboard** (`app/dashboard.py`, Streamlit 1.68, ECharts): Overview, Exposure, Marks, Hurricane Ian,
  Scenarios, Optimizer, Data quality. Display-only choices:
  - Stacked peril shares keep the five largest perils and fold the rest into "Other"; the schedule's own
    "Other" peril heading joins that folded remainder rather than appearing twice.
  - "New purchases" margins are shown only for quarters with at least five bonds first acquired in the
    quarter (same rule as §8.1).
  - The Scenarios page applies a preset's exact shocks; its sliders show them rounded to whole percent, and
    moving a slider switches to a custom scenario. A custom scenario keeps every slider, zeros included, so
    a slider at 0 keeps its bonds at 0 instead of passing them to a broader row. Results for the four
    presets match the pipeline's `res_scenarios` table (`tests/test_app.py`).
  - The Optimizer page re-solves live on the snapshot's universe (`opt_universe`, same simulation seed,
    with the second stage) with user limits: maximum weight, bucket cap, EL budget and optional CVaR budget
    as multiples of the fund's own, and a published-EL-only switch. The frontier chart is the pipeline's
    CVaR frontier at the fund's EL budget and default limits.
- **Report** (`report/build_report.py`): one self-contained HTML file (`output/report/`, plotly.js
  embedded, ~4.9 MB) with KPIs, exposure, spreads, notable mark moves, Ian and scenarios, and DQ.
- **Refresh** (`.github/workflows/refresh.yml`): weekly `python -m catbond.pipeline all` with a restored
  EDGAR cache; a critical DQ failure stops the run before the snapshot is regenerated, so the dashboard
  never shows data that failed the critical checks. Outputs are uploaded as workflow artifacts; the
  refreshed snapshot, coverage files and metadata worklist are committed back.
- **Postgres sync** (`db/sync.py`, stage `sync`, optional): when `DATABASE_URL` is set, every warehouse
  table and a materialised copy of every `v_*` view are copied into schema `catbond` through DuckDB's
  `postgres` extension. Each run drops and recreates the tables (idempotent; the DuckDB warehouse stays the
  source of truth). Tested against an attached DuckDB database, not yet against a live Postgres server.

## 10. Reproducing the findings

`python scripts/findings.py` prints every number in the README's Findings section from the warehouse, each
under the SQL that produced it (views `v_*`, analytics tables `res_*`, `dq_results`), plus the Ian test
statistics from `output/analytics/headline.json`. Minimum or maximum quarters are found with `ORDER BY …
LIMIT 1`, not by comparing a recomputed float for equality. Rounding in the README follows that output.

## 11. Market data: SEC Form N-PORT data sets

The all-funds work uses the SEC's quarterly **Form N-PORT data sets**, which flatten every fund's
N-PORT XML into tab-separated tables. Facts below were checked on 2026-12-13, before any loader code,
against the SEC's readme and one downloaded quarter; nothing here is assumed.

**Sources.**
- Listing: `https://www.sec.gov/data-research/sec-markets-data/form-n-port-data-sets`.
- Readme: `https://www.sec.gov/files/nport_readme.pdf` (456,536 bytes, sha256 `de57ff40…a35120`).
- Test quarter: `2026q3_nport.zip` (462,371,568 bytes, sha256 `2f5ee059…4b66c38`). It holds Stone Ridge's
  2026-07-31 report (accession 0001193125-26-407010), which v1 already parsed from the XML.
- Zips are fetched through `edgar/client.py` and kept in `data/cache/bulk/`; they are never deleted.

**Files and coverage.**
- 28 quarterly zips, 2019 Q4 → 2026 Q3, 240–724 MB each (2022 Q3 is the largest), 11.94 GB in all
  (sizes from HTTP `Content-Length`, 2026-12-13).
- A zip is grouped by **filing date**: 2026 Q3 holds filings made 2026-07-01 → 2026-09-30 (the readme:
  documents filed after 5:30 pm on the quarter's last business day go into the next posting).
- Each zip has up to 30 UTF-8 `.tsv` tables, a W3C tabular-metadata file (`nport_metadata.json`) and
  `nport_readme.htm`. 2026 Q3 is 1.63 GB unpacked; `FUND_REPORTED_HOLDING.tsv` alone is 952 MB and
  5,627,083 rows.
- Loading six tables (SUBMISSION, REGISTRANT, FUND_REPORTED_INFO, FUND_REPORTED_HOLDING, IDENTIFIERS,
  DEBT_SECURITY) as text with quoting off gave zero rejected rows, and every row count equalled the file's
  line count, so no field contains an embedded newline in this quarter.

**Only fiscal-quarter-end months are public.** All 13,938 original NPORT-P submissions in 2026 Q3 report a
date in a fiscal-quarter-end month (report month and fiscal-year-end month differ by a multiple of 3).
Because fiscal years differ, one zip mixes report months (2026 Q3: 7,063 in June, 4,195 in July, 2,713 in
May, and a few late filings back to 2024). Two uses follow from this, and they differ on purpose:
- **Comparing marks** of one bond across funds (the price-gap check in §11.3, mark dispersion) uses
  matching report dates only: a fund's July mark and another's June mark are not the same observation.
- **Period totals** (`mart_period`, `mart_fund_period`, §11.5) add each fund's latest report in a
  calendar quarter, whatever its month. They therefore blend report dates within the quarter: 2026Q2 adds
  Stone Ridge's interval fund at 2026-04-30 to most other funds at 2026-06-30. That is the only way to
  total the market from public reports, since each fund files one public report per fiscal quarter at a
  month its fiscal year sets; a period total is "what funds reported for that quarter", not a snapshot on
  one day, and moves between dates within the quarter (new issues, mark changes) are mixed in.

**Field formats that the staging layer must handle.**
- **Dates** are `DD-MON-YYYY` (`29-SEP-2026`), not ISO.
- **`CURRENCY_VALUE` is in US dollars**, despite its name; `EXCHANGE_RATE` is local currency per USD and is
  empty for USD rows. Check: for 238,965 of 239,258 non-USD holdings (rate ≠ 1 ± 0.05, > 0.1% of NAV),
  value ÷ net assets equals the reported `PERCENTAGE` within 1% of itself; dividing by the rate first
  matches none.
- **CUSIP placeholders:** `N/A` (1,503,029 rows), `000000000` (609,406) and `999999999` (17,842 rows
  from 9,666 different issuers) mean "no CUSIP" and are treated as null. Real CUSIPs fill 62.5% of
  holdings; an ISIN (from IDENTIFIERS) fills 75.8%.
- **IDENTIFIERS has up to three rows per holding** (ISIN, ticker, other); never more than one ISIN. It is
  collapsed to one row per holding before any join, or holdings would be counted two or three times.
- **DEBT_SECURITY** has no key in the readme but has exactly one row per holding in 2026 Q3. It gives
  maturity, coupon type (Fixed / Floating / Variable / None) and annualised rate; it has **no reference
  index or spread**, so a floating cat bond's margin cannot be read from this data.
- **`HOLDING_ID`** is unique across the whole quarter, not just within an accession. Across quarters this
  is not yet checked, so the raw layer keys rows by quarter as well.
- **There is no 144A flag**, only `IS_RESTRICTED_SECURITY`.
- **Fund identity:** `SERIES_ID` is empty on 737 of 14,066 submissions, Stone Ridge's interval fund among
  them. Those 737 come from 708 CIKs, and no CIK among them has more than one series name or LEI, so a
  fund is keyed by **series ID, else CIK** (`CIK1581005` for Stone Ridge). The series LEI is not a usable
  key: 11 submissions carry the placeholder `00000000000000000000` (which would merge, for example, SEI
  Structured Credit Fund and StepStone Private Credit), and some LEIs are shared by different funds
  (Variant Alternative Lending Fund and Variant Alternative Income Fund report the same one).
- **Amendments:** 128 NPORT-P/A in 2026 Q3, of which only 36 have their original in the same zip, so
  versions are resolved across all quarters loaded, not within one zip. In all 36 pairs the amendment
  restates the whole report (97–100% of the original's holding count), so the latest filing replaces
  the earlier one.
- **Several filings on one day.** Six funds made two or more filings for the same report date on the
  same day. Two cases occur: (1) the same report submitted again, identical or with corrected values
  (Monetta Fund 2026-06-30: an NPORT-P and an NPORT-P/A the same day, 48 of 58 holdings the same,
  values changed); (2) one report split into parts because it has too many holdings for one filing
  (Stone Ridge Alternative Lending Risk Premium Fund 2026-05-31: 169,937 + 169,111 loans in two
  filings that share no holding, both reporting the same net assets). Comparing holdings by identity
  separates them cleanly: every same-day pair in 2026 Q3 shares either 0% or 83–100% of its holdings.

**Match to v1 (Stone Ridge, 2026-07-31).** The bulk rows for accession 0001193125-26-407010 match v1's
XML parse exactly: 318 holdings in both, total value $1,586,676,712 in both. All 273 cat bonds in
`v_catbond_holdings` for that report are found in the bulk rows (245 by CUSIP, 21 by ISIN, and 7 whose
v1 `bond_id` is a CUSIP that v1 stores no separate CUSIP for); every one agrees with v1 within $1 of value
and 1 unit of balance. In the bulk data those 273 bonds are all asset category `DBT`, issuer type `CORP`,
restricted, mostly floating-rate and fair-value Level 2 (3 are Level 3), issued from Bermuda, the Cayman
Islands, Singapore, Ireland, the UK and the US, plus one row coded `TJ` (Tajikistan) as filed.

The rest of the report lines up with v1's schedule sections. v1's "Quota shares and other
reinsurance-related securities" (39 rows, $1,097.7M) are 35 Bermuda `EP` Level 3 rows plus 4 Bermuda
`DBT` Level 3 rows whose names look like cat bonds: Excelsa Re Ltd. Segregated Account 6, Eden Re II
2023-1 Class B (with a real CUSIP) and two Sussex Re segregated accounts. "Short-term investments" (5
rows) are two government money funds (`STIV`) and three Treasury bills (`DBT`/`UST`); the one "limited
liability partnership" is `EP` with a US address. Those 4 `DBT` rows are the reason a cat bond screener
cannot rely on asset category, issuer type, domicile and an "Re" name alone.

### 11.1 Raw layer (`market/ingest.py`, `data/warehouse/market.duckdb`)

- `python -m catbond.pipeline market-download --quarter 2026q3` is the only market step that uses the
  network. It streams the zip through `edgar/client.py` (same User-Agent and rate limit; a dropped
  connection resumes with an HTTP Range request guarded by `If-Range` with the first response's ETag,
  else Last-Modified, so a file replaced on the server meanwhile is fetched again from byte 0 instead
  of being spliced; a partial file with no saved validator also starts over; the file is moved into
  place only when its size matches the server's) and writes a `.json` sidecar with its size and SHA-256.
- **The sidecar is the download record and is written only then**, right after a complete download.
  `market-load`, and `market-download` for a zip already cached, re-hash the zip and stop with an error
  if its size or SHA-256 differs from the sidecar; they never rewrite it, so a zip truncated or damaged
  after its download cannot become its own reference and still pass `market-verify`. A cached zip with
  no sidecar is refused the same way (and `market-verify` fails it): its contents cannot be checked, so
  the fix is to copy the sidecar from a copy that passed `market-verify`, or move the zip aside and
  download the quarter again. Re-hashing on every load costs a few seconds per quarter.
- `market-load` reads only cached zips. Six tables (SUBMISSION, REGISTRANT, FUND_REPORTED_INFO,
  FUND_REPORTED_HOLDING, IDENTIFIERS, DEBT_SECURITY) are streamed out of the zip without unzipping to
  disk into `raw_<table>`: every column as text exactly as filed, empty fields as NULL, plus `quarter`
  and `source_file`. A column not in the documented layout stops the load; a documented column missing
  from a file is loaded as NULL and logged. Each quarter is replaced in one transaction, so a reload
  gives the same rows. The other 24 tables stay in the cached zips.
- The zips (about 12 GB for 28 quarters) and the market warehouse can live outside the repository:
  `CATBOND_BULK_DIR` and `CATBOND_MARKET_DB` (environment or `.env`) point to them. `market-verify`
  re-hashes every zip against the size and SHA-256 recorded when it was downloaded, lists unfinished
  `.part` files and writes `SHA256SUMS`, so a copied folder can be checked before another copy is removed.
- `market_load_log` records, per quarter and table, the rows loaded, the data rows counted in the file
  as it streamed past (newlines), missing columns and the zip's SHA-256.
- 2026 Q3 loads in about 30 seconds; loading it twice gave identical counts in every table.
- `market-load` loads each quarter in its own Python process, as staging does (§11.2), and skips a
  quarter already loaded from the same zip: the SHA-256 in the zip's download sidecar equals the one
  logged at load, and every table's rows equal the file's. `--full` reloads them all. The 24 older
  quarters took 19–47 s each (about 12 minutes), and every table's rows equalled its file's, with no
  documented column missing back to 2019 Q4. 28 quarters make a 31.5 GB warehouse.

### 11.2 Staging layer (`market/stage.sql`)

`market-stage` types each quarter once into `stg_identifier` and `stg_holding_all` (a quarter is redone when its raw rows are reloaded or the staging SQL changes; `--full` redoes all), then rebuilds the small filing tables from every quarter; `stg_holding` is a view of current filings' holdings. Each quarter is typed in its own Python process: in one process, staging quarter after quarter on Windows got slower every time (14 s first, 60 s fifth for the same quarter), while separate processes take 10–13 s each. 4 quarters: about 1 minute from scratch, 5 seconds when nothing changed; the 24 older quarters added later took 7 min 20 s (11–17 s each). A DQ check fails while any loaded quarter is unstaged. If a quarter fails to stage, the filing tables and the `stg_holding` view are still rebuilt from the quarters that did, so `market-dq` runs and reports the failed quarter.

- **Types.** Dates `DD-MON-YYYY` → DATE; amounts → DOUBLE; `Y`/`N` → BOOLEAN; `N/A` and blanks → NULL.
  CUSIP: 8 characters plus a check digit, letters, digits and the private-placement characters `*`, `@`,
  `#` (`74751*AK2` occurs); `000000000` and `999999999` → NULL. ISIN: two letters, nine characters, a
  digit. LEI: 20 characters, all-zero → NULL. Check digits are not validated.
- **`stg_filing`**: one row per NPORT-P and NPORT-P/A (late-filing notices, NT NPORT-P, have no report and
  are left out), with `fund_key` and a `status`:
  0. A filing with no parseable filing date cannot be ordered against the others: it is `undated`,
     never current, and the critical check `typed:filing_date` fails until it is looked at.
  1. Only filings made on the **latest filing date** for a (fund, report date) count; earlier ones are
     `superseded`.
  2. Among filings on that date, one whose **own** distinct holdings (issuer name, title, CUSIP; not
     values) reappear at ≥ 50% in a later-numbered filing on the same date is `resubmitted` and dropped
     (`share_a` = shared ÷ the earlier filing's holdings). A later filing that is a small subset of an
     earlier full report therefore does not drop the full report; both stay as parts, and the pair is
     listed by the same-day warning. (Until this was fixed the code divided by the smaller filing's
     count, which would have dropped the full report in that case.)
  3. The rest are `current`; `n_parts` > 1 marks a report filed in several parts, whose holdings are
     all kept.
  **Limitation, "later-numbered":** the bulk data gives a filing date but no time, so same-day filings
  are ordered by accession number. An accession is `<filer agent CIK>-<yy>-<sequence>`, so the order is
  real only when both filings come from the same filer agent; between agents it is a guess. Such
  decisions are listed by the warning `resubmission_order_known` rather than reordered.
  `stg_same_day_overlap` keeps the pairwise overlaps for review (`share_a`, and `overlap_share` over the
  smaller filing). In 2026 Q3: 14,025 current, 34 superseded, 7 resubmitted filings; 2 multi-part
  reports. Re-counted after the `share_a` fix (full re-stage, 2026-12-13): unchanged. In all four loaded
  quarters the old and new rules mark exactly the same filings as resubmitted (8, 14, 25 and 7), no
  filing is undated, and every resubmission was decided between filings from the same filer agent.
  With all 28 quarters loaded, an amendment filed in a later quarter supersedes the original filed
  earlier, so older quarters count more superseded filings than they did alone (2024 Q3: 22 with four
  quarters loaded, 61 with all 28); 2026 Q3, the latest, is unchanged. Across 28 quarters, 14
  resubmissions were decided between filings from different filer agents (the order by accession
  number is a guess there); none is a filing of a fund that holds cat bonds.
- **`stg_identifier`**: IDENTIFIERS collapsed to one row per (quarter, holding): the ISIN (the lowest if
  a holding ever had two; none did in 2026 Q3), ticker and other identifier.
- **`stg_holding`**: holdings of current filings only, typed, with the ISIN and the DEBT_SECURITY fields
  (maturity, coupon type, annualised rate, default and PIK flags) joined by (quarter, holding ID).
  `price_pct` = value in USD × exchange rate ÷ balance × 100, only for principal amounts (unit `PA`) in
  USD or with a positive exchange rate. 2026 Q3: 5,270,145 holdings.
- **`stg_fund`**: one row per fund key with its latest names, first and last report dates and report
  count (13,908 in 2026 Q3).

### 11.3 Market data-quality checks (`market/checks.py`, `market-dq`)

Results go to `market_dq_results` and `output/market/dq_summary.md`; a critical failure exits nonzero.
Critical: rows loaded equal the file's data rows; dates, holding IDs, holding values and net assets
parse wherever text is present, and every NPORT-P / NPORT-P/A has a filing date; no duplicate
(quarter, holding ID) in staging; every raw holding has a
submission; every filing has a fund key and report date; and the Stone Ridge tie to v1, described next.

**Tie to v1 (`v1_stone_ridge_tie`).** The bulk data is the N-PORT XML, so it is compared with v1's
**XML side only**: v1 holdings that carry an XML value, plus the XML holdings v1 logs as `xml_unmatched`
(no row in the printed schedule, such as a money fund). For each accession in both warehouses: the
holding count and total value (within $1) equal v1's XML side, and every v1 cat bond that has an XML
value is found in the bulk rows with the same value within $1. A v1 cat bond is found by its CUSIP, else
its ISIN, else v1's `bond_id` read as a CUSIP or as an ISIN (v1's `bond_id` is the CUSIP, else the ISIN),
else the one ISIN that Stone Ridge's bulk rows, in any filing, report beside that `bond_id` as CUSIP. The
last two came from the backfill: v1 keys Skyline Re 2017-1 Class 2 by its ISIN and keeps no CUSIP or ISIN
column for it (2019-10-31, 2020-01-31), and in 2023 Stone Ridge's filings drop the CUSIP (`000000000`)
of two written-down bonds that v1 keys by it (Espada Reinsurance 2016-1 Class 20, Resilience Re Series
1711A) while every earlier filing reports it beside the ISIN. Values are summed per identifier on both sides first, so a security held in two lots (two
bulk rows, v1 rows `bond_id` and `bond_id~2`) is compared once. Cat bonds v1 knows only from the printed
schedule have no XML value and cannot be in the bulk data; they are counted in the detail, not failed,
so this check does **not** say every v1 cat bond is in the bulk data. A v1 XML filing whose filing date
falls in a loaded quarter but which has no current holdings in the bulk data (absent, or staged as
superseded, resubmitted or undated) fails the check rather than being skipped. (A filing made after
5:30 pm on a quarter's last business day is posted in the next quarter's zip, so it can fail here until
that quarter is loaded.) The test builds the v1 side with v1's own `schema.sql` and `views.sql` from v1's
committed results for 2026-07-31 (273 cat bonds and the report's XML total), and also checks cases
that must fail: a value gap, a cat bond missing from the bulk rows, and the filing missing.
Warnings: missing columns; other fields that fail to parse; an accession in two quarters; same-day
filings that overlap partially (between 0% and 90% of either filing's holdings); a resubmission
decided between filings from different filer agents; a holding with two ISINs or two debt rows; fewer
than 95% of current reports with holdings between 0.5× and 2× net assets (2026 Q3: 96.5%, median
1.000×). Info: amendments, dropped filings and holding rows, multi-part reports, filings without
holdings.

2026 Q3 result: 25 checks, 0 critical failures. The one warning is Monetta Fund's same-day correction
(83% overlap), which staging treats as a resubmission, as intended.

**Mart checks** (when `market-marts` has built them): critical, every flagged holding is in exactly one
`mart_catbond_holding` row and the values tie (within a cent per row), with unique keys; warnings, every
staged quarter is screened, no bond links the identifiers of two different v1 bonds, and the prices that
funds give one bond on one report date are within 25 points of each other, and no mart row is priced over
200 (`unit_priced_holdings`, §11.5); info, complete and partial periods, how holdings were matched to
bonds, and identifier detail (§11.5). One more warning, on staging: R7's Stone Ridge exclusion leaves
out the same funds by name as by Stone Ridge's registrant CIKs (`r7_answer_key_exclusion`, §11.4).

All 28 quarters (2026-12-13, and again with each screener since): 549 checks with v5, 0 critical failures; every Stone
Ridge filing (28) ties to v1. Warnings: partial same-day overlaps (mostly 2019–2020) and the 14 resubmissions decided across filer agents
(§11.2), and the cross-fund price gaps (one with v3, two since v4; §11.5). The two warnings added on 2026-12-14
(`unit_priced_holdings`, `r7_answer_key_exclusion`) both pass on the full warehouse with v5: no row is priced over 200
(81 before v4, all Sector Re V), and Stone Ridge's two funds are the same by name and by CIK.

### 11.4 Cat bond screener (`market/screen.sql`, `screen.py`, `market-screen`)

The screener flags event-linked bonds (catastrophe, mortality, cyber, as v1's `EVENT LINKED BONDS` section
defines them) among every fund's current holdings, using only filing fields and the 3-month T-bill. Each
candidate goes to `mart_screen` with its features, the rules that fired (`rules`), a `confidence`, and the
`screener_version`. `flag_rules` is what the rules alone say; `flag` adds R4. The funds R7 draws on are
listed in `ref_dedicated_fund`.

**3-month T-bill** (`data/reference/tbill_3m.csv`, from FRED series DTB3, the Federal Reserve's H.15
secondary-market rate; source URL and retrieval date in `tbill_3m.json`; `scripts/fetch_tbill.py` refreshes
it). DTB3 is quoted on a discount basis; cat bond floating coupons are set off the T-bill money-market
yield, so it is converted to an investment (coupon-equivalent) yield, `365·d / (360 − 91·d)`, and the
latest value on or before the report date is used. Checked against v1: coupon minus Stone Ridge's printed
spread equals this yield within 0.09 points on the median in all five reports (within 0.05 in four).
`margin_pct` = annualized rate − T-bill, for USD floating or variable coupons only.

**Rules (version 5).**
- **R1, name.** Issuer name or title contains the word "Re", "Reinsurance", "PCC" or "protected cell",
  "catastrophe" or "disaster relief", or a World Bank (IBRD) note with "CAR" in the title; or (v3) an
  older **"Capital" vehicle**: "Capital" with a year or Roman numeral, then Ltd, Limited, DAC, plc or Pte
  (Atlas Capital UK 2019 PLC, Vita Capital VI Ltd, Horse Capital I DAC, Atlas IX Capital DAC). A bare
  "Capital" would take in company debt (BP Capital Markets plc); with a numeral but no Ltd, DAC or plc it
  would take in banks' floating trust preferreds (USB Capital IX, Corestates Capital III, KeyCorp Capital
  I), and fixed-rate notes (Indika Energy Capital IV Pte Ltd, Sinopec Capital 2013 Ltd) fail the rate
  test. **R1vehicle** is the strict form: "Re" (optionally a year or Roman numeral) followed by Ltd,
  Limited, DAC, Pte or plc; "Reinsurance" followed by a year; "PCC Ltd" or a protected cell (v3: "PCC"
  alone also named PCC Global plc and Anolis Capital Markets PCC, both fixed-rate notes); catastrophe;
  disaster relief; IBRD CAR (v4: or CAT); and (v3) a "Capital" vehicle with a floating coupon. Broad
  ticker-style patterns (`CAT`, `CAR` alone) are not used: they match Caterpillar and Avis notes. Development
  banks' notes, and any holding that carries the identifier of a floating vehicle-style note, are candidates
  whatever their title (v4); R6 or R7 then decides ("Atlas Capital UK PLC" is Atlas Capital UK 2018 PLC).
- **R2, instrument.** Asset category `DBT` and issuer type corporate, other, or non-US sovereign /
  supranational (`CORP`, `OTHER`, `NUSS`). Drops equity, municipal ("Disaster Area Revenue", school
  district "RE-1") and US government debt.
- **R3term.** Matures within 96 months of the report date, or up to 24 months before it and still held
  (bonds in extension). Of the known cat bonds held across funds in 2026 Q3, 99% mature within 96
  months.
- **R3rate.** Floating or variable coupon, and for USD a margin over the T-bill between 1 and 30 points
  (known cat bonds held across funds in 2026 Q3: 5th percentile 1.7, 99th 24.6). Non-USD floating
  coupons pass; there is no T-bill for them.
- **R4, known.** CUSIP, ISIN or bond ID is one v1 has filed as event-linked (1,000 identifiers). Counts
  toward `flag` only for a debt-like holding (v4: R6's categories, below; Nuveen's funds file Sierra 2020-1 as
  `ABS-O`; one fund reports cat bond ISINs against private-equity partnership
  interests). Never used for recall.
- **R5, exclusions.** Reinsurers' and insurers' own debt (Reinsurance Group of America, Everest Re,
  Swiss Re, Munich Re, Hannover, SCOR, Wilton Re, PartnerRe, RenaissanceRe, Arch, Axis, Fidelis,
  Hamilton) and (v3) two names that read as "Re": Swiss Re AG (a Société Générale note linked to Swiss Re's
  shares, ticker SREN SW) and Crédito Real, a Mexican lender whose name ends "Entidad Re[gulada]" (SOFOM E.R.);
  (v4) company debt found by reading all 341 bonds that only the rules had identified: Reynolds Group ("/ RE"),
  the property trusts GPT RE Ltd and Vicinity Centres RE Ltd, Greenlight Capital Re's convertible notes and Peak
  Re's own notes; (v4) Sector Re V, Swiss Re's reinsurance sidecar, which Stone Ridge's schedules print under
  participation notes and quota shares, never event-linked bonds; and holdings with no positive coupon, which in Stone Ridge's reports are sidecar and collateral notes
  reported at 0% or with no rate.
- **R6, same bond elsewhere (v3).** The CUSIP or ISIN is flagged with high confidence in another holding
  (any fund, any report). Since v4 it flags any
  debt-like holding (asset category debt, structured note or asset-backed: `DBT`, `SN`, `ABS-O`, `ABS-MBS`,
  `ABS-CBDO`) that is not an R5 issuer's, as medium: it is the same bond, so how one fund files it does not decide
  whether it counts. That covers Nuveen's funds filing cat bonds as `ABS-O`, Pioneer's funds filing World Bank
  notes without "CAR" and with a US agency as issuer type, a final maturity past R3's 96 months (Mona Lisa Re
  2035, Galileo Re 2034, Yardstick Re 2034), a new bond before its first coupon is set (Bayou Re 2026-1 Class A)
  and a blank rate. Equity, partnership interests and other assets stay out (one fund reports cat bond ISINs
  against private-equity partnerships). v3 lifted only the no-coupon test, for a vehicle name. Without R6 the
  no-coupon exclusion stands: dropping
  it for every vehicle name would take in about 3,300 sidecar and collateral notes (Sector Re V, Eden Re
  II, Limestone Re, Resilience Re's zero-coupon series notes).
- **R7, held by a cat bond fund (v3).** The CUSIP or ISIN is held, in any report, by a fund whose name
  says it holds cat bonds (cat bond, catastrophe, reinsurance, insurance-linked, ILS): Pioneer ILS
  Interval Fund, Pioneer ILS Bridge Fund, Pioneer CAT Bond Fund, Victory Pioneer CAT Bond Fund and
  Brookmont Catastrophic Bond ETF. **Stone Ridge's own funds are never R7 evidence**, so recall on Stone
  Ridge still tests the rules rather than its own holdings. Stone Ridge's funds are left out by the
  words "stone ridge" in the series name (`ANSWER_KEY_MANAGER` in `screen.py`), not by registrant, so a
  Stone Ridge fund renamed without them, or another manager's fund named with them, would be treated
  wrongly. The registrants are Stone Ridge Trust (CIK 1559992) and Stone Ridge Trust II (CIK 1581005,
  v1's fund), as `mart_fund` reports them. Over the 108 funds in the marts the two ways leave out the
  same funds (the high-yield fund and the interval fund; the Diversified Alternatives Fund's name does
  not match the cat bond pattern), but the screener picks from every fund in the warehouse, which is not
  in the repository, so the rule is unchanged until the DQ warning `r7_answer_key_exclusion` (§11.3)
  confirms on the full warehouse that the two give the same set. R7 stands in for R1 (it does not need a
  vehicle name) for high confidence only, so it still needs R2, R3term and R3rate and no R5: cat bond
  funds' collateral (Treasuries, money-market funds) fails R2 and their zero-coupon notes fail R5. It
  catches cat bonds with plain names: Hypatia Ltd., Sierra Ltd., Spectrum Capital Ltd, Marlon Ltd.,
  Meadows Ltd., Atlas Capital DAC (2023 on), and World Bank cat bonds whose titles lack "CAR". Up to
  v2 the funds' names were evidence for judging samples only. **Gap:** R3rate has no T-bill for other
  currencies, so a non-USD note passes on a floating or variable coupon alone; with R7 standing in for the
  name, any non-USD floating debt a cat bond fund holds within 96 months (a bank's EUR floating note held
  as collateral, say) would be flagged high. Of the 1,232 R7-only rows in the marts, one is non-USD
  (Hexagon II, EUR variable), so it has mattered little so far, but no rule prevents it. Tests
  (`tests/test_screen.py`, Stone Ridge's real T-bill, money fund and non-USD rows copied as holdings of a
  cat bond fund) check that such a fund's Treasury bills and money funds carry R7 but are not flagged
  (R2), and record that its non-USD floating notes get no margin test.
- **R8, no-coupon note of a cat bond issuer (v5).** A note with no coupon whose issuer (the name up to "Re" or
  "Reinsurance") has another note flagged high, in any fund's report in any period. Names are compared only
  up to "Re", so numbered series count as one issuer (Sanders Re II and III; Residential Reinsurance 2014 to
  2024). Some cat bonds are sold at a discount and pay no coupon, and R5
  dropped them: Gateway Re 2023-2 Class C, Matterhorn Re, Residential Re's Class 1 and 11 notes, Casablanca Re.
  Sidecars (Eden Re II, Limestone Re, Resilience Re's series notes) have no floating note flagged high, so
  theirs stay out; Sector Re V is an R5 issuer. Medium, with R1, R2 and R3term.
- **Confidence.** High: R1 or R7, R2, R3term, R3rate, not R5. Medium: R1vehicle, R2, R3term, not R5 (the
  rate test failed: fixed coupon, or margin under 1 point, as for bonds near maturity or priced at a
  discount); or R6 (v4: debt-like, not an R5 issuer); or R8 (v5). Otherwise no flag.

**Scoring.** Recall uses the rules only (R4 excluded) on Stone Ridge's own reports: the answer key is
every bond v1 parsed from the printed schedule's event-linked section that also has an XML value, matched
to the bulk row as in the v1 tie (§11.3): CUSIP, ISIN, v1's bond ID as CUSIP or ISIN, or the one ISIN
Stone Ridge reports beside that bond ID elsewhere (all 4,189 match, in 28 reports). Precision outside
Stone Ridge comes from a random sample of 100 rule-flagged holdings in other funds whose identifier is
not already known to v1 (the rows where errors can hide), drawn with a fixed seed per version: from
2026 Q3 for v1 and v2, and from every period from v3 on (each holding equally likely, so recent periods,
which have more holdings, weigh more). `scripts/judge_screener_sample.py` judges each row from filing
evidence: `catbond` if the same vehicle (name stem, such as "polestar re"; a Roman numeral after "Re" is
part of the stem) appears in Stone Ridge's event-linked bonds, or the security is held, in any period, by
a fund whose name says it holds cat bonds (cat bond, catastrophe, reinsurance, insurance-linked, ILS),
whether another fund or the sampled holder itself; `not` for an operating company's bond; `unsure`
otherwise. From v3 a row flagged only through R7 (no R1 name) is not judged by cat bond funds' holdings,
since that is the rule being tested: it needs a Stone Ridge stem or the second review. Rows still unsure
go to a second review that reads one public page per issuer by hand; its verdicts and sources are kept in
the script (`HAND_REVIEWED`, and the issuer list) so the file regenerates the same. That review only
settles sample rows: deal pages never feed the screener. Each row records `judged_why` and `judged_by`.
When rows stay unsure, precision is reported as a range, counting them as wrong and as right. Samples:
`data/reference/screener_precision_sample_<quarter or all>_v<version>.csv`.

**Report** (`market-screen` → `output/market/screener_report_<quarter>.md`, not committed): recall per
Stone Ridge report, the precision sample, and the zip quarter's market. The market lines (holdings,
funds and value with R4, the funds table with % of net assets, the issuer table) take each fund's latest
current report date among the zip's filings, so a fund with two reports in one zip (a late filing
beside the next report) is not added across report dates. Until 2026-12-14 they added every report in
the zip and divided by the largest net assets; the report has to be rerun to pick this up. Report dates
still differ between funds (§11).

**Results, version 5** (all 28 quarters, in-sample as below): recall **4,149 of 4,189 (99.0%)**, at least 96.3% by
count and 97.6% by value in every report, and 100% from 2024-07-31 on. On Stone Ridge's rows the rules flag 4,150
holdings and 4,149 are in the answer key. The 40 misses: Resilience Re's zero-coupon series notes (27, worth
almost nothing), Loma Re 2013-1 (5), White Rock's Randolph Re (4), Spectrum Capital 2017-1 (3) and Sierra 2020-1 (1).

**Results, version 4** (all 28 quarters, 2019 Q4 – 2026 Q3; in-sample, as for v3 below): recall **4,130 of 4,189 (98.6%)**. By report it
equals v3's below except 2024-01-31, which rises from 147 to 152 of 154 (98.7%, 99.8% by value). On Stone
Ridge's rows the rules flag 4,131 holdings and 4,130 are in the answer key.

**Results, version 3**, by report (in-sample, since the rules were set on these reports: see "What these
scores do and do not show" below):

| Stone Ridge report | cat bonds | found, v2 | found, v3 | recall, v3 | by value, v3 |
|---|---|---|---|---|---|
| 2019-10-31 | 112 | 100 | 107 | 95.5% | 96.8% |
| 2020-01-31 | 108 | 97 | 103 | 95.4% | 96.7% |
| 2020-04-30 | 118 | 107 | 113 | 95.8% | 97.3% |
| 2020-07-31 | 118 | 106 | 112 | 94.9% | 97.9% |
| 2020-10-31 | 121 | 109 | 115 | 95.0% | 97.8% |
| 2021-01-31 | 113 | 105 | 109 | 96.5% | 99.2% |
| 2021-04-30 | 104 | 96 | 100 | 96.2% | 99.0% |
| 2021-07-31 | 95 | 88 | 91 | 95.8% | 98.9% |
| 2021-10-31 | 90 | 84 | 87 | 96.7% | 98.7% |
| 2022-01-31 | 79 | 75 | 78 | 98.7% | 100.0% |
| 2022-04-30 | 70 | 66 | 69 | 98.6% | 100.0% |
| 2022-07-31 | 76 | 72 | 75 | 98.7% | 100.0% |
| 2022-10-31 | 85 | 79 | 83 | 97.6% | 97.7% |
| 2023-01-31 | 93 | 88 | 92 | 98.9% | 100.0% |
| 2023-04-30 | 106 | 99 | 105 | 99.1% | 100.0% |
| 2023-07-31 | 127 | 122 | 125 | 98.4% | 99.8% |
| 2023-10-31 | 138 | 133 | 136 | 98.6% | 99.8% |
| 2024-01-31 | 154 | 144 | 147 | 95.5% | 98.1% |
| 2024-04-30 | 187 | 180 | 185 | 98.9% | 99.8% |
| 2024-07-31 | 187 | 185 | 187 | 100.0% | 100.0% |
| 2024-10-31 | 188 | 186 | 188 | 100.0% | 100.0% |
| 2025-01-31 | 206 | 204 | 206 | 100.0% | 100.0% |
| 2025-04-30 | 231 | 229 | 231 | 100.0% | 100.0% |
| 2025-07-31 | 247 | 245 | 247 | 100.0% | 100.0% |
| 2025-10-31 | 250 | 248 | 250 | 100.0% | 100.0% |
| 2026-01-31 | 246 | 245 | 246 | 100.0% | 100.0% |
| 2026-04-30 | 267 | 265 | 266 | 99.6% | 99.9% |
| 2026-07-31 | 273 | 272 | 272 | 99.6% | 99.9% |

In total 4,125 of 4,189 (98.5%) for v3, against 4,029 (96.2%) for v2. Every report is at least 95% by value
(the lowest is 96.7%, 2020-01-31) and every report but one by count: 2020-07-31 finds 112 of 118
(94.9%), its six misses being three Matterhorn Re notes reported at 0%, Resilience Re's series notes
1711A and 1741A (worth $0) and Loma Re 2013-1 Class C. From 2024-07-31 on, recall is 99.6–100%. The 64 misses left by v3
(v4 finds five of them):
- **50 carry no coupon and R6 cannot lift it**: Resilience Re's zero-coupon series notes (27 report rows,
  $0.1 million in all) and Matterhorn Re's notes (13, $54 million), flagged high in no other holding;
  Residential Re 2020-II Class 1 and White Rock Insurance (SAC)'s Randolph Re (4 each, not a vehicle
  name in White Rock's case); and two new issues at 0% that no other fund yet reports with a coupon
  (Hestia Re 2026-1 Class C, Sanders Re III 2026-3 Class A).
- 5 are Loma Reinsurance (Bermuda) Ltd: "Reinsurance" but not in a vehicle form, and 0.5 points over the
  T-bill, so neither high nor medium.
- 4 report no rate and no maturity (Vitality Re XV 2024, Veraison Re 2024-1, Sanders Re III 2024-1).
- 4 are plain names no cat bond fund other than Stone Ridge's held: Spectrum Capital Ltd. 2017-1
  (3) and Sierra 2020-1 Class A (1); and 1 (Fuchsia 2023-1) matures 99 months out, past R3's 96.

On Stone Ridge's rows the rules flag 4,126 holdings and 4,125 are in the answer key. The other is
Kilimanjaro III Re 2019-1 Class A-1 on 2024-10-31 ($12.8 million), which v1 files as event-linked in
every other report but logged as `xml_unmatched` here (the XML lists it, v1 found no printed-schedule
row), so it is a cat bond the answer key misses, not a false hit.

**What v3 changes in all funds' filings.** 39,106 holdings flagged by the rules (36,431 high, 2,675
medium), against 37,878; with R4, 39,386 holdings in all. Added: the "Capital" vehicles (143 holdings,
$0.52 billion summed over reports), R6's no-coupon rows (145, $0.34 billion) and R7's plain names (1,018,
$1.40 billion); most of these were already in `flag` through R4, and the ones that were not are 415
holdings, chiefly Atlas Capital DAC (2023 on), Marlon Ltd., Meadows Ltd., Atlas Capital UK 2018
PLC (held only by Stone Ridge's high-yield fund, so the answer key never had it) and Hexagon II Re.
Every name added outside Stone Ridge was read: all are cat bonds, including two holdings filed under the
wrong issuer name but carrying a cat bond's identifier ("Torrey Pines Resort, Ltd.", "Matterhorn
Refrigeration & Air Conditioning Services"). Dropped: 78 holdings ($144 million): Crédito Real (32),
Anolis Capital Markets PCC (24), PCC Global plc (21) and the Société Générale note (1). Market totals
move by −$3 million to +$80 million per period; 16 funds whose only flagged holding was one of these
drop out of the marts (2026Q2: 80 funds holding cat bonds, not 89).

**Sample, version 3** (`screener_precision_sample_all_v3.csv`, seed 2026121303): 100 holdings from every
period (2019: 2, 2020: 5, 2021: 8, 2022: 9, 2023: 9, 2024: 17, 2025: 28, 2026: 22); 97 high, 3 medium.
**100 cat bonds, 0 not: precision 100%** (high 97 of 97, medium 3 of 3; a proxy, see below). From
filing evidence alone it is 97 cat bonds and 3 unsure (97% to 100%): the three rows flagged only through
R7, which the judging does not count as their own evidence, Atlas Capital DAC (Pioneer Diversified High Income Fund, 2025 Q1)
and Marlon Ltd. (Pioneer ILS Interval Fund, 2026 Q3; Nationwide Strategic Income Fund, 2025 Q2). The
second review settled both issuers as cat bonds: Atlas Capital DAC Series 2024-1 from the sponsor's press
release (SCOR; US named storm and US and Canada earthquake, risk period to 31 May 2027, matching the
note's 2027-06-08 maturity) and Marlon Ltd. Series 2024-1 from a quarterly market report's list of cat
bond issues (Gallatin Point Capital, Florida named storm, $150 million, May 2024). Sources are in the
script's `HAND_REVIEWED`; as before, they settle sample rows only.

**What these scores do and do not show.**
- **Recall is in-sample.** v3's rules were written after reading v2's misses on these same 28 Stone Ridge
  reports: the "Capital" pattern's examples (Atlas Capital UK 2019, Vita Capital VI, Horse Capital I,
  Atlas IX Capital) are answer-key misses, R7 was added for others (Hypatia, Sierra, Spectrum Capital),
  and R6 for bonds reported at 0% before their first coupon. The 96 bonds v3 finds over v2 (4,029 →
  4,125) are bonds whose misses the rules were written for. v2's scores carried the caveat "rules set
  on 2026 Q3" and its Phase 9 scoring kept 2024-07-31 as a holdout (98.9%); in v3 every report is a
  tuning report and none is held out. So 98.5% measures how well the rules fit the reports used to set
  them, not how they do on reports they have not seen. Likewise R5's v3 additions (Crédito Real, the
  Swiss Re AG note, PCC Global, Anolis) are the false hits found in v2's sample and the Phase 10 review,
  which the v3 sample can no longer find. An honest out-of-sample check, not yet done: (1) keep v3
  frozen and score Stone Ridge's reports that were not loaded when it was set, from 2026-10-31 (the
  2026 Q4 zip) on, before changing any rule, and report that recall separately; (2) for a retrospective
  figure, set the rule changes from some reports only (say 2019–2022) and score the others, which means
  re-deriving the rules without looking at the held-out misses, on the full warehouse.
- **Precision is a proxy.** 97 of v3's 100 verdicts were made by `scripts/judge_screener_sample.py`,
  3 by the second review. Of the 97, 71 rest on the issuer's name stem matching a vehicle in Stone
  Ridge's event-linked list: a naming signal close to R1, and the same list that feeds R4 (the sample
  leaves out identifiers v1 knows, not vehicles). The other 26 rest on fund holdings: 21 because a fund
  named for cat bonds also holds the security, 5 because the sampled fund is one (all 5 Stone Ridge's
  high-yield fund). 14 of those 26 rows also carry R7, whose evidence is that same holding by a Pioneer,
  Victory or Brookmont fund (Stone Ridge's funds count as judging evidence, never as R7). So the
  script checks that a flagged row looks like what Stone Ridge or a cat bond fund holds, evidence that
  overlaps the screener's own rules; only the 3 second-review rows (and v2's 7) were checked against a
  public deal source. Read 100% as proxy precision, an upper estimate of what an independent check of
  the same rows would find. The same holds for v4's sample: 94 verdicts by the script, 2 from the second
  review's sources, 4 from Stone Ridge's filings or a web search of public sources.
- **R7-only rows are not independently checked.** Only 3 of v3's sample rows were flagged through R7
  without an R1 name, against 1,018 such rows in the v3 marts. In v4's marts 1,232 rows carry R7 and no R1
  ($1.62 billion summed over reports), among them 537 World Bank (IBRD) notes and 4 Asian Development Bank
  rows; v4's R6 also supports many of them. 742 of the 1,232 (401 of the IBRD rows, 2 ADB) are Stone Ridge's
  interval fund's own or carry an identifier that Stone Ridge's printed schedule lists as
  event-linked (R4), evidence that does not come from R7. The other 490 rows (outside the answer key fund, not
  known to v1: 136 IBRD rows of 8 bonds, 2 ADB rows of one, 352 other rows of 11 bonds, $599 million summed) are
  the pool of `scripts/sample_r7_only.py`, which draws a stratified random sample from the committed
  `mart_catbond_holding.parquet` with a fixed seed (2026121401; 15 IBRD rows, both ADB rows, 30 others)
  into `data/reference/screener_r7_sample_v4.csv` (it replaces v3's, which nobody had judged). The file names no funds and no other holders, since
  a cat bond fund holding the security is R7's own evidence; `verdict`, `evidence` and `judged_by` are
  empty, **pending a person's review** against a public source per issuer. The pool has only 20
  distinct bonds, so judging every bond would settle all 490 rows.
- **What the committed files reproduce.** Without the warehouse: the rule tests on 26 real staged rows
  (`tests/test_screen_rules.py`); recall on the three reports in the bulk fixtures, 107 of 112
  (2019-10-31), 80 of 85 (2022-10-31) and 273 of 273 (2026-07-31) (`tests/test_market_history.py`); every
  figure computed from `data/market/*.parquet`; and the judged sample. Only with the full warehouse (28
  zips, about 31 GB staged, and v1's warehouse): 108 and 83 for the first two of those reports, the
  28-report results above (v3 4,125, v4 4,130 and v5 4,149 of 4,189), the sample's draw, and the candidate and flag counts.
  The fixture and warehouse figures differ because R6 and R7 draw on other funds' filings in every
  quarter, which the fixtures (Stone Ridge's report alone) leave out: Spectrum Capital (2019) and Hypatia
  and Sierra (2022) are found only through cat bond funds' holdings.
- **R6 and R7 look across every report, later ones included.** A bond flagged high anywhere (R6), or
  held by a cat bond fund in any report (R7), changes how its holdings in earlier reports are
  classified. Loading a new quarter can therefore reclassify past holdings and restate past period
  totals in the marts, which are rebuilt from every quarter on each run: a period's total is "as
  classified with every quarter loaded so far", not as the screener would have seen it at the time.
  Recall carries the same look-ahead: a 2019 holding can be found through a cat bond fund's later
  report. A time-consistent variant would take R6 and R7 evidence only from reports on or before the
  holding's report date; not built. Compare `mart_period` before and after a new quarter to see any
  restatement.

**What v4 changes in all funds' filings** (2026-12-15, an audit of the marts against the original filings).
39,585 holdings flagged by the rules (36,408 high, 3,177 medium); with R4, 39,817 in all. Every name added or
dropped was read.
- Added: 653 holdings in 43 funds ($747 million summed over reports), all cat bonds already in the marts
  through other funds' holdings: Ursa Re II, La Vie Re, Vitality Re, Bonanza Re and others filed as `ABS-O`;
  the World Bank's 2017–2021 notes at Pioneer's funds; Galileo Re and Mona Lisa Re at Victory Pioneer CAT Bond
  Fund; Yardstick Re at PIMCO's.
- Dropped: 222 holdings ($516 million): Sector Re V (170, $456 million) and the company debt listed under R5
  (52, $60 million).
- 13 funds whose only flagged holdings were company debt leave the marts and one enters: 108 funds, not 120.
  Cat bond value per complete period moves by −$48 million (2024Q4) to +$49 million (2026Q2).
- Known gap: a World Bank note reported with no identifier and no CAR or CAT in its title stays unflagged (one
  holding, $0.3 million, 2025-03-31).

**Check against the original filings** (2026-12-15). 214 fund reports (all 94 of 2026Q2 and 2026Q3 and a random
120 of the earlier ones) were downloaded again from EDGAR as filed and read with a separate parser. All 8,128
of their holdings in the marts (v3) matched: value, balance, % of net assets, price, maturity and rate; so did
the funds' net assets, report dates and cat bond totals. The T-bill series equals the US Treasury's 13-week
bank-discount rate on all 735 days compared (2022, 2024, 2026).

**Sample, version 4** (`screener_precision_sample_all_v4.csv`, seed 2026121504): 100 holdings from every period
(2019: 2, 2020: 8, 2021: 6, 2022: 12, 2023: 14, 2024: 16, 2025: 20, 2026: 22); 91 high, 9 medium. **100 cat
bonds, 0 not: proxy precision 100%.** From filing evidence alone it is 96 cat bonds and 4 unsure (96% to 100%):
Hexagon Reinsurance DAC 2017-1 and Vitality Re X, settled by public sources, and two World Bank notes whose
ISINs Stone Ridge files as event-linked. Sources are in the script's `V4_REVIEWED`. A sample of 100 can miss
rare errors: v3's was also 100%, and the audit then found 222 wrong holdings (0.6%).

**What v5 changes** (2026-12-16, after the full check below). 36 holdings added, none dropped: 8 bonds in 13 funds, $31.8
million summed over reports, at most 0.4% of a period's value; 2026Q2 is unchanged. With R4, 39,853 holdings
(39,743 by the rules: 36,408 high, 3,335 medium). `n_funds_holding` also stops counting a fund whose cat bonds are all
worth $0, which lowers 2022Q1 and 2022Q2 by two funds and 2022Q3 and 2022Q4 by one.

**Full check against the original filings** (2026-12-16). Every fund report behind the v4 marts, 1,329 filings, was
downloaded from EDGAR as filed and read with a separate parser: all 39,817 holdings matched, and cat bond value and bond
count recomputed from those files matched in all 29 periods. Fund counts differed in the four 2022 quarters above.
Repeated on the v5 marts: all 39,853 holdings match, and value, bond count and fund count agree in all 29 periods.
Amendments filed up to 2026-12-15, after the data sets used here, exist for 53 fund reports (mostly PIMCO's for
2026-06-30); none changes a fund's cat bond value or net assets. Evidence that the v4 marts' 900 bonds are cat bonds: 752
are printed under EVENT LINKED BONDS in a Stone Ridge schedule (573 the interval fund's, 179 Stone Ridge Trust's shareholder
reports), 92.1% of 2026Q2 value; 125 more are held by a fund named for cat or event-linked bonds (5.6%); for 11 of the
other 23 a public source names the issuer's deal, and for 12 only other bonds of the same issuer are confirmed (2.3%
together). This does not show that nothing is missing: a cat bond with an unusual name that only general funds hold could
still be overlooked.

**Sample, version 5** (`screener_precision_sample_all_v5.csv`, seed 2026121605): 100 holdings (2019: 4, 2020: 7, 2021: 4,
2022: 16, 2023: 18, 2024: 22, 2025: 13, 2026: 16); 84 high, 16 medium. 100 cat bonds, 0 not: proxy precision 100%. From
filing evidence alone, 95 cat bonds and 5 unsure, settled by Stone Ridge's filings or public sources; 2 more rest on the
second review.

**Version history.**
- v1: medium confidence used the broad R1. Sample (seed 20261213): 73 cat bonds, 23 not, 4 unsure, so
  precision 73% to 77%. All 23 wrong rows were medium: company bonds whose names abbreviate Real Estate,
  Resources or Resorts as "RE" (Anywhere Real Estate, Canadian Natural Resources, Comstock Resources, Host
  Hotels & Resorts, Rexford Industrial Realty) and Reinsurance Group of America written "REINSURANCE GRP.
  OF". Recall was the same as v2. (Its sample's evidence column counted the sampled fund among the
  dedicated holders; v2's lists other funds there and the judging checks the holder's own name.)
- v2: medium confidence needs R1vehicle; R5 also matches "REINSURANCE GRP." Recall unchanged; the 23
  wrong rows are gone and none of Stone Ridge's medium-only cat bonds were lost. Over all 28 quarters
  (scored in Phase 10): 4,029 of 4,189 (96.2%), below 95% in 16 reports by count and 7 by value, all
  before mid-2024; 2026 Q3 sample (seed 2026121302) 99 cat bonds, 1 not (PCC Global plc).
- v3: "Capital" vehicles (R1, R1vehicle when floating); "PCC" needs Ltd or a protected cell; R5 adds
  Swiss Re AG and Crédito Real; R6 (same bond flagged high elsewhere lifts the no-coupon exclusion); R7
  (held by a cat bond fund other than Stone Ridge's). Sample drawn from every period (seed 2026121303):
  precision 100% (proxy); recall 98.5% (in-sample).
- v5: R8 flags a cat bond issuer's no-coupon notes. Sample seed 2026121605: precision 100% (proxy); recall 99.0%
  (in-sample).
- v4: R6 flags the same bond however a fund files it; R5 adds five companies and Sector Re V; World Bank "CAT"
  notes. Sample seed 2026121504: precision 100% (proxy); recall 98.6% (in-sample).

### 11.5 Marts (`market/marts.py`, `marts.sql`, `market-marts`)

The marts are built from the screener's flagged holdings (`mart_screen.flag`: the rules, or a CUSIP/ISIN
v1 files as event-linked on a debt holding). `python -m catbond.pipeline market` runs load → stage →
screen → marts → dq from the cached zips; load and stage skip quarters already done.

**Period.** The calendar quarter of the report date (`2026Q3`). A fund's public report covers the last
month of each fiscal quarter, so a fund has one report per calendar quarter; where it has two (6 fund ×
periods), period tables use the later one (`latest_in_period`). Period totals therefore blend report
dates within the quarter (2026Q2: Stone Ridge's interval fund at April 30, most funds at June 30; see
§11, "Only fiscal-quarter-end months are public"); marks are compared across funds only on the same
report date. A period is **complete** when the zips for its quarter and the
next are loaded, since reports are due 60 days after the month they cover (late filings aside): 2019Q4 to
2026Q2 are complete. 2019Q3 is partial because the SEC publishes from 2019 Q4, so only reports filed
from October 2019 are there; 2026Q3 is partial until the 2026 Q4 zip exists.

**Bond identity** (`assign_bonds`). Holdings that share an identifier are one bond. A CUSIP and an ISIN
reported on the same holding are linked, and an ISIN whose characters 3–11 are a CUSIP seen elsewhere is
linked to it (ISINs from CUSIPs and CINS embed them; for Euroclear `XS` ISINs those characters are a
common-code number, and the funds that report it in the CUSIP field are linked the same way). The groups
are connected components. When a US or Canadian ISIN embeds a different CUSIP from the one reported beside
it, one of the two is a reporting error: the CUSIP is set aside if its check digit fails and the ISIN's
holds, otherwise the ISIN is. A holding with no identifier joins the one bond whose holdings have the same
normalised name (v1's `name_key`) and maturity, else gets an `H…` key from them, as in v1. The bond key is
**v1's `bond_id`** when the group holds an identifier of a bond v1 knows; else the group's only valid CUSIP;
else, when funds report several CUSIP-field values (some put internal IDs there), the ISIN they share; else
the most-reported identifier (most funds, then most holdings). Results over 28 quarters (screener v5):
- 39,851 of 39,853 holdings matched by identifier. The other two have none: King Max Re DAC at The Ambassador
  Fund (2 reports), whose title adds "CAT BOND 01/05/27". Those terms are stripped before names are compared, so
  it joins the bond by name and maturity (until 2026-12-15 it was counted as a second bond).
- 906 bonds; 573 are bonds v1 knows and carry v1's `bond_id`; no bond links two v1 bonds.
- 26 bonds are reported under 2+ CUSIP-field values or ISINs (internal IDs such as `ACI2PJTV3`, Reg S
  CUSIPs, Euroclear numbers), all linked through a shared ISIN; 13 holdings (1 bond) had a contradictory
  pair: one fund reports Golden State Re II 2018-1 Class A's CUSIP `38123FAB4` with the ISIN
  `US38123FAA66`.
- 318 bonds are reported with maturities more than a year apart, as funds give the scheduled or the
  final (extended) maturity (Hexagon IV Re 2023-1 Class A: 2028-01-21 or 2031-01-07). PIMCO's funds mostly
  report the final date, Stone Ridge's and Pioneer's mostly the scheduled one, so the most-reported date
  depends on who holds the bond. `mart_bond` therefore keeps both; holdings keep their own.

**Scheduled and final maturity** (`_bond_maturity` in `marts.sql`). `maturity_date` is the scheduled maturity:
the most-reported date within 31 days of the earliest one (funds differ by a few days over weekends).
`final_maturity_date` is the most-reported date within 31 days of the latest one, and NULL when that is
within 31 days of the scheduled date (340 of 906 bonds have one). A report is set aside first when the same
fund reported a date more than 31 days later both before and after it and no other report supports it:
twelve funds gave Integrity Re 2024-1 (`45833UAL5`) a 2025 maturity on 2025-03-31 only. Against the most-reported date used until 2026-12-14 (screener v3's 914 bonds), 87 bonds moved to an earlier date and none to a later one; 69 of them
are among the 444 held in 2026Q2. Limits: when every fund reports only the final date, that date is taken as the
scheduled one; a bond already extended before 2019Q3 shows its first reported date; and for a bond extended
in steps (Residential Re 2016-I) the final date is the last extension reported, not the legal final.

**Tables.**
- `mart_catbond_holding`: one row per fund × report date × bond. Lots of one bond in one report would be
  summed, with a balance-weighted price (none occur: each security appears once per filing). Text fields
  come from the largest lot. `flagged_by` is `rules` or `known_identifier` (R4 only: 110 rows, $0.21
  billion summed over reports, against 39,743 rows and $116.7 billion by the rules; v3: 280 R4-only rows). `latest_in_period` marks the report period tables use. 2,622 rows have no price (not a principal
  amount, or no balance). `price_pct` is value ÷ balance × 100, so it is not a price when a fund reports a count
  of units as a principal amount: up to screener v3, 81 Sector Re V rows came out between 347 and 19,157. v4
  drops them and every priced row is at most 116; the warning `unit_priced_holdings` watches for new ones.
- `mart_bond`: identifiers, the most-reported name, currency and coupon type, scheduled and final maturity, first and last
  period, number of funds, and v1's deal, class, region and peril when v1 knows the bond. **Region and
  peril come only from v1; a bond v1 does not know is unclassified, never guessed from its name.** The
  classified share of value is 60–88% by period (lowest 2022Q3).
- `mart_fund`: every fund that held a cat bond in any period (108), with peak and latest holdings.
- `mart_fund_period`: those funds × every period they reported, with net assets and cat bond value, 0
  when they reported and held none, so exits show.
- `mart_period`: funds reporting, funds holding, bonds, holdings and value per period, and whether the
  period is complete. A fund counts as holding only if its cat bonds are worth more than $0 (v5); bonds
  and holdings still include positions reported at $0 (1 to 3 bonds in most periods from 2020Q1 to
  2024Q2, and a Claveau Re note in 2026Q2 and 2026Q3).

Sums are rounded (dollars to the cent) and ties broken explicitly, so a rebuild writes byte-identical
files: the order in which DuckDB adds floating-point values varies between runs.

**Rebuild time.** `market` into an empty warehouse from the 28 cached zips (this laptop, 2026-12-13):
29 min 2 s, inside the plan's target of about 30 minutes. Load 13 min 11 s, stage 8 min 34 s (about 2 min
of it rebuilding the filing tables over all quarters), screen 4 min 5 s, marts 5 s, checks about 3 min.
Its parquet files and tables were byte-identical to those of the incremental build. Adding one new
quarter should take about 10 minutes by these parts (about 3 to load and stage it, then the screener and
checks, which run over every quarter); not yet timed. Screener v3 (§11.4) takes 3 min 11 s on the loaded
warehouse (build 2 min 44 s, scoring 25 s, report 2 s), so a from-scratch rebuild should stay near 28
minutes; not re-timed. Its first filter runs over all 133 million staged holdings: written as one
regular expression with the full "Capital" vehicle pattern it took 4 min 4 s alone (v2's filter: 70 s),
so the filter matches "capital" as a plain word (85 s) and the exact pattern runs on the 2 million rows
it keeps.

**Outputs.** `data/market/<table>.parquet` (zstd, sorted; 1.3 MB in all, committed); and in
`output/market/`: `market_catbonds.md` (market by period, how holdings were matched, who held cat bonds in
the latest complete period), `who_holds_catbonds.csv` (every fund holding cat bonds in every period) and
`catbond_coverage_by_period.csv` (funds × periods, $ millions; blank where the fund filed no report).

**Results** (complete periods, screener v5): 28 funds held 202 bonds worth $2.15 billion in 2019Q4, 45
held 224 ($2.17 billion) in 2022Q4, 60 held 327 ($5.98 billion) in 2024Q4 and 75 held 444 ($9.92 billion)
in 2026Q2; 28 of the 108 funds hold cat bonds in at least 20 periods and 8 in one only. Of 8,139 bond ×
report dates held by two or more funds, the median gap between the highest and lowest price is 0 points
and the 95th percentile 0.9. Two gaps are over 25 points: Putnam Re 2021-1 on 2022-06-30, a repaid note's
residual that Nuveen's funds mark at 0.01 (worth $0.16 to $1.41) and another fund at 100 ($6,250); and Matterhorn Re SR2020-2 Class A on 2024-07-31,
which Stone Ridge's three funds mark at 29 (fair-value Level 3) and Pioneer ILS Interval Fund at 83
(Level 2).

### 11.6 Generic fund pipeline (`market/fund.py`, `fund_xml.py`, `fund`)

`python -m catbond.pipeline fund <series ID | CIK | ticker> [--xml-dir DIR]` writes v1's result tables for
one fund. It reads only the committed marts in `data/market/`, so it needs no warehouse, and it stays out
of `all`, `market` and the weekly refresh.

**Which fund.** A series ID (`S000039565`), a CIK (`1616037`, for a trust with one series that held cat
bonds, or a fund with no series), a mart key (`CIK1581005`) or a share-class ticker. Tickers come from the
SEC's mutual fund list (`company_tickers_mf.json`), fetched through `edgar/client.py` and cached for a
week. A CIK whose trust has several series that held cat bonds is refused with the list to choose from.

**v1's tables from the marts.** The fund's `mart_catbond_holding` rows (`latest_in_period`) and
`mart_fund_period` rows fill v1's `periods`, `holdings` and `bonds` tables in an in-memory database, and
v1's own views and analytics (`db/views.sql`, `analytics/exposure.py`, `analytics/event_study.py`) run
on them unchanged. Mapping:
- **Description**: v1's "deal Class x" for a bond v1 knows, else the fund's own title.
- **Region and peril**: v1's, for a bond Stone Ridge has held; otherwise `Unclassified`. Never guessed
  from the name (V2_PLAN D4). Every exposure view shows the classified share.
- **Principal in USD**: the balance for a USD principal amount (written-down bonds stay at par, as in v1),
  else value ÷ price.
- **Coupon margin** (`spread_bps`): the screener's margin, the annualized rate minus the 3-month T-bill
  (§11.4), for USD floating coupons only. v1 reads the printed spread; see the differences below.
- **Not in N-PORT** (left NULL): cost, acquisition date, coupon index; so v1's "new purchases" split and
  anything built on cost is empty for other funds.
- **Not a par price.** `mart_catbond_holding.price_pct` is value ÷ balance × 100 as filed. Readers treat
  a price above **150** (`marts.PAR_PRICE_MAX`) as not a price per 100 of par and leave it NULL. Up to screener
  v3 that caught Sector Re V sidecar notes (Swiss Re), whose balance is not their par ("prices" of 347 to 19,157).
  Since v4 they are not in the marts and the highest price is 116, so the limit is only a guard; `meta.json`
  still counts rows above it per fund (`n_price_not_par`, now 0).

**Maturity.** A fund that reports a bond's final maturity (§11.5) gets the scheduled one until that date
passes, then the date it reports, so maturity ladders compare across funds. The site's fund pages apply the same rule.

**Hurricane Ian for other funds.** v1's constant-holdings design on the fund's own calendar
(`event_study.fund_windows`): its last report before landfall (2022-09-28) and its first on or after it,
at most 123 days apart, and the next two reports as the recovery path. A bond whose region or peril is
unknown goes to an `unclassified` group, never to the control group, and the treated-vs-control tests run
only with at least two bonds in each. The seasonal comparison repeats the fund's own window months each
year; its event labels are Stone Ridge's and are shown only for Stone Ridge's Jul 31 → Oct 31 window. A
fund with no reports either side of landfall, or no bond held at both that was priced 80 or more before
(three small funds, whose only such bonds were already written down), gets no Ian tables; the market-wide
study (§11.7) still counts their dollar impact.

**The fund's own XML files** (`--xml-dir`, `fund_xml.py`). Each `*.xml` / `*.xml.gz` is parsed with v1's
`parse/nport_xml.py`. A filing of the fund (same series ID; same CIK for a fund with no series) for a
period the marts lack becomes one more report: its holdings run through the screener's SQL (same rules
and version) in a scratch database, and a debt holding whose CUSIP or ISIN the marts already hold counts
too. The marts win for any period they cover, because the data sets apply amendments across filings. A
lone file cannot see other funds' filings, so R6 and R7 (§11.4) cannot fire from it; only the marts'
identifiers stand in for them. In the test fixture this drops one bond (Hypatia Ltd. 2023-1 Class A,
caught on real data by R4 and by the marts), 230 of v1's 231 in 2025-04-30.

**Outputs.** `output/funds/<fund_key>/`: one CSV per table and `meta.json` (source, periods, fields not in
N-PORT, XML files read, Ian windows and results). For funds other than Stone Ridge, the same tables as
parquet in `app/snapshot/funds/<fund_key>/`, which the dashboard's fund picker reads. Stone Ridge keeps
v1's snapshot; for it the command also writes `compare_v1.csv`.

**Stone Ridge against v1** (2026-12-14, all 28 reports from 2019-10-31 to 2026-07-31):
- Cat bond value equals v1's XML value (to the cent) in 27 of 28 reports and net assets equal v1's XML
  net assets in all 28. The exception, 2024-10-31 (+5.25%): Kilimanjaro III Re, which v1 could not place
  in that report's printed schedule.
- Bond counts: equal in 22 reports, within 4 in the rest. v1 counts bonds in the printed schedule,
  including some with no XML value; the marts count filed holdings.
- v1 values from the printed schedule (`d_value_vs_v1_schedule_pct`) differ by up to 1.8% (2023-04-30) apart from 2024-10-31
  because schedules round and sometimes list bonds the XML lacks.
- Region and peril shares within 1.3 and 3.7 points: four bonds sit under different schedule headings in
  different v1 reports, and the marts give a bond one label.
- Ian: identical groups and bond counts (treated 39, US other 4, control 22); mean changes agree to 0.0001
  points and the dollar impact to $1.
- Coupon margin: the median report is 1.5 bps below v1's printed spreads (range −129 to +27). The large
  gaps are reports with many new issues whose first coupon is not set yet (2024-04-30: 685 against 814).

**Other funds run** (2026-12-14): Pioneer ILS Interval Fund (CIK 1616037; 28 reports; Ian window
2022-07-29 → 2022-10-31, 46 bonds held at both, −2.07% of net assets), Stone Ridge High Yield
Reinsurance Risk Premium Fund (S000039565; 28 reports; Ian −7.42% of net assets over 201 bonds), Victory
Pioneer CAT Bond Fund (S000089751; 6 reports from 2025-04-30) and PIMCO Income Fund (S000016548; 11
reports from 2023-12-31, cat bonds 0.5% of net assets); the last two have no Ian window.

### 11.7 Market analytics (`market/analytics.py`, `analytics.sql`, `market-analytics`)

`python -m catbond.pipeline market-analytics` reads the committed marts in `data/market/` (no warehouse) and
writes its tables to `data/market/analytics/*.parquet` (committed, 0.5 MB; the directory site reads them)
and CSVs, `summary.json` and the alerts digest to `output/market/analytics/`. It runs last in `market`,
never in `all` or the weekly refresh. Prices are per 100 of par; a price above 150 is not one (§11.6) and is
left out; a price of 0 (a total loss) is kept. Results below: screener v5 marts, 2026-12-16.

**Manager.** Funds of one adviser usually mark a bond identically, so dispersion is also measured between
managers. The manager key is a heuristic: the first word of the fund's name, or of its registrant's name when
the fund's starts with a generic word (Capital, Multi-Asset, Multi-Strategy, Global, The), then aliases for
one adviser under several names: Victory Pioneer and Amundi → Pioneer (Victory Capital bought Amundi US,
Pioneer's adviser, in 2025), CREF, TIAA-CREF and NuShares → Nuveen, NVIT → Nationwide, NB → Neuberger, MML →
MassMutual, AIM → Invesco. 108 funds map to 16 keys (PIMCO 50, Pioneer 26, Nuveen 12, Stone Ridge 3).
`fund_manager.parquet` lists them.

**Mark dispersion** (`dispersion_bond_month`). A bond marked by two or more funds in the same **report
month**. N-PORT report dates are month-ends, some calendar and some the last business day (Pioneer
2022-07-29, Stone Ridge 2022-07-31: the same valuation), so the month is the key; Phase 10's DQ check
(§11.5) used the exact date and saw fewer pairs. Per bond × month: funds, managers, min, max, median and
standard deviation of price, the range (max − min), and the **range between managers' average marks**
(NULL with one manager); whether the funds use different fair-value levels. Positions under 25,000 of par (`MIN_PAR`) are left out: only
three bonds have any (Hestia Re 2022-1, Putnam Re 2021-1, Espada Re 2016-1), all residuals of repaid or
written-down notes, and one such pair (Putnam Re at 0.01 and 100) would otherwise be the widest gap. Over 28
quarters: 7,998 bond × months; median range 0, 95th percentile 0.96 points; 4,703 with two or more managers,
median 0.11, 95th percentile 1.43, 8.0% more than a point apart. The widest: Matterhorn Re SR2020-2 Class A in July 2024
(Stone Ridge 29, Pioneer 83), FloodSmart Re 2023-1 Class B in July 2025 (50 against 71), Residential Re
2016-I Class 10 in October 2022 (20 against 40). Tables by period and by period × Ian group.

**Did disagreement widen after Ian?** Yes, for a quarter, and across the market. Mean range between
managers by period: 0.23 points (2022Q2), 0.71 (2022Q3, which holds September 30 reports two days after
landfall), 1.70 (2022Q4), 1.06 (2023Q1), 0.66 (2023Q2); share more than a point apart 3% → 13% → 36% →
22% → 14%. Paired test: bonds marked by two or more managers in a report month of June–August 2022 and of
September–November 2022, the last range before against the first after (Wilcoxon signed-rank, two-sided,
on non-zero changes): all 75 bonds, median 0.24 → 0.54 points, 44 wider, 18 narrower, p = 0.000008; US wind
and multiperil ("treated", 26) 0.18 → 0.47, 15 wider, 5 narrower, p = 0.002; earthquake and non-US
("control", 13) 0.24 → 0.44, 6 wider, 5 narrower, p = 0.58; unclassified (33) 0.25 → 0.72, p = 0.002.
So the widening is clearest in the bonds Ian could hit, but control bonds' ranges also rose in 2022Q4 (median
0.54), so it is not only an Ian-exposure effect; samples are small and the groups use v1's labels only.

**Market-wide Ian study** (`ian_market_*`). v1's constant-holdings design (§8) in every fund with reports
either side of landfall, on each fund's own dates (`event_study.fund_windows`, §11.6): bonds held at both,
priced at both; dollar impact = price change × principal held before (later trades ignored); mark changes
leave out bonds priced under 80 before (v1's rule), dollar totals keep them. Groups by v1's region and peril
(§8), `unclassified` for bonds v1 does not know. Pooled two ways: fund × bond pairs, and **bond-level** (a
bond's mean change across the funds that held it), which the treated-vs-control tests use, since one bond in
five funds is not five observations. Windows differ: funds on calendar quarters compare June 30 with
September 30, two days after landfall, so their post marks may not yet show the storm.
Results: 44 funds, 686 pairs, $218.2 million lost on the pre-event positions. Stone Ridge's interval fund
matches v1 exactly (74 bonds, −$18.41 million, −1.53% of net assets); its High Yield fund −7.42%, Pioneer
ILS Interval Fund −2.07%. Bond-level mean change: treated −8.30 points (52 bonds), US flood and other −32.1
(9), control −1.98 (41), unclassified −9.90 (101); medians −1.81,
−33.2, −1.97, −2.25. Treated minus
control: mean −6.32 points (Welch p = 0.007), median +0.16 (Mann–Whitney one-sided p = 0.20): as in v1,
the mean is driven by a few large markdowns, not a broad shift.

**Fund flows** (`fund_flows`, `market_flows`, `fund_exits`). Each fund's reports in period order with net
assets and cat bond holdings, the change since its previous report, and a status: **entry** (cat bonds, none
or no report before), **exit** (none, after holding), holding, none. A fund that held cat bonds and filed no
report in the next complete period is an exit there (`stopped_reporting`). Per period: funds holding,
entries and their holdings, exits and what they held, and the change in funds holding at both consecutive
reports; these add up to the market's change when no fund skips a period. N-PORT gives positions, not
trades, so a change mixes purchases, sales and price moves; "flows" here means holdings changes, not cash.
Largest "exits" are relabellings: Pioneer CAT Bond Fund ($612 million) and four other Pioneer funds stopped
reporting in 2025Q1–Q2 when Victory Capital took them over; Victory Pioneer CAT Bond Fund appears as an entry in 2025Q2 ($1.05 billion entered that period). The series IDs differ, so the marts treat them as
different funds; not merged.

**Alerts** (`alerts.parquet`, `alerts_<period>.md`). For each complete period whose previous period is
loaded: **new bonds** (first held by any fund in the period, with funds and value), **marks down 10 points
or more** at the same fund between its reports in consecutive periods, and **funds entering and leaving**.
The digest is written for the latest complete period (2026Q2 against 2026Q1: 65 new bonds, 17 fund × bond
markdowns: FloodSmart Re 2023-1 Class B at Pioneer's funds 40 → 5 and Stone Ridge's 42.5 → 12.5, Sanders
Re III at 13 PIMCO funds 65 → 32.8; 6 funds entering, none leaving). Over all periods: 715 new bonds, 556
markdowns, 105 entries, 42 exits.

**Tests** (`tests/test_market_analytics.py`) run on rows of the real marts for four funds around Ian and in
2026Q1–Q2 (`tests/fixtures/analytics_marts/`, built by `scripts/make_analytics_fixture.py`), and check
Stone Ridge's Ian impact against v1's.

### 11.8 Directory site (`site/`, `python -m catbond.pipeline site`)

A static site built from committed files only: the marts and Phase 13's tables in `data/market/`, Phase 11's
fund pipeline run per fund on the same marts, and `data/reference/`. No server, database or
network; links are relative, so it works from a GitHub Pages project path or a local folder. `site/` is
not committed: `.github/workflows/pages.yml` builds and publishes it on pushes that change its inputs.
The build checks every local link (`site/linkcheck.py`: href and src targets, #anchors, and the pages
the JavaScript links to from its JSON) and fails on a broken one; external links (sec.gov, FRED, GitHub) are
listed, not fetched. Build on this laptop: 127 s for 1,015 pages, 22 MB (about half of it the fund
pipeline for 108 funds).

**Pages.** Home (market size, funds holding, the dispersion and Ian findings, latest alerts); Bonds (all 906 in one table with filters for region, peril, issuer or name, maturity year, funds holding and "held in
the latest period", and sorting, all kept in URL parameters); one page per bond (identifiers, every fund
that held it with its last value, price and fair-value level, its marks by fund over time, and the price
spread between funds by month from `dispersion_bond_month`); Funds; one page per fund (holdings and % of
net assets over time, peril and region mix with the classified share, largest holdings, the Ian result
from §11.7, every report with its change and a link to the filing); Pricing (§11.9); Compare (two to four funds: latest
figures, peril mix, bonds they all hold, holdings and % of net assets over time); Alerts (the §11.7 digest
for the latest complete period and counts for every period); Methodology (a short public summary written in
`templates/methodology.html`, linking to this file; update it when a method it describes changes); Sources (every N-PORT data set used, the T-bill series, and every fund report with
cat bonds linked to its filing on EDGAR, `https://www.sec.gov/Archives/edgar/data/<CIK>/<accession
without dashes>/`).

**Rules carried over.** Region and peril only from v1 (else Unclassified, and the classified share shown);
prices above 150 are not prices per 100 of par (§11.6) and are blank; deal terms (sponsor, trigger,
expected loss) only from `deal_metadata.csv` rows with `verified=true`, with their source URL. On
2026-12-14 none of its 31 rows is verified, so no bond page shows a deal terms section. Charts are inline SVG drawn
at build time; search loads a JSON index (`search.json`) and needs the site served over http; the browse and
compare pages carry their data and script inline, so they also work opened from a folder.

### 11.9 Pricing (`market/pricing.py`, `pricing.sql`, in `market-analytics`)

What cat bonds pay, estimated from the coupon rates and prices funds report. Tables `pricing_*.parquet` in
`data/market/analytics/`; shown on the site's Pricing page, bond pages and bond list.

**Coupon margin.** The screener's `margin_pct` (annualized rate minus the 3-month T-bill on the report date,
§11.4) for US dollar floating or variable coupons, kept between 1 and 30 points. Under 1 point is a discount
note, a bond past its scheduled date, or a new bond whose first coupon is not set yet. Per bond and quarter:
the median of each manager's funds, then the median of managers, so PIMCO's 50 funds count once.
Funds that report the margin alone as the rate are left out, since subtracting the T-bill again makes their
margin too low. They are found from the data (`pricing_spread_only_fund`): over bond-quarters other managers
also report, with the T-bill above 1%, the fund's whole rate is within 0.3 points of the others' median margin more than
half the time, over at least 20 comparisons. One fund qualifies: The Ambassador Fund (87% of 1,351).

**Check against printed spreads.** On 3,853 bond-quarters where Stone Ridge's schedule prints a spread of 1
point or more, the estimate is within 0.25 points in 91% and 0.5 in 95% (median difference −0.01). It is
weakest in 2020Q2 (59% within 0.5), when T-bill rates fell faster than coupons reset. This is not an independent sample: Stone
Ridge's own rates are among the inputs. One bond can be further off, because funds sometimes report different
rates for it (Cape Lookout Re 2025-1 A in 2026Q2: 5.4 to 6.7 against 6.9 printed); bond pages show the range when
it is over 0.5 points. Averaging over a bond's life was tried and is less accurate (94% within 0.5), as printed
spreads do change on about 100 bonds.

**Spread at funds' prices.** Margin + (100 − price) ÷ years to scheduled maturity (§11.5), with the median
price across managers, for bonds priced 80 or more with at least a year to go (shorter terms make the
division unstable; below 80 the price reflects expected losses). It is a simple straight-line measure, not a discount margin: no
discounting, no seasonality of hurricane risk, no expected loss. Where every fund reports only the final
maturity, the discount is spread over too many years. The medians (all bonds and by peril) use the same bonds for margin and
spread; medians of fewer than 5 bonds are not shown.

**New bonds.** First held by any fund in a complete period from 2020Q1 on (everything in 2019Q4, the first
complete period, looks new), at least 300 days before scheduled maturity. The margin is the median over the bond's first
four quarters with one; it is within 0.5 points of the first printed spread for 92% of 389 bonds. "New" means new to US funds,
so a bond issued earlier and bought later counts in the year bought.

**Results** (complete periods to 2026Q2). The median spread at funds' prices was 4.9% in 2021Q4, rose to 6.3% by 2022Q2,
before Hurricane Ian, and to 10.1% in 2023Q1, then fell to 5.4% in 2026Q2 (292 bonds). Over the same quarters the median
coupon margin moved from 5.7% to 6.3% and 6.0%, with its highest value, 7.8%, only in 2024Q4. The 2023Q1 peak is 9.0 to
10.3% if the rules change (6 months or 2 years to maturity, or price of at least 90). Windstorm peaked at 12.0%, multiperil at
9.2% and earthquake at 6.7%, all in 2023Q1. New bonds' median margin went from 5.2% (2021) to 7.8% (2024) and 5.2% (2026 to Q2).
None of this adjusts for risk: N-PORT has no expected loss, and the mix of bonds changes.
