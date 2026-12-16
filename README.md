# Cat Bond Holdings Pipeline

A data pipeline on real, public cat bond holdings. It reads seven years of SEC filings by the Stone Ridge
Reinsurance Risk Premium Interval Fund (Stone Ridge Trust II, CIK 1581005), parses and reconciles every
event-linked bond the fund held at each quarter-end, loads them into a DuckDB warehouse with data-quality
checks, and runs exposure analytics, a Hurricane Ian event study, scenario shocks and a constrained
re-optimisation. Results go to a Streamlit dashboard, a self-contained HTML report and Tableau extracts.

Every holding, price and coupon comes from a filing on EDGAR and traces to its accession number. Nothing is
estimated except where it says so (the flagged expected-loss proxy, §7 of [METHODOLOGY.md](METHODOLOGY.md)).

![Dashboard overview](docs/img/overview.jpg)

## Findings

Quarter-ends 2019-07-31 to 2026-07-31 (29 periods, 57 filings, 574 distinct cat bonds). Every number below
is printed, with the query behind it, by `python scripts/findings.py` against the warehouse.

- **A smaller, far more diversified book.** The cat bond book was $534M (11.0% of a $4.9B fund) in July
  2019, fell to $195M by January 2023 and is $283M across 273 bonds (17.9% of $1.58B) at July 2026. The rest
  of the fund is quota shares and other reinsurance-related securities. The effective number of bonds
  (1 / Herfindahl) fell from 52 to 34 in April 2022 and has since risen to 167; the ten largest positions
  were 32% of the book in 2019, peaked at 45% in April 2022 and are 13% now.
- **Peril mix moved from multiperil to windstorm.** Multiperil fell from 63.9% to 43.4% of the book and
  windstorm rose from 14.2% to 34.9%; earthquake held near 14%. Flood bonds have been held since 2020;
  cyber (from 2024), terrorism (2025) and brushfire (2026) are new, each at most 2.3% of the latest book.
  The United States is 84.5% of the latest book.
- **Coupon margins peaked in 2024 and are easing.** The value-weighted margin over the floating index rose
  from 596 bps (2019) to a peak of 814 bps (2024-25) and is 727 bps now. New purchases (bonds acquired in the
  quarter and not held the quarter before; quarters with ≥ 5) peaked at 974 bps in July 2024; 2026
  purchases came in at 520-671 bps.
- **Hurricane Ian cost the book $18.4M, 1.53% of NAV,** measured on the 74 bonds held on both 2022-07-31
  and 2022-10-31, so trading cannot move the result. The book's price (fair value ÷ par) fell from 82.9 to
  77.5. US windstorm/multiperil bonds lost $12.5M. Leaving out the 9 bonds already priced below 80 before the
  storm (written down for earlier events), their mean mark fell 6.7 points, the median only 1.4, and 28%
  fell by 5 points or more. The hit was concentrated (Integrity Re 2020-1 A 98.9 → 45.0, Kilimanjaro III Re
  2019-1 A-1/A-2 ~93 → 60, FloodSmart Re 2020 B 95.4 → 17.5). The mean gap to the control group (−5.0
  points) is significant (Welch p = 0.02), but a rank test finds no shift in the typical bond (p = 0.23), and
  with the written-down bonds kept the gap is −3.2 points, p = 0.10. In the same quarter of the other six
  seasons the US wind/multiperil mean ranged from −1.5 (2021, Ida) to +3.1 points.
- **Scenarios on today's book:** an Ian-like repeat (each group's observed value-weighted change; US flood
  takes the flood bonds' change, other US perils the control group's) costs $25.0M (1.58% of NAV); the
  severe version (10th-percentile changes) $47.8M (3.02%); US windstorm −30% with US multiperil −15% $42.7M
  (2.70%); US earthquake −40% $13.2M (0.83%).
- **What tighter optimisation would imply, and why it is mostly a bet on seven numbers.** At the fund's own
  expected loss, re-weighting the 265 bonds priced 90 or more into 24 bonds at a 5% cap raises margin minus
  expected loss from 5.45% to 6.19%. But 250 of those bonds use the proxy EL (margin ÷ 4.18), under which
  every bond earns the same 3.18 × EL, so no portfolio of them could beat 5.74%. The rest of the gain comes
  from 7 bonds whose published, web-sourced and unverified ELs imply a higher multiple; they take 35% of the
  optimal book. The optimum is not unique: among the portfolios earning 6.19%, the lowest simulated CVaR99
  is 25.6%, against 64.4% for the fund (US wind and multiperil bonds share hurricane events in the
  simulation); a tighter CVaR budget costs little (6.11% at 19.3%). With position limits nearer the fund's
  own (≤ 1.5%) the gain shrinks to 5.88%. Read this as what the constraints imply, not as a view on the
  fund's positioning.

![Hurricane Ian event study](docs/img/ian.jpg)

## Architecture

![From SEC filings to the dashboard: two pipelines, one for Stone Ridge in depth and one for every US fund, feeding a Streamlit dashboard, an HTML report, Tableau files and a directory site](docs/img/dashboard_flow.svg)

The overview above shows both pipelines: Stone Ridge in depth (v1) and every US fund from the SEC's quarterly
data sets (v2), with Stone Ridge's known bonds as the answer key for the v2 screener. The v1 stages in detail:

