"""Raw layer for the SEC Form N-PORT data sets (every registered fund, one zip per quarter).

* ``download_quarter`` is the only step that touches the network. It fetches ``<yyyyqN>_nport.zip``
  through the EDGAR client into ``data/cache/bulk/`` and keeps it forever, with a ``.json`` sidecar
  holding its size and SHA-256 (written only right after a complete download).
* ``load_quarter`` is offline. It checks the cached zip against its sidecar (``check_zip``), then
  streams the tables in ``RAW_TABLES`` straight out of it (nothing is unzipped to disk) into
  ``raw_<table>``: every column as text exactly as filed, empty fields as NULL, plus ``quarter`` and
  ``source_file``. A quarter is replaced in one transaction, so
  loading it again gives the same rows.
* ``load_quarters_isolated`` loads each quarter that needs it (``quarters_to_load``: not loaded yet,
  a different zip from the one loaded, or an incomplete load) in its own Python process, as staging
  does: one process per quarter kept load times flat (19–47 s for each of 24 quarters).

Each load also counts the newlines in the file it read, so the data-quality step can compare the rows
loaded with the rows in the file (``market_load_log``).
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import sys
import zipfile
from datetime import UTC, datetime
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.csv as pacsv

from catbond import config
from catbond.edgar.client import EdgarClient

log = logging.getLogger(__name__)

DATA_SETS_PAGE = "https://www.sec.gov/data-research/sec-markets-data/form-n-port-data-sets"
ZIP_URL = "https://www.sec.gov/files/dera/data/form-n-port-data-sets/{quarter}_nport.zip"
QUARTER_RE = re.compile(r"^(20\d\d)q([1-4])$")
PAGE_MAX_AGE_S = 24 * 3600

# Tables taken into the raw layer, with the columns the SEC readme lists (checked against 2026q3).
# The other 24 tables (derivatives, repo, securities lending, ...) stay in the cached zip and can be
# added here later without downloading anything again.
RAW_TABLES: dict[str, tuple[str, ...]] = {
    "SUBMISSION": (
        "ACCESSION_NUMBER", "FILING_DATE", "FILE_NUM", "SUB_TYPE", "REPORT_ENDING_PERIOD",
        "REPORT_DATE", "IS_LAST_FILING",
    ),
    "REGISTRANT": (
        "ACCESSION_NUMBER", "CIK", "REGISTRANT_NAME", "FILE_NUM", "LEI", "ADDRESS1", "ADDRESS2", "CITY",
        "STATE", "COUNTRY", "ZIP", "PHONE",
    ),
    "FUND_REPORTED_INFO": (
        "ACCESSION_NUMBER", "SERIES_NAME", "SERIES_ID", "SERIES_LEI", "TOTAL_ASSETS", "TOTAL_LIABILITIES",
        "NET_ASSETS", "ASSETS_ATTRBT_TO_MISC_SECURITY", "ASSETS_INVESTED", "BORROWING_PAY_WITHIN_1YR",
        "CTRLD_COMPANIES_PAY_WITHIN_1YR", "OTHER_AFFILIA_PAY_WITHIN_1YR", "OTHER_PAY_WITHIN_1YR",
        "BORROWING_PAY_AFTER_1YR", "CTRLD_COMPANIES_PAY_AFTER_1YR", "OTHER_AFFILIA_PAY_AFTER_1YR",
        "OTHER_PAY_AFTER_1YR", "DELAYED_DELIVERY", "STANDBY_COMMITMENT", "LIQUIDATION_PREFERENCE",
        "CASH_NOT_RPTD_IN_C_OR_D", "CREDIT_SPREAD_3MON_INVEST", "CREDIT_SPREAD_1YR_INVEST",
        "CREDIT_SPREAD_5YR_INVEST", "CREDIT_SPREAD_10YR_INVEST", "CREDIT_SPREAD_30YR_INVEST",
        "CREDIT_SPREAD_3MON_NONINVEST", "CREDIT_SPREAD_1YR_NONINVEST", "CREDIT_SPREAD_5YR_NONINVEST",
        "CREDIT_SPREAD_10YR_NONINVEST", "CREDIT_SPREAD_30YR_NONINVEST", "IS_NON_CASH_COLLATERAL",
        "NET_REALIZE_GAIN_NONDERIV_MON1", "NET_UNREALIZE_AP_NONDERIV_MON1", "NET_REALIZE_GAIN_NONDERIV_MON2",
        "NET_UNREALIZE_AP_NONDERIV_MON2", "NET_REALIZE_GAIN_NONDERIV_MON3", "NET_UNREALIZE_AP_NONDERIV_MON3",
        "SALES_FLOW_MON1", "REINVESTMENT_FLOW_MON1", "REDEMPTION_FLOW_MON1", "SALES_FLOW_MON2",
        "REINVESTMENT_FLOW_MON2", "REDEMPTION_FLOW_MON2", "SALES_FLOW_MON3", "REINVESTMENT_FLOW_MON3",
        "REDEMPTION_FLOW_MON3",
    ),
    "FUND_REPORTED_HOLDING": (
        "ACCESSION_NUMBER", "HOLDING_ID", "ISSUER_NAME", "ISSUER_LEI", "ISSUER_TITLE", "ISSUER_CUSIP",
        "BALANCE", "UNIT", "OTHER_UNIT_DESC", "CURRENCY_CODE", "CURRENCY_VALUE", "EXCHANGE_RATE",
        "PERCENTAGE", "PAYOFF_PROFILE", "ASSET_CAT", "OTHER_ASSET", "ISSUER_TYPE", "OTHER_ISSUER",
        "INVESTMENT_COUNTRY", "IS_RESTRICTED_SECURITY", "FAIR_VALUE_LEVEL", "DERIVATIVE_CAT",
    ),
    "IDENTIFIERS": (
        "HOLDING_ID", "IDENTIFIERS_ID", "IDENTIFIER_ISIN", "IDENTIFIER_TICKER", "OTHER_IDENTIFIER",
        "OTHER_IDENTIFIER_DESC",
    ),
    "DEBT_SECURITY": (
        "HOLDING_ID", "MATURITY_DATE", "COUPON_TYPE", "ANNUALIZED_RATE", "IS_DEFAULT",
        "ARE_ANY_INTEREST_PAYMENT", "IS_ANY_PORTION_INTEREST_PAID", "IS_CONVTIBLE_MANDATORY",
        "IS_CONVTIBLE_CONTINGENT",
    ),
}  # fmt: skip

LOG_DDL = """
CREATE TABLE IF NOT EXISTS market_load_log (
    quarter VARCHAR NOT NULL,
    table_name VARCHAR NOT NULL,
    source_file VARCHAR NOT NULL,
    zip_sha256 VARCHAR,
    zip_bytes BIGINT,
    rows_loaded BIGINT,
    file_rows BIGINT,
    missing_columns VARCHAR,
    loaded_at TIMESTAMP,
    PRIMARY KEY (quarter, table_name)
)
"""


class BulkFormatError(RuntimeError):
    """A data set file does not look like the documented format (an unknown column, say)."""


# ---- files ---------------------------------------------------------------------------------------
def check_quarter(quarter: str) -> str:
    q = quarter.strip().lower()
    if not QUARTER_RE.match(q):
        raise ValueError(f"Quarter must look like 2026q3, got {quarter!r}")
    return q


def zip_url(quarter: str) -> str:
    return ZIP_URL.format(quarter=check_quarter(quarter))


def zip_path(quarter: str, bulk_dir: Path | None = None) -> Path:
    return Path(bulk_dir or config.BULK_DIR) / f"{check_quarter(quarter)}_nport.zip"


def cached_quarters(bulk_dir: Path | None = None) -> list[str]:
    """Quarters whose zip is already in the cache, oldest first."""
    found = []
    for p in Path(bulk_dir or config.BULK_DIR).glob("*_nport.zip"):
        q = p.name.removesuffix("_nport.zip")
        if QUARTER_RE.match(q):
            found.append(q)
    return sorted(found)


def available_quarters(client: EdgarClient, bulk_dir: Path | None = None) -> list[str]:
    """Quarters listed on the SEC data sets page (the page is cached for a day)."""
    page = Path(bulk_dir or config.BULK_DIR) / "data_sets_page.html"
    html = client.get_cached(DATA_SETS_PAGE, page, max_age_s=PAGE_MAX_AGE_S).decode("utf-8", "replace")
    return sorted(set(re.findall(r"(20\d\dq[1-4])_nport\.zip", html)))


def sha256_file(path: Path, chunk: int = 1 << 22) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            h.update(block)
    return h.hexdigest()


def sidecar_path(path: Path) -> Path:
    return path.with_name(path.name + ".json")


def write_sidecar(path: Path, url: str | None = None) -> dict:
    """Record a freshly downloaded zip's size and SHA-256 in its ``.json`` sidecar.

    Only ``download_quarter`` calls this, right after a complete download. Nothing else writes a
    sidecar, so a zip damaged later can never be recorded as the reference.
    """
    meta = {
        "file": path.name,
        "url": url,
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "hashed_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    sidecar_path(path).write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def check_zip(path: Path) -> dict:
    """The sidecar of a cached zip, after checking the file's size and SHA-256 against it.

    Raises ``BulkFormatError`` when there is no sidecar or the file no longer matches it. Never writes
    or rewrites the sidecar.
    """
    sidecar = sidecar_path(path)
    if not sidecar.is_file():
        raise BulkFormatError(
            f"{path.name} has no .json sidecar from its download, so it cannot be checked. Copy the "
            f"sidecar from a copy that passed market-verify, or move this zip aside and run "
            f"market-download for its quarter."
        )
    meta = json.loads(sidecar.read_text(encoding="utf-8"))
    size = path.stat().st_size
    if size != meta.get("bytes"):
        raise BulkFormatError(
            f"{path.name} is {size:,} bytes but {meta.get('bytes')} were recorded at download "
            f"(truncated or replaced?). Restore it from a copy that passes market-verify."
        )
    sha = sha256_file(path)
    if sha != meta.get("sha256"):
        raise BulkFormatError(
            f"{path.name}: sha256 {sha[:16]}… does not match {str(meta.get('sha256'))[:16]}… recorded at "
            f"download. Restore it from a copy that passes market-verify."
        )
    return meta


def verify_cache(bulk_dir: Path | None = None) -> list[tuple[str, bool, str]]:
    """Re-hash every cached zip against the size and SHA-256 recorded when it was downloaded.

    Meant for after the folder is copied somewhere else (an external drive, another machine). Also
    reports leftover ``.part`` files and writes ``SHA256SUMS`` (the recorded hashes, in the usual
    ``<sha256>  <file>`` format) so the copy can be checked with other tools too.
    """
    d = Path(bulk_dir or config.BULK_DIR)
    results: list[tuple[str, bool, str]] = []
    sums: list[str] = []
    for q in cached_quarters(d):
        p = zip_path(q, d)
        sidecar = sidecar_path(p)
        if not sidecar.is_file():
            results.append((p.name, False, "no .json sidecar, so nothing to compare against"))
            continue
        meta = json.loads(sidecar.read_text(encoding="utf-8"))
        size = p.stat().st_size
        if size != meta["bytes"]:
            results.append((p.name, False, f"size {size:,} bytes, recorded {meta['bytes']:,}"))
            continue
        sha = sha256_file(p)
        ok = sha == meta["sha256"]
        detail = (
            f"{size:,} bytes, sha256 matches"
            if ok
            else f"sha256 {sha[:16]}…, recorded {meta['sha256'][:16]}…"
        )
        results.append((p.name, ok, detail))
        sums.append(f"{meta['sha256']}  {p.name}")
    for part in sorted(d.glob("*.part")):
        results.append((part.name, False, "unfinished download; rerun market-download to resume it"))
    if sums:
        (d / "SHA256SUMS").write_text("\n".join(sums) + "\n", encoding="utf-8")
    return results


def download_quarter(client: EdgarClient, quarter: str, bulk_dir: Path | None = None) -> dict:
    """Fetch one quarter's zip into the cache unless it is already there. Returns its sidecar.

    A fresh download gets a new sidecar. A zip already cached is checked against its sidecar instead
    (``check_zip``), and a mismatch or a missing sidecar raises ``BulkFormatError``.
    """
    path = zip_path(quarter, bulk_dir)
    url = zip_url(quarter)
    fetched = client.download_file(url, path)
    meta = write_sidecar(path, url) if fetched else check_zip(path)
    log.info(
        "%s %s (%s bytes, sha256 %s)",
        "Downloaded" if fetched else "Cached",
        path.name,
        f"{meta['bytes']:,}",
        meta["sha256"][:12],
    )
    return meta


# ---- raw load ------------------------------------------------------------------------------------
class _CountingReader(io.RawIOBase):
    """Pass bytes through while counting newlines, so rows can be checked against the file."""

    def __init__(self, raw) -> None:
        self._raw = raw
        self.newlines = 0
        self.bytes = 0
        self.last = b""

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        data = self._raw.read(len(buffer))
        n = len(data)
        buffer[:n] = data
        if n:
            self.newlines += data.count(b"\n")
            self.bytes += n
            self.last = data[-1:]
        return n

    def data_rows(self) -> int:
        """Lines after the header (a last line without a trailing newline still counts)."""
        lines = self.newlines + (1 if self.bytes and self.last != b"\n" else 0)
        return max(lines - 1, 0)


def raw_table(table: str) -> str:
    return f"raw_{table.lower()}"


def ensure_raw_schema(con: duckdb.DuckDBPyConnection) -> None:
    for table, cols in RAW_TABLES.items():
        col_sql = ", ".join(f"{c.lower()} VARCHAR" for c in cols)
        con.execute(
            f"CREATE TABLE IF NOT EXISTS {raw_table(table)} "
            f"(quarter VARCHAR NOT NULL, source_file VARCHAR NOT NULL, {col_sql})"
        )
    con.execute(LOG_DDL)


def _open_tsv(stream, columns_hint: tuple[str, ...]) -> pa.RecordBatchReader:
    # Tab-separated, UTF-8, no quoting: a quote character is data. Every column is read as text.
    return pacsv.open_csv(
        stream,
        read_options=pacsv.ReadOptions(block_size=16 << 20, use_threads=True),
        parse_options=pacsv.ParseOptions(
            delimiter="\t", quote_char=False, double_quote=False, escape_char=False
        ),
        convert_options=pacsv.ConvertOptions(
            column_types=dict.fromkeys(columns_hint, pa.string()),
            strings_can_be_null=True,
            null_values=[""],
        ),
    )


def _load_table(
    con: duckdb.DuckDBPyConnection, zf: zipfile.ZipFile, quarter: str, zip_name: str, table: str
) -> tuple[int, int, list[str]]:
    expected = RAW_TABLES[table]
    member = f"{table}.tsv"
    if member not in zf.namelist():
        raise BulkFormatError(f"{zip_name}: {member} is missing")
    with zf.open(member) as raw:
        counter = _CountingReader(raw)
        reader = _open_tsv(io.BufferedReader(counter, buffer_size=1 << 20), expected)
        names = reader.schema.names
        unknown = [c for c in names if c not in expected]
        if unknown:
            raise BulkFormatError(
                f"{zip_name}/{member}: columns not in the documented layout: {unknown}. "
                f"Header: {names}. Add them to RAW_TABLES (and the raw table) once checked."
            )
        missing = [c for c in expected if c not in names]
        cols = ", ".join(c.lower() for c in names)
        con.register("_nport_src", reader)
        try:
            con.execute(
                f"INSERT INTO {raw_table(table)} (quarter, source_file, {cols}) "
                f"SELECT ?, ?, {', '.join(names)} FROM _nport_src",
                [quarter, f"{zip_name}/{member}"],
            )
        finally:
            con.unregister("_nport_src")
    loaded = con.execute(f"SELECT COUNT(*) FROM {raw_table(table)} WHERE quarter = ?", [quarter]).fetchone()[
        0
    ]
    return loaded, counter.data_rows(), missing


def load_quarter(
    con: duckdb.DuckDBPyConnection, quarter: str, bulk_dir: Path | None = None, path: Path | None = None
) -> dict[str, int]:
    """Replace one quarter's rows in every raw table from its cached zip. Never downloads."""
    quarter = check_quarter(quarter)
    path = Path(path or zip_path(quarter, bulk_dir))
    if not path.is_file():
        raise FileNotFoundError(
            f"{path} is not cached. Download it first: python -m catbond.pipeline market-download "
            f"--quarter {quarter}"
        )
    meta = check_zip(path)  # size and SHA-256 against the download record; never rewrites it
    ensure_raw_schema(con)
    counts: dict[str, int] = {}
    with zipfile.ZipFile(path) as zf:
        con.begin()
        try:
            for table in RAW_TABLES:
                con.execute(f"DELETE FROM {raw_table(table)} WHERE quarter = ?", [quarter])
                loaded, file_rows, missing = _load_table(con, zf, quarter, path.name, table)
                if missing:
                    log.warning(
                        "%s %s: columns absent from the file (loaded as NULL): %s", quarter, table, missing
                    )
                con.execute(
                    "INSERT OR REPLACE INTO market_load_log VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        quarter,
                        table,
                        f"{path.name}/{table}.tsv",
                        meta["sha256"],
                        meta["bytes"],
                        loaded,
                        file_rows,
                        ",".join(missing) or None,
                        datetime.now(UTC).replace(tzinfo=None),
                    ],
                )
                counts[table] = loaded
                log.info("%s %-22s %12s rows (file %s)", quarter, table, f"{loaded:,}", f"{file_rows:,}")
            con.commit()
        except Exception:
            con.rollback()
            raise
    return counts


