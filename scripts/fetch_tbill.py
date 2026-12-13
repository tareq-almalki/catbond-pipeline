"""Fetch the 3-month Treasury bill rate (FRED series DTB3) into data/reference/tbill_3m.csv.

A network step, run by hand when newer report dates need a rate; the screener only reads the CSV.
DTB3 is the secondary-market rate on a discount basis, in percent, daily (business days). The screener
converts it to an investment (coupon-equivalent) yield, which is how coupons are quoted: see
METHODOLOGY.md §11.4. Rows before 2019 are dropped (the N-PORT data sets start in 2019 Q4).

    python scripts/fetch_tbill.py
"""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, datetime
from pathlib import Path

import requests

from catbond import config

SERIES = "DTB3"
URL = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={SERIES}"
FIRST = "2019-01-01"
OUT = config.REFERENCE_DIR / "tbill_3m.csv"
# A generic, self-describing User-Agent (FRED stalls some bare clients); the SEC contact string
# is for SEC only.
UA = "Mozilla/5.0 (compatible; catbond-pipeline/0.1; research script)"


def main() -> None:
    resp = requests.get(URL, headers={"User-Agent": UA}, timeout=60)
    resp.raise_for_status()
    rows = list(csv.reader(io.StringIO(resp.text)))
    header, body = rows[0], rows[1:]
    if header != ["observation_date", SERIES]:
        raise SystemExit(f"Unexpected FRED header {header}; check the series before writing anything.")
    kept = [(d, v) for d, v in body if d >= FIRST and v not in ("", ".")]
    with OUT.open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["observation_date", "dtb3_discount_pct"])
        w.writerows(kept)
    Path(OUT.with_suffix(".json")).write_text(
        json.dumps(
            {
                "series": SERIES,
                "title": "3-Month Treasury Bill Secondary Market Rate, Discount Basis (percent, daily)",
                "source_url": URL,
                "publisher": "Board of Governors of the Federal Reserve System (H.15), via FRED",
                "retrieved_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "first_date": kept[0][0],
                "last_date": kept[-1][0],
                "rows": len(kept),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    print(f"{OUT}: {len(kept)} rows, {kept[0][0]} → {kept[-1][0]}")


if __name__ == "__main__":
    main()