```mermaid
flowchart LR
    subgraph EDGAR["SEC EDGAR (CIK 1581005)"]
        S[submissions JSON]
        X[N-PORT XML<br/>every quarter-end]
        H[Schedule of Investments<br/>N-PORT Part F, N-CSR/N-CSRS]
    end
    S --> C["edgar/client.py<br/>≤ 5 req/s · retries · permanent cache"]
    X --> C
    H --> C
    C --> D["discover.py<br/>period → documents, amendments win"]
    D --> P1["parse/nport_xml.py<br/>CUSIP/ISIN, values, FX"]
    D --> P2["parse/schedule_html.py<br/>region / peril / coupon / maturity"]
    P1 --> R["parse/reconcile.py<br/>tiered match + alias resolver"]
    P2 --> R
    R --> W[("DuckDB warehouse<br/>holdings · bonds · filings<br/>views · reconcile_issues")]
    M["data/reference/deal_metadata.csv<br/>curated, cited, unverified"] --> W
    W --> Q["quality/checks.py<br/>critical · warning · info"]
    Q --> A["analytics/<br/>exposure · Ian study · scenarios · optimizer"]
    A --> W
    W --> E["report/export.py"]
    E --> SN["app/snapshot/*.parquet"] --> ST["Streamlit dashboard"]
    E --> TB["output/tableau/*.csv"]
    W --> HR["HTML report"]
    W -. optional .-> PG[("Postgres<br/>DATABASE_URL")]
```

`python -m catbond.pipeline all` runs the stages in order: `ingest → load → enrich → dq → analytics → export
→ report → sync`. A critical data-quality failure stops the run before anything is exported. The weekly
GitHub Actions workflow (`.github/workflows/refresh.yml`) runs the same command and commits the refreshed
dashboard snapshot.

## Data provenance

- **Source:** the fund's N-PORT XML (every quarter-end: identifiers, balances, values, currency, fair-value
  level) and its full Schedule of Investments in HTML (region and peril headings, coupon terms, maturity,
  acquisition date). The HTML schedule is in N-PORT Part F only for fiscal Q1 and Q3 (January and July);
  April and October schedules come from the N-CSRS and N-CSR shareholder reports, and July 2019 from an
  NPORT-EX exhibit. Amended filings replace originals. Coverage per period:
  [`data/coverage/coverage.csv`](data/coverage/coverage.csv).
- **Reconciliation:** the two documents are matched bond by bond and the schedule's fair value is the
  canonical value; for every period the parsed event-linked total equals the schedule's printed total
  (largest gap $1) and all holdings sum to TOTAL INVESTMENTS. Rows that do not match, and matched rows whose
  values or currencies disagree, are logged in `reconcile_issues`, not dropped.
- **Not in the filings:** expected loss, attachment probability, trigger type and sponsor. These come from
  [`data/reference/deal_metadata.csv`](data/reference/deal_metadata.csv): 31 rows proposed from public
  pages, each with a `source_url`, all `verified=false` until checked by hand. They cover 28.5% of the latest
  book by value (12.6% with a published expected loss). Where EL is missing the optimiser uses a flagged
  proxy (spread ÷ the median spread/EL multiple of bonds with a published EL).
- **Checks:** 205 data-quality checks on the latest run (88 critical, 59 warning, 58 info), none failing.

## Running it

Python 3.13 (3.11+ works). SEC requires a User-Agent with a contact email on every request.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env   # then set SEC_USER_AGENT="Your Name you@example.com"
```

```powershell
python -m catbond.pipeline all          # first run: ~90 EDGAR requests, about a minute
python scripts/findings.py              # the numbers above, with their queries
streamlit run app/dashboard.py          # dashboard on http://localhost:8501
pytest                                  # 115 tests, offline (fixtures from five years of filings)
```

Stages can be run one at a time (`ingest`, `load`, `enrich`, `dq`, `analytics`, `export`, `report`, `sync`,
plus `parse` for a parse-only dry run). Raw filings are cached under `data/cache/` and never downloaded
twice; the warehouse is `data/warehouse/catbond.duckdb`; generated outputs go to `output/`.

| Output | Where |
|---|---|
| Dashboard (7 pages, reads only the committed snapshot) | `app/dashboard.py`, `app/snapshot/` |
| HTML report (self-contained) | `output/report/cat_bond_book_monitor.html` |
| Tableau extracts | `output/tableau/*.csv` |
| Analytics result tables | `res_*` tables in the warehouse, `output/analytics/*.csv`, `headline.json` |
| Data-quality results | `dq_results` table, `output/dq_summary.md` |
| Optional Postgres copy | schema `catbond` at `DATABASE_URL` |

![Optimizer page](docs/img/optimizer.jpg)

## Repository layout

```
src/catbond/
  edgar/      client (rate limit, retries, cache), filing discovery
  parse/      HTML schedule state machine, N-PORT XML, reconcile
  normalize/  coupon terms, names, bond identifiers and aliases
  db/         schema.sql, views.sql, idempotent loader, Postgres sync
  quality/    data-quality checks
  enrich/     deal metadata matcher, EL proxy
  analytics/  exposure, Ian event study, scenarios, optimizer
  report/     snapshot + Tableau export, HTML report
  pipeline.py CLI
app/          Streamlit dashboard and its snapshot
data/         coverage tables, curated reference data (cache and warehouse are gitignored)
tests/        unit, fixture and dashboard smoke tests
```

## Limitations

- Quarterly marks only, and they are the fund's own fair values (Level 2 for most bonds, Level 3 for some
  impaired ones), not traded prices.
- Region and peril are the schedule's section headings: a multiperil bond covering several states moves as
  one unit in scenarios.
- Expected-loss data covers a small part of the book and is unverified; the loss simulation behind CVaR is a
  stylised dependency model, not a catastrophe model.
- One fund. Other interval funds file N-PORT too, but this pipeline handles one filer's format.

See [METHODOLOGY.md](METHODOLOGY.md) for every definition and assumption.
