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
