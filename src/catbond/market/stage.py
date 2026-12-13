"""Staging layer: typed, keyed tables built from the raw quarters (``stage_macros.sql``,
``stage_filings.sql``).

* Per quarter, built once and kept: ``stg_identifier`` (one row per holding) and ``stg_holding_all``
  (every holding of every filing, typed). A quarter is (re)built when its raw rows were loaded after it
  was last staged, or when the staging SQL has changed (then every quarter is rebuilt).
* Rebuilt from all quarters on every run (seconds; the filing table is small): ``stg_filing`` (each
  NPORT-P / NPORT-P/A with its status: current, superseded or resubmitted), ``stg_same_day_overlap``,
  ``stg_fund``, and the view ``stg_holding`` (holdings of current filings).

Staging one quarter at a time keeps each join to one quarter's rows; joining every quarter at once took
8 minutes for 4 quarters against about 20 seconds for one. ``build_staging_isolated`` (what the CLI uses)
also gives each quarter its own process, which keeps the time per quarter flat.
"""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from importlib import resources
from pathlib import Path

import duckdb

from catbond import config
from catbond.market import ingest

log = logging.getLogger(__name__)

SQL_FILES = ("stage_macros.sql", "stage_filings.sql")
PER_QUARTER = (("stg_identifier", "stg_identifier_q"), ("stg_holding_all", "stg_holding_q"))
STAGING_TABLES = ("stg_filing", "stg_same_day_overlap", "stg_identifier", "stg_holding", "stg_fund")

LOG_DDL = """
CREATE TABLE IF NOT EXISTS market_stage_log (
    quarter VARCHAR PRIMARY KEY,
    raw_loaded_at TIMESTAMP,
    stage_sql_sha256 VARCHAR,
    holdings BIGINT,
    seconds DOUBLE,
    staged_at TIMESTAMP
)
"""


def statements(sql: str) -> list[str]:
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def _sql(name: str) -> str:
    return resources.files("catbond.market").joinpath(name).read_text(encoding="utf-8")


def sql_hash() -> str:
    return hashlib.sha256("\n".join(_sql(f) for f in SQL_FILES).encode("utf-8")).hexdigest()


def _object_type(con: duckdb.DuckDBPyConnection, name: str) -> str | None:
    row = con.execute(
        "SELECT table_type FROM information_schema.tables WHERE table_schema = 'main' AND table_name = ?",
        [name],
    ).fetchone()
    return row[0] if row else None


def _drop(con: duckdb.DuckDBPyConnection, name: str) -> None:
    kind = _object_type(con, name)
    if kind == "VIEW":
        con.execute(f"DROP VIEW {name}")
    elif kind:
        con.execute(f"DROP TABLE {name}")


def _prepare(con: duckdb.DuckDBPyConnection, digest: str, full: bool) -> None:
    ingest.ensure_raw_schema(con)
    # DuckDB binds a table macro's tables when the macro is created, so each per-quarter macro is created
    # only once the tables it reads exist (stg_holding_q joins stg_identifier).
    deferred: dict[str, str] = {}
    for stmt in statements(_sql("stage_macros.sql")):
        macro = next((m for _, m in PER_QUARTER if f"MACRO {m}(" in stmt), None)
        if macro:
            deferred[macro] = stmt
        else:
            con.execute(stmt)
    con.execute(LOG_DDL)
    stale = con.execute(
        "SELECT COUNT(*) FROM market_stage_log WHERE stage_sql_sha256 <> ?", [digest]
    ).fetchone()[0]
    if full or stale or _object_type(con, "stg_holding") == "BASE TABLE":  # also: layout before per-quarter
        if stale:
            log.info("Staging SQL changed: rebuilding every quarter")
        for name in ("stg_holding", "stg_holding_all", "stg_identifier"):
            _drop(con, name)
        con.execute("DELETE FROM market_stage_log")
    for table, macro in PER_QUARTER:
        con.execute(deferred[macro])
        con.execute(f"CREATE TABLE IF NOT EXISTS {table} AS SELECT * FROM {macro}('') LIMIT 0")