def quarters_to_load(
    con: duckdb.DuckDBPyConnection, quarters: list[str], bulk_dir: Path | None = None
) -> list[str]:
    """Those of ``quarters`` that are not loaded, were loaded from a different zip (SHA-256 in the
    download sidecar against the one logged at load), or whose last load did not cover every table or
    every row of the file."""
    ensure_raw_schema(con)
    logged = {
        q: (sha, ok)
        for q, sha, ok in con.execute(
            """
            SELECT quarter, MIN(zip_sha256),
                   COUNT(DISTINCT table_name) = ? AND COUNT(DISTINCT zip_sha256) = 1
                   AND BOOL_AND(rows_loaded = file_rows)
            FROM market_load_log GROUP BY quarter
            """,
            [len(RAW_TABLES)],
        ).fetchall()
    }
    todo = []
    for q in quarters:
        sidecar = sidecar_path(zip_path(q, bulk_dir))
        recorded = None
        if sidecar.is_file():
            recorded = json.loads(sidecar.read_text(encoding="utf-8")).get("sha256")
        sha, ok = logged.get(q, (None, False))
        if not ok or recorded is None or sha != recorded:
            todo.append(q)
    return todo


def load_quarters_isolated(
    quarters: list[str],
    db_path: Path | str | None = None,
    bulk_dir: Path | None = None,
    full: bool = False,
) -> list[str]:
    """Load each quarter that needs it (all of ``quarters`` with ``full``) in a fresh Python process.
    Returns the quarters loaded. A failed quarter stops the run; its earlier rows stay as they were,
    since each load is one transaction."""
    db_path = Path(db_path or config.MARKET_WAREHOUSE_PATH)
    if full:
        todo = list(quarters)
    else:
        with connect(db_path) as con:
            todo = quarters_to_load(con, quarters, bulk_dir)
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parents[2])  # so the child imports this same catbond package
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH")) if p)
    for quarter in todo:
        cmd = [sys.executable, "-m", "catbond.market.ingest", "--db", str(db_path), "--quarter", quarter]
        if bulk_dir:
            cmd += ["--bulk-dir", str(bulk_dir)]
        result = subprocess.run(cmd, env=env, check=False)
        if result.returncode:
            raise RuntimeError(f"Loading {quarter} failed (exit {result.returncode})")
    return todo


def connect(path: Path | str | None = None, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    path = Path(path or config.MARKET_WAREHOUSE_PATH)
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path), read_only=read_only)
    con.execute("SET enable_progress_bar = false")
    return con


def _main(argv: list[str] | None = None) -> int:
    """Child-process entry for ``load_quarters_isolated``: load one quarter, then exit."""
    parser = argparse.ArgumentParser(prog="catbond.market.ingest")
    parser.add_argument("--db", required=True)
    parser.add_argument("--quarter", required=True)
    parser.add_argument("--bulk-dir")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    bulk_dir = Path(args.bulk_dir) if args.bulk_dir else None
    with connect(args.db) as con:
        counts = load_quarter(con, args.quarter, bulk_dir=bulk_dir)
    print(args.quarter, ", ".join(f"{t} {n:,}" for t, n in counts.items()))
    return 0


if __name__ == "__main__":
    sys.exit(_main())
