"""Build tests/fixtures/nport_bulk_<quarter>_sample.zip: real rows from a cached SEC N-PORT data set.

Every row is copied byte for byte from the SEC file, with the original header and row order. Filings are
chosen for the cases they exercise (see FIXTURES): 2026q3 for the staging cases, 2019q4 and 2022q4 for
the oldest and a middle file format, each with Stone Ridge's report whole. The large multi-part filings
in 2026q3 are cut to their three largest holdings each, so their holdings no longer sum to net assets;
everything else is whole.

Run after `python -m catbond.pipeline market-download --quarter <quarter>`:
    python scripts/make_bulk_fixture.py [2026q3|2019q4|2022q4]
"""

from __future__ import annotations

import io
import json
import sys
import zipfile
from collections import defaultdict
from pathlib import Path

from catbond.market import ingest

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "tests" / "fixtures"
TRUNCATE_TO = 3

# accession -> why it is in the fixture
FILINGS_2026Q3 = {
    "0001193125-26-407010": "Stone Ridge Reinsurance Risk Premium Interval Fund, 2026-07-31: "
    "the v1 answer key (318 holdings, no series ID, so keyed by CIK)",
    "0001193125-26-325736": "Solana ETF 2026-05-31 original, superseded by the amendment below",
    "0001193125-26-379645": "Solana ETF 2026-05-31 NPORT-P/A, filed a month later",
    "0000894240-26-000032": "Monetta Fund 2026-06-30 original, corrected the same day (values differ)",
    "0000894240-26-000041": "Monetta Fund 2026-06-30 same-day NPORT-P/A",
    "0000894189-26-024871": "Founder-Led 2x Daily ETF 2026-06-30, submitted twice the same day",
    "0000894189-26-024884": "Founder-Led 2x Daily ETF 2026-06-30, the identical second submission",
    "0001193125-26-322881": "Stone Ridge Alternative Lending Risk Premium Fund 2026-05-31 part 1 (truncated)",
    "0001193125-26-322938": "same part 1 submitted again (truncated)",
    "0001193125-26-322988": "part 2 of the same report, disjoint holdings (truncated)",
}
TRUNCATED_2026Q3 = {"0001193125-26-322881", "0001193125-26-322938", "0001193125-26-322988"}
FILINGS_2019Q4 = {
    "0001145549-19-054218": "Stone Ridge Reinsurance Risk Premium Interval Fund, 2019-10-31: the oldest "
    "quarterly file (224 holdings), screener recall 100 of 112",
}
FILINGS_2022Q4 = {
    "0001145549-22-080383": "Stone Ridge Reinsurance Risk Premium Interval Fund, 2022-10-31: the first "
    "report after Hurricane Ian (162 holdings), screener recall 79 of 85",
}
FIXTURES = {
    "2026q3": (FILINGS_2026Q3, TRUNCATED_2026Q3),
    "2019q4": (FILINGS_2019Q4, set()),
    "2022q4": (FILINGS_2022Q4, set()),
}
ACCESSION_TABLES = ("SUBMISSION", "REGISTRANT", "FUND_REPORTED_INFO")
HOLDING_TABLES = ("IDENTIFIERS", "DEBT_SECURITY")


def _lines(zf: zipfile.ZipFile, member: str):
    with zf.open(member) as raw:
        yield from io.TextIOWrapper(raw, encoding="utf-8", newline="")


def main(quarter: str = "2026q3") -> None:
    FILINGS, TRUNCATED = FIXTURES[quarter]
    FIXTURE = FIXTURE_DIR / f"nport_bulk_{quarter}_sample.zip"
    src = ingest.zip_path(quarter)
    out: dict[str, list[str]] = {}
    with zipfile.ZipFile(src) as zf:
        for table in ACCESSION_TABLES:
            lines = _lines(zf, f"{table}.tsv")
            header = next(lines)
            out[table] = [header] + [ln for ln in lines if ln.split("\t", 1)[0] in FILINGS]

        lines = _lines(zf, "FUND_REPORTED_HOLDING.tsv")
        header = next(lines)
        cols = header.rstrip("\n").split("\t")
        value_ix = cols.index("CURRENCY_VALUE")
        by_acc: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for i, ln in enumerate(lines):
            acc = ln.split("\t", 1)[0]
            if acc in FILINGS:
                by_acc[acc].append((i, ln))
        kept: list[tuple[int, str]] = []
        for acc, rows in by_acc.items():
            if acc in TRUNCATED:
                rows = sorted(rows, key=lambda r: -float(r[1].split("\t")[value_ix] or 0))[:TRUNCATE_TO]
            kept.extend(rows)
        kept.sort()  # back to file order
        out["FUND_REPORTED_HOLDING"] = [header] + [ln for _, ln in kept]
        holding_ids = {ln.split("\t", 2)[1] for _, ln in kept}

        for table in HOLDING_TABLES:
            lines = _lines(zf, f"{table}.tsv")
            header = next(lines)
            out[table] = [header] + [ln for ln in lines if ln.split("\t", 1)[0] in holding_ids]
        metadata = zf.read("nport_metadata.json")

    FIXTURE.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(FIXTURE, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("nport_metadata.json", metadata)
        for table in ingest.RAW_TABLES:
            zf.writestr(f"{table}.tsv", "".join(out[table]).encode("utf-8"))
    meta = ingest.check_zip(src)
    FIXTURE.with_suffix(".json").write_text(
        json.dumps(
            {
                "source": ingest.zip_url(quarter),
                "source_sha256": meta["sha256"],
                "filings": FILINGS,
                "truncated_to_largest_holdings": {"accessions": sorted(TRUNCATED), "keep": TRUNCATE_TO},
                "rows": {t: len(v) - 1 for t, v in out.items()},
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    print(f"{FIXTURE} ({FIXTURE.stat().st_size:,} bytes)")
    for t, v in out.items():
        print(f"  {t:22s} {len(v) - 1:6d} rows")


if __name__ == "__main__":
    main(*sys.argv[1:2])
