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
  exponential backoff (1 s, 2 s, 4 s, ...; 5 retries).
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