def quarters_to_stage(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Quarters whose raw rows were loaded after they were last staged (or never staged)."""
    rows = con.execute(
        """
        SELECT l.quarter FROM (SELECT quarter, MAX(loaded_at) AS loaded_at FROM market_load_log GROUP BY 1) l
        LEFT JOIN market_stage_log s USING (quarter)
        WHERE s.raw_loaded_at IS DISTINCT FROM l.loaded_at
        ORDER BY 1
        """
    ).fetchall()
    return [q for (q,) in rows]


def stage_quarter(con: duckdb.DuckDBPyConnection, quarter: str, digest: str) -> int:
    """Replace one quarter's typed rows. No wrapping transaction (it made each quarter several times
    slower): the quarter's log row is written last, so an interrupted run leaves it marked stale and the
    next run redoes it; the DQ step fails while any loaded quarter is not staged."""
    t0 = time.time()
    con.execute("DELETE FROM market_stage_log WHERE quarter = ?", [quarter])
    for table, macro in PER_QUARTER:  # identifiers first: the holdings macro joins them
        con.execute(f"DELETE FROM {table} WHERE quarter = ?", [quarter])
        con.execute(f"INSERT INTO {table} SELECT * FROM {macro}(?)", [quarter])
    n = con.execute("SELECT COUNT(*) FROM stg_holding_all WHERE quarter = ?", [quarter]).fetchone()[0]
    loaded_at = con.execute(
        "SELECT MAX(loaded_at) FROM market_load_log WHERE quarter = ?", [quarter]
    ).fetchone()[0]
    con.execute(
        "INSERT INTO market_stage_log VALUES (?, ?, ?, ?, ?, ?)",
        [quarter, loaded_at, digest, n, time.time() - t0, datetime.now(UTC).replace(tzinfo=None)],
    )
    log.info("staged %s: %s holdings in %.0fs", quarter, f"{n:,}", time.time() - t0)
    return n


def build_staging(con: duckdb.DuckDBPyConnection, full: bool = False) -> dict[str, int]:
    """Type any new or reloaded quarter, then rebuild filing versions, funds and the holdings view.

    Everything runs in this process: fine for a quarter or two (and the tests). For many quarters use
    ``build_staging_isolated``, which gives each quarter its own process.
    """
    digest = sql_hash()
    _prepare(con, digest, full)
    try:
        for quarter in quarters_to_stage(con):
            stage_quarter(con, quarter, digest)
    except BaseException:
        _restore_after_failure(con)
        raise
    return _finish(con)


def build_staging_isolated(db_path: Path | str | None = None, full: bool = False) -> dict[str, int]:
    """Same result as ``build_staging``, but each quarter is typed in a fresh Python process.

    On Windows, staging quarter after quarter in one process got slower every time (2024q3 took 14 s
    first and 60 s fifth; a quarter computed into an in-memory table slowed too, so not the disk or the
    SQL), while the same quarters in separate processes took 11–14 s each. DuckDB lets one process write
    the file at a time, so this process closes its connection while each child runs.
    """
    db_path = Path(db_path or config.MARKET_WAREHOUSE_PATH)
    digest = sql_hash()
    with ingest.connect(db_path) as con:
        _prepare(con, digest, full)
        todo = quarters_to_stage(con)
    env = dict(os.environ)
    src = str(Path(__file__).resolve().parents[2])  # so the child imports this same catbond package
    env["PYTHONPATH"] = os.pathsep.join(p for p in (src, env.get("PYTHONPATH")) if p)
    try:
        for quarter in todo:
            cmd = [sys.executable, "-m", "catbond.market.stage", "--db", str(db_path), "--quarter", quarter]
            result = subprocess.run(cmd, env=env, check=False)
            if result.returncode:
                raise RuntimeError(
                    f"Staging {quarter} failed (exit {result.returncode}); it stays marked as not staged"
                )
    except BaseException:
        with ingest.connect(db_path) as con:
            _restore_after_failure(con)
        raise
    with ingest.connect(db_path) as con:
        return _finish(con)


def _restore_after_failure(con: duckdb.DuckDBPyConnection) -> None:
    """After a quarter failed: rebuild the filing tables and the ``stg_holding`` view (``_prepare`` may
    have dropped it) from the quarters that did stage, so ``market-dq`` can run and report the failed
    quarter as not staged. An error here is logged, not raised, so the original failure is what shows."""
    try:
        _finish(con)
    except Exception:
        log.exception("Could not rebuild the staging views after a failed quarter")


def _finish(con: duckdb.DuckDBPyConnection) -> dict[str, int]:
    # Quarters no longer in the raw layer leave the staging layer too.
    gone = [
        q
        for (q,) in con.execute(
            "SELECT quarter FROM market_stage_log WHERE quarter NOT IN (SELECT quarter FROM market_load_log)"
        ).fetchall()
    ]
    for q in gone:
        for table, _ in PER_QUARTER:
            con.execute(f"DELETE FROM {table} WHERE quarter = ?", [q])
        con.execute("DELETE FROM market_stage_log WHERE quarter = ?", [q])
    con.begin()
    try:
        for stmt in statements(_sql("stage_filings.sql")):
            con.execute(stmt)
        con.commit()
    except Exception:
        con.rollback()
        raise
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in STAGING_TABLES}
    for t, n in counts.items():
        log.info("%-22s %12s rows", t, f"{n:,}")
    return counts


def filing_status_counts(con: duckdb.DuckDBPyConnection) -> list[tuple]:
    return con.execute(
        "SELECT quarter, status, COUNT(*) FROM stg_filing GROUP BY ALL ORDER BY 1, 2"
    ).fetchall()


def _main(argv: list[str] | None = None) -> int:
    """Child-process entry for ``build_staging_isolated``: type one quarter, then exit."""
    parser = argparse.ArgumentParser(prog="catbond.market.stage")
    parser.add_argument("--db", required=True)
    parser.add_argument("--quarter", required=True)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    with ingest.connect(args.db) as con:
        stage_quarter(con, ingest.check_quarter(args.quarter), sql_hash())
    return 0


if __name__ == "__main__":
    sys.exit(_main())
