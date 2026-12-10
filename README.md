# Cat Bond Holdings Pipeline

A production-style data pipeline on real, public cat bond holdings: SEC Form N-PORT filings of the
Stone Ridge Reinsurance Risk Premium Interval Fund (Stone Ridge Trust II, CIK 1581005) → parsed and
reconciled bond-level holdings → DuckDB warehouse with data-quality checks → exposure analytics,
a Hurricane Ian event study, scenario shocks and a constrained re-optimization.

Work in progress; see [PROGRESS.md](PROGRESS.md) and [METHODOLOGY.md](METHODOLOGY.md).

## Running it

```bash
python -m venv .venv && .venv/Scripts/activate      # or: source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env                                 # then put your name + email in SEC_USER_AGENT
pytest
```
