"""Offline tests for the market raw and staging layers, on real rows from the SEC 2026q3 data set.

The fixture (tests/fixtures/nport_bulk_2026q3_sample.zip, built by scripts/make_bulk_fixture.py) holds ten
real filings chosen for the cases staging must handle; its .json lists them.
"""

from __future__ import annotations

import json
import shutil
import zipfile
from datetime import date
from pathlib import Path

import pytest

from catbond.market import checks, ingest, stage

FIXTURE = Path(__file__).parent / "fixtures" / "nport_bulk_2026q3_sample.zip"
QUARTER = "2026q3"
SR_ACC = "0001193125-26-407010"


@pytest.fixture
def bulk_dir(tmp_path) -> Path:
    d = tmp_path / "bulk"
    d.mkdir()
    shutil.copy(FIXTURE, d / f"{QUARTER}_nport.zip")
    ingest.write_sidecar(d / f"{QUARTER}_nport.zip", ingest.zip_url(QUARTER))  # as market-download does
    return d


@pytest.fixture
def con(tmp_path):
    c = ingest.connect(tmp_path / "market.duckdb")
    yield c
    c.close()


@pytest.fixture
def staged(con, bulk_dir):
    ingest.load_quarter(con, QUARTER, bulk_dir=bulk_dir)
    stage.build_staging(con)
    return con


def _expected_rows() -> dict[str, int]:
    return json.loads(FIXTURE.with_suffix(".json").read_text(encoding="utf-8"))["rows"]


def _rewrite(src: Path, dst: Path, table: str, edit) -> None:
    """Copy a zip, passing one table's lines through ``edit(list[str]) -> list[str]``.

    The copy gets its own sidecar, as if it had been downloaded like that."""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item)
            if item.filename == f"{table}.tsv":
                lines = data.decode("utf-8").splitlines(keepends=True)
                data = "".join(edit(lines)).encode("utf-8")
            zout.writestr(item, data)
    ingest.write_sidecar(dst)


# ---- raw -----------------------------------------------------------------------------------------
def test_quarter_names():
    assert ingest.check_quarter("2026Q3") == "2026q3"
    assert ingest.zip_url("2019q4").endswith("/form-n-port-data-sets/2019q4_nport.zip")
    with pytest.raises(ValueError):
        ingest.check_quarter("2026-09")


def test_load_matches_file_rows(con, bulk_dir):
    counts = ingest.load_quarter(con, QUARTER, bulk_dir=bulk_dir)
    assert counts == _expected_rows()
    log = con.execute(
        "SELECT table_name, rows_loaded, file_rows, missing_columns FROM market_load_log"
    ).fetchall()
    assert all(loaded == file_rows for _, loaded, file_rows, _ in log)
    assert all(missing is None for *_, missing in log)


def test_load_twice_gives_identical_rows(con, bulk_dir):
    first = ingest.load_quarter(con, QUARTER, bulk_dir=bulk_dir)
    second = ingest.load_quarter(con, QUARTER, bulk_dir=bulk_dir)
    assert first == second
    assert (
        con.execute("SELECT COUNT(*) FROM raw_fund_reported_holding").fetchone()[0]
        == first["FUND_REPORTED_HOLDING"]
    )


def test_raw_keeps_text_as_filed(con, bulk_dir):
    ingest.load_quarter(con, QUARTER, bulk_dir=bulk_dir)
    row = con.execute(
        "SELECT filing_date, report_date, quarter, source_file FROM raw_submission "
        "WHERE accession_number = ?",
        [SR_ACC],
    ).fetchone()
    assert row == ("29-SEP-2026", "31-JUL-2026", QUARTER, f"{QUARTER}_nport.zip/SUBMISSION.tsv")


def test_sidecar_records_hash(bulk_dir):
    meta = ingest.check_zip(bulk_dir / f"{QUARTER}_nport.zip")
    assert meta["bytes"] == FIXTURE.stat().st_size
    assert len(meta["sha256"]) == 64
    assert (bulk_dir / f"{QUARTER}_nport.zip.json").is_file()


def test_truncated_zip_fails_to_load_and_fails_verify(con, bulk_dir):
    path = bulk_dir / f"{QUARTER}_nport.zip"
    sidecar = ingest.sidecar_path(path)
    recorded = sidecar.read_text(encoding="utf-8")
    path.write_bytes(path.read_bytes()[:-1000])  # a copy cut short
    with pytest.raises(ingest.BulkFormatError, match="recorded at download"):
        ingest.load_quarter(con, QUARTER, bulk_dir=bulk_dir)
    assert sidecar.read_text(encoding="utf-8") == recorded  # the load did not rewrite the record
    assert [(n, ok) for n, ok, _ in ingest.verify_cache(bulk_dir)] == [(path.name, False)]


def test_same_size_corruption_fails_to_load(con, bulk_dir):
    path = bulk_dir / f"{QUARTER}_nport.zip"
    data = bytearray(path.read_bytes())
    data[100] ^= 0xFF
    path.write_bytes(bytes(data))
    with pytest.raises(ingest.BulkFormatError, match="sha256"):
        ingest.load_quarter(con, QUARTER, bulk_dir=bulk_dir)


def test_zip_without_sidecar_is_not_trusted(con, bulk_dir):
    path = bulk_dir / f"{QUARTER}_nport.zip"
    ingest.sidecar_path(path).unlink()
    with pytest.raises(ingest.BulkFormatError, match=r"no \.json sidecar"):
        ingest.load_quarter(con, QUARTER, bulk_dir=bulk_dir)
    assert not ingest.sidecar_path(path).exists()
    assert [(n, ok) for n, ok, _ in ingest.verify_cache(bulk_dir)] == [(path.name, False)]


def test_unknown_column_fails_and_rolls_back(con, bulk_dir, tmp_path):
    bad = tmp_path / "bad.zip"
    _rewrite(
        bulk_dir / f"{QUARTER}_nport.zip",
        bad,
        "REGISTRANT",
        lambda lines: [
            ln.rstrip("\n") + ("\tNEW_FIELD\n" if i == 0 else "\tx\n") for i, ln in enumerate(lines)
        ],
    )
    with pytest.raises(ingest.BulkFormatError, match="NEW_FIELD"):
        ingest.load_quarter(con, QUARTER, path=bad)
    assert con.execute("SELECT COUNT(*) FROM raw_submission").fetchone()[0] == 0


def test_missing_column_loads_as_null(con, bulk_dir, tmp_path):
    def drop_file_num(lines):
        return [
            "\t".join(f for j, f in enumerate(ln.rstrip("\n").split("\t")) if j != 2) + "\n" for ln in lines
        ]

    thin = tmp_path / "thin.zip"
    _rewrite(bulk_dir / f"{QUARTER}_nport.zip", thin, "SUBMISSION", drop_file_num)
    ingest.load_quarter(con, QUARTER, path=thin)
    missing = con.execute(
        "SELECT missing_columns FROM market_load_log WHERE table_name = 'SUBMISSION'"
    ).fetchone()[0]
    assert missing == "FILE_NUM"
    assert con.execute("SELECT COUNT(file_num), COUNT(sub_type) FROM raw_submission").fetchone() == (0, 10)


def test_load_needs_a_cached_zip(con, tmp_path):
    with pytest.raises(FileNotFoundError, match="market-download"):
        ingest.load_quarter(con, "2019q4", bulk_dir=tmp_path)


def test_download_quarter_uses_the_client_and_writes_sidecar(tmp_path):
    class FakeClient:
        def __init__(self):
            self.urls = []

        def download_file(self, url, path):
            self.urls.append(url)
            if path.is_file():
                return False
            path.write_bytes(FIXTURE.read_bytes())
            return True

    client = FakeClient()
    meta = ingest.download_quarter(client, QUARTER, bulk_dir=tmp_path)  # type: ignore[arg-type]
    again = ingest.download_quarter(client, QUARTER, bulk_dir=tmp_path)  # type: ignore[arg-type]
    assert meta == again and meta["url"] == ingest.zip_url(QUARTER)
    assert ingest.cached_quarters(tmp_path) == [QUARTER]
    assert client.urls == [ingest.zip_url(QUARTER)] * 2
    # A cached zip damaged after its download is refused, and its record is left alone.
    path = ingest.zip_path(QUARTER, tmp_path)
    recorded = ingest.sidecar_path(path).read_text(encoding="utf-8")
    path.write_bytes(path.read_bytes()[:-10])
    with pytest.raises(ingest.BulkFormatError):
        ingest.download_quarter(client, QUARTER, bulk_dir=tmp_path)  # type: ignore[arg-type]
    assert ingest.sidecar_path(path).read_text(encoding="utf-8") == recorded


def test_verify_cache_after_a_copy(bulk_dir, tmp_path):
    drive = tmp_path / "drive" / "bulk"
    shutil.copytree(bulk_dir, drive)
    assert [(name, ok) for name, ok, _ in ingest.verify_cache(drive)] == [(f"{QUARTER}_nport.zip", True)]
    sums = (drive / "SHA256SUMS").read_text(encoding="utf-8").split()
    assert sums[1] == f"{QUARTER}_nport.zip" and len(sums[0]) == 64


def test_verify_cache_catches_a_bad_copy(bulk_dir):
    path = bulk_dir / f"{QUARTER}_nport.zip"
    data = bytearray(path.read_bytes())
    data[100] ^= 0xFF  # same size, one byte changed
    path.write_bytes(bytes(data))
    (bulk_dir / "2019q4_nport.zip.part").write_bytes(b"partial")
    results = {name: ok for name, ok, _ in ingest.verify_cache(bulk_dir)}
    assert results == {f"{QUARTER}_nport.zip": False, "2019q4_nport.zip.part": False}


def test_bulk_dir_and_market_db_follow_settings(monkeypatch, tmp_path):
    import importlib

    from catbond import config

    monkeypatch.setenv("CATBOND_BULK_DIR", str(tmp_path / "drive" / "bulk"))
    monkeypatch.setenv("CATBOND_MARKET_DB", str(tmp_path / "drive" / "market.duckdb"))
    try:
        importlib.reload(config)
        bulk, market_db = config.BULK_DIR, config.MARKET_WAREHOUSE_PATH
        assert bulk == tmp_path / "drive" / "bulk"
        assert market_db == tmp_path / "drive" / "market.duckdb"
        assert ingest.zip_path(QUARTER) == tmp_path / "drive" / "bulk" / f"{QUARTER}_nport.zip"
    finally:
        monkeypatch.undo()
        importlib.reload(config)


# ---- staging -------------------------------------------------------------------------------------
def _status(con) -> dict[str, tuple]:
    rows = con.execute("SELECT accession, status, n_parts FROM stg_filing").fetchall()
    return {a: (s, n) for a, s, n in rows}


def test_filing_versions(staged):
    st = _status(staged)
    # Amendment filed a month later replaces the original.
    assert st["0001193125-26-325736"][0] == "superseded"
    assert st["0001193125-26-379645"] == ("current", 1)
    # Same-day correction with different values: the later accession wins, not both.
    assert st["0000894240-26-000032"][0] == "resubmitted"
    assert st["0000894240-26-000041"] == ("current", 1)
    # Identical same-day submission.
    assert st["0000894189-26-024871"][0] == "resubmitted"
    assert st["0000894189-26-024884"] == ("current", 1)
    # Two-part report, part 1 submitted twice: one copy of part 1 plus part 2.
    assert st["0001193125-26-322881"][0] == "resubmitted"
    assert st["0001193125-26-322938"] == ("current", 2)
    assert st["0001193125-26-322988"] == ("current", 2)
    assert st[SR_ACC] == ("current", 1)


def test_stone_ridge_staged(staged):
    f = staged.execute(
        "SELECT fund_key, series_id, cik, filing_date, report_date, net_assets_usd FROM stg_filing "
        "WHERE accession = ?",
        [SR_ACC],
    ).fetchone()
    assert f == ("CIK1581005", None, "1581005", date(2026, 9, 29), date(2026, 7, 31), 1581182444.5)
    n, total, n_cusip, n_isin = staged.execute(
        "SELECT COUNT(*), SUM(value_usd), COUNT(cusip), COUNT(isin) FROM stg_holding WHERE accession = ?",
        [SR_ACC],
    ).fetchone()
    assert n == 318  # identifiers collapsed: one row per holding
    assert round(total) == 1_586_676_712  # equals v1's XML parse of the same filing
    assert (n_cusip, n_isin) == (258, 279)


def test_holding_fields_typed(staged):
    row = staged.execute(
        "SELECT issuer_name, cusip, isin, balance, unit, value_usd, maturity_date, coupon_type, "
        "annualized_rate_pct, is_restricted, fair_value_level, round(price_pct, 2) "
        "FROM stg_holding WHERE accession = ? AND issuer_title = 'Veraison Re 2025-1 Class B'",
        [SR_ACC],
    ).fetchone()
    assert row == (
        "Veraison Re Ltd.",
        "92335TAE9",
        "US92335TAE91",
        852000.0,
        "PA",
        860605.2,
        date(2028, 3, 8),
        "Floating",
        9.97,
        True,
        "2",
        101.01,
    )


def test_placeholder_cusip_is_null(staged):
    raw = staged.execute(
        "SELECT COUNT(*) FROM raw_fund_reported_holding "
        "WHERE accession_number = ? AND issuer_cusip = '000000000'",
        [SR_ACC],
    ).fetchone()[0]
    assert raw > 0
    assert (
        staged.execute(
            "SELECT cusip FROM stg_holding WHERE accession = ? "
            "AND issuer_name = 'Yorkville (Artex Segregated Account Company)'",
            [SR_ACC],
        ).fetchone()[0]
        is None
    )


def test_only_current_holdings_are_staged(staged):
    accs = {a for (a,) in staged.execute("SELECT DISTINCT accession FROM stg_holding").fetchall()}
    current = {
        a for (a,) in staged.execute("SELECT accession FROM stg_filing WHERE status = 'current'").fetchall()
    }
    assert accs <= current
    assert "0000894240-26-000032" not in accs


def test_staging_is_idempotent(staged):
    assert stage.quarters_to_stage(staged) == []  # nothing new since the fixture's build
    first_run = staged.execute("SELECT staged_at FROM market_stage_log").fetchall()
    again = stage.build_staging(staged)
    assert again == stage.build_staging(staged)
    assert staged.execute("SELECT staged_at FROM market_stage_log").fetchall() == first_run  # not re-typed
    assert again["stg_holding"] == 318 + 4 + 58 + 2 + 6  # SR + Solana /A + Monetta /A + Founder + 2 parts


def test_reloading_a_quarter_restages_it(staged, bulk_dir):
    before = stage.build_staging(staged)
    ingest.load_quarter(staged, QUARTER, bulk_dir=bulk_dir)
    assert stage.quarters_to_stage(staged) == [QUARTER]
    assert stage.build_staging(staged) == before
    assert stage.quarters_to_stage(staged) == []


def test_changed_staging_sql_rebuilds_every_quarter(staged):
    before = stage.build_staging(staged)
    staged.execute("UPDATE market_stage_log SET stage_sql_sha256 = 'older'")
    assert stage.build_staging(staged) == before
    assert staged.execute("SELECT DISTINCT stage_sql_sha256 FROM market_stage_log").fetchall() == [
        (stage.sql_hash(),)
    ]


def _copy_filing(lines: list[str], new_acc: str, keep: int | None = None, id_offset: int = 0) -> list[str]:
    """Append a copy of Stone Ridge's rows under ``new_acc`` (its first ``keep`` rows only, if given).

    ``id_offset`` shifts the holding IDs so they stay unique within the quarter."""
    rows = [ln for ln in lines[1:] if ln.startswith(SR_ACC + "\t")][:keep]
    copies = []
    for ln in rows:
        fields = ln.rstrip("\n").split("\t")
        fields[0] = new_acc
        if id_offset:
            fields[1] = str(int(fields[1]) + id_offset)
        copies.append("\t".join(fields) + "\n")
    if lines[-1] and not lines[-1].endswith("\n"):
        lines = [*lines[:-1], lines[-1] + "\n"]
    return lines + copies


def _zip_with_copy(bulk_dir: Path, dst: Path, new_acc: str, keep: int | None) -> Path:
    """The fixture plus a same-day filing ``new_acc`` for Stone Ridge's report."""
    src = bulk_dir / f"{QUARTER}_nport.zip"
    step = dst.with_name("step.zip")
    for table in ("SUBMISSION", "REGISTRANT", "FUND_REPORTED_INFO"):
        _rewrite(src, step, table, lambda lines: _copy_filing(lines, new_acc))
        shutil.move(step, dst)
        src = dst.with_name("src.zip")
        shutil.copy(dst, src)
    _rewrite(src, dst, "FUND_REPORTED_HOLDING", lambda ln: _copy_filing(ln, new_acc, keep, 10**9))
    return dst


def test_small_later_filing_does_not_drop_the_full_report(con, bulk_dir, tmp_path):
    # A later same-day filing holding 5 of the report's 318 holdings: only 2% of the full report's
    # holdings reappear in it, so the full report stays current (as a part, beside the small filing).
    later = "0001193125-26-407999"
    z = _zip_with_copy(bulk_dir, tmp_path / "subset.zip", later, keep=5)
    ingest.load_quarter(con, QUARTER, path=z)
    stage.build_staging(con)
    st = _status(con)
    assert st[SR_ACC] == ("current", 2) and st[later] == ("current", 2)
    share_a, overlap = con.execute(
        "SELECT share_a, overlap_share FROM stg_same_day_overlap WHERE accession_a = ?", [SR_ACC]
    ).fetchone()
    assert (round(share_a, 3), overlap) == (round(5 / 318, 3), 1.0)
    by_name = {r.check_name: r for r in checks.run_checks(con, v1_path=tmp_path / "no_v1.duckdb")}
    assert not by_name["same_day_filings_clear_cut"].passed  # the odd pair is listed for review


def test_full_resubmission_still_drops_the_earlier_filing(con, bulk_dir, tmp_path):
    later = "0001193125-26-407999"
    z = _zip_with_copy(bulk_dir, tmp_path / "again.zip", later, keep=None)
    ingest.load_quarter(con, QUARTER, path=z)
    stage.build_staging(con)
    st = _status(con)
    assert st[SR_ACC][0] == "resubmitted" and st[later] == ("current", 1)
    by_name = {r.check_name: r for r in checks.run_checks(con, v1_path=tmp_path / "no_v1.duckdb")}
    assert by_name["resubmission_order_known"].passed


def test_resubmission_across_filer_agents_is_flagged(con, bulk_dir, tmp_path):
    other_agent = "0009999999-26-000001"
    z = _zip_with_copy(bulk_dir, tmp_path / "agent.zip", other_agent, keep=None)
    ingest.load_quarter(con, QUARTER, path=z)
    stage.build_staging(con)
    assert _status(con)[SR_ACC][0] == "resubmitted"
    by_name = {r.check_name: r for r in checks.run_checks(con, v1_path=tmp_path / "no_v1.duckdb")}
    assert not by_name["resubmission_order_known"].passed
    assert other_agent in by_name["resubmission_order_known"].detail


def test_missing_filing_date_is_flagged_not_current(con, bulk_dir, tmp_path):
    def blank_date(lines):
        return [
            ln.replace(f"{SR_ACC}\t29-SEP-2026\t", f"{SR_ACC}\t\t") if ln.startswith(SR_ACC) else ln
            for ln in lines
        ]

    z = tmp_path / "undated.zip"
    _rewrite(bulk_dir / f"{QUARTER}_nport.zip", z, "SUBMISSION", blank_date)
    ingest.load_quarter(con, QUARTER, path=z)
    stage.build_staging(con)
    assert _status(con)[SR_ACC] == ("undated", 0)
    failed = checks.critical_failures(checks.run_checks(con, v1_path=tmp_path / "no_v1.duckdb"))
    assert [(r.check_name, r.detail) for r in failed] == [
        ("typed:filing_date", "1 values missing or did not parse")
    ]


def test_stone_ridge_fund_row(staged):
    row = staged.execute(
        "SELECT series_name, series_lei, first_report_date, n_reports FROM stg_fund "
        "WHERE fund_key = 'CIK1581005'"
    ).fetchone()
    assert row == (
        "Stone Ridge Reinsurance Risk Premium Interval Fund",
        "549300LQ130PDFGL9N50",
        date(2026, 7, 31),
        1,
    )


# ---- data quality --------------------------------------------------------------------------------
def test_checks_pass_on_fixture(staged, tmp_path):
    results = checks.run_checks(staged, v1_path=tmp_path / "no_v1.duckdb")
    assert checks.critical_failures(results) == []
    by_name = {r.check_name: r for r in results}
    assert "skipped" in by_name["v1_stone_ridge_tie"].detail
    versions = by_name["filing_versions"].detail
    assert "multi-part reports: 1" in versions
    assert staged.execute("SELECT COUNT(*) FROM market_dq_results").fetchone()[0] == len(results)


SNAPSHOT = Path(__file__).parents[1] / "app" / "snapshot"
SR_PERIOD = "2026-07-31"
# v1's bonds carry the XML's identifiers; the snapshot keeps only bond_id. One bond's bond_id is not an
# identifier the bulk row carries (the filing gives no CUSIP), so its ISIN, as filed, is given here.
V1_ISIN = {"YQ2208250": "XS3019877813"}
VERAISON = "92335TAE9"  # Veraison Re 2025-1 Class B


def _mini_v1(
    path: Path,
    bulk_con,
    nudge: dict[str, float] | None = None,
    lots: str | None = None,
    no_ids: str | None = None,
) -> None:
    """A v1 warehouse with v1's own schema and views (``init_schema``), holding v1's real results.

    Cat bonds: v1's 273 event-linked bonds for 2026-07-31 with the XML values v1 parsed, from the
    committed app snapshot (output of the v1 pipeline, not of the bulk staging). The snapshot does not
    keep v1's other 45 XML holdings (quota shares, money funds, T-bills), so those are taken from the
    fixture's original bulk rows, and their sum plus the cat bonds is checked against v1's recorded XML
    total for the report (``periods.xml_holdings_value_usd``), which is independent of the bulk data. One
    money fund goes to ``reconcile_issues`` as ``xml_unmatched``, as v1 logs XML rows with no schedule
    row; one cat bond known only from the printed schedule is added (no XML value).

    ``nudge`` adds dollars to named v1 cat bonds; ``lots`` splits one cat bond into two v1 rows (40% and
    60%, bond_id and bond_id~2), as v1 stores a security held in two lots; ``no_ids`` blanks one bond's
    CUSIP and ISIN columns, as v1 has them for some bonds (Skyline Re 2017-1 Class 2 in 2019), leaving
    only its bond_id.
    """
    import duckdb

    from catbond.db import load as v1db

    snap = duckdb.connect()
    cats = snap.execute(
        f"SELECT bond_id, deal_name, class, xml_value_usd FROM '{(SNAPSHOT / 'holdings.parquet').as_posix()}'"
        f" WHERE period_date = '{SR_PERIOD}' ORDER BY bond_id"
    ).fetchall()
    xml_total = snap.execute(
        f"SELECT xml_holdings_value_usd FROM '{(SNAPSHOT / 'periods.parquet').as_posix()}'"
        f" WHERE period_date = '{SR_PERIOD}'"
    ).fetchone()[0]
    snap.close()
    assert len(cats) == 273
    ids = {b for b, *_ in cats}
    isins = ids | set(V1_ISIN.values())
    rest = [
        r
        for r in bulk_con.execute(
            "SELECT holding_id, cusip, isin, value_usd, asset_cat FROM stg_holding WHERE accession = ? "
            "ORDER BY holding_id",
            [SR_ACC],
        ).fetchall()
        if r[1] not in ids and r[2] not in isins
    ]
    assert len(rest) == 45
    assert abs(sum(v for *_, v in cats) + sum(r[3] for r in rest) - xml_total) <= 1.0

    v1 = duckdb.connect(str(path))
    v1db.init_schema(v1)  # v1's schema.sql and views.sql, including v_catbond_holdings
    v1.execute(
        "INSERT INTO filings (accession, cik, form_type, filed_date, period_date) "
        "VALUES (?, '1581005', 'NPORT-P', '2026-09-29', ?)",
        [SR_ACC, SR_PERIOD],
    )
    v1.execute(
        "INSERT INTO periods (period_date, accession, xml_accession, xml_holdings_value_usd) "
        "VALUES (?, ?, ?, ?)",
        [SR_PERIOD, SR_ACC, SR_ACC, xml_total],
    )

    def add(bond_id, deal, cls, cusip, isin, section, value):
        v1.execute(
            "INSERT INTO bonds (bond_id, deal_name, class, cusip, isin, section) VALUES (?, ?, ?, ?, ?, ?)",
            [bond_id, deal, cls, cusip, isin, section],
        )
        v1.execute(
            "INSERT INTO holdings (accession, bond_id, period_date, section, xml_value_usd) "
            "VALUES (?, ?, ?, ?, ?)",
            [SR_ACC, bond_id, SR_PERIOD, section, value],
        )

    elb = "EVENT LINKED BONDS"
    for bond_id, deal, cls, value in cats:
        cusip = bond_id if len(bond_id) == 9 and bond_id not in V1_ISIN else None
        isin = V1_ISIN.get(bond_id) or (bond_id if len(bond_id) == 12 else None)
        if bond_id == no_ids:
            cusip = isin = None
        value += (nudge or {}).get(bond_id, 0.0)
        if bond_id == lots:
            add(bond_id, deal, cls, cusip, isin, elb, round(value * 0.4, 2))
            add(f"{bond_id}~2", deal, cls, cusip, isin, elb, round(value - round(value * 0.4, 2), 2))
        else:
            add(bond_id, deal, cls, cusip, isin, elb, value)
    add("SCHEDULEONLY", "Schedule-only test row", None, None, None, elb, None)
    mmf = next(r for r in rest if r[4] == "STIV")
    for holding_id, cusip, isin, value, _ in rest:
        if holding_id == mmf[0]:
            v1.execute(
                "INSERT INTO reconcile_issues (accession, period_date, side, issue, detail) "
                "VALUES (?, ?, 'xml', 'xml_unmatched', ?)",
                [SR_ACC, SR_PERIOD, json.dumps({"value_usd": value, "cusip": cusip, "isin": isin})],
            )
        else:
            add(f"OTHER{holding_id}", None, None, cusip, isin, "OTHER", value)
    v1.close()


def _staged_from(con, zip_path: Path):
    ingest.load_quarter(con, QUARTER, path=zip_path)
    stage.build_staging(con)
    return con


def test_v1_tie_uses_the_xml_side_only(staged, tmp_path):
    v1_path = tmp_path / "it's v1" / "v1.duckdb"  # a quote in the path must not break ATTACH
    v1_path.parent.mkdir()
    _mini_v1(v1_path, staged)
    (result,) = checks.check_v1_tie(staged, v1_path)
    assert result.passed, result.detail
    assert "318 holdings vs v1 318" in result.detail and "$1,586,676,712 vs $1,586,676,712" in result.detail
    assert "273 v1 cat bonds in the XML, 0 not found" in result.detail
    assert "1 only in the printed schedule" in result.detail


@pytest.mark.parametrize("bond_id", ["XS2710192464", VERAISON])  # keyed by its ISIN; by its CUSIP
def test_v1_tie_finds_a_bond_by_its_v1_bond_id_alone(staged, tmp_path, bond_id):
    v1_path = tmp_path / "v1.duckdb"
    _mini_v1(v1_path, staged, no_ids=bond_id)
    (result,) = checks.check_v1_tie(staged, v1_path)
    assert result.passed, result.detail
    assert "273 v1 cat bonds in the XML, 0 not found" in result.detail


def test_v1_tie_fails_on_a_value_gap(staged, tmp_path):
    v1_path = tmp_path / "v1.duckdb"
    _mini_v1(v1_path, staged, nudge={VERAISON: 5.0})
    (result,) = checks.check_v1_tie(staged, v1_path)
    assert not result.passed
    assert "0 not found, 1 identifiers off by" in result.detail


def test_v1_tie_fails_when_a_cat_bond_is_missing_from_bulk(staged, bulk_dir, tmp_path):
    v1_path = tmp_path / "v1.duckdb"
    _mini_v1(v1_path, staged)
    z = tmp_path / "short.zip"
    _rewrite(
        bulk_dir / f"{QUARTER}_nport.zip",
        z,
        "FUND_REPORTED_HOLDING",
        lambda lines: [ln for ln in lines if not (ln.startswith(SR_ACC) and f"\t{VERAISON}\t" in ln)],
    )
    other = _staged_from(ingest.connect(tmp_path / "short.duckdb"), z)
    (result,) = checks.check_v1_tie(other, v1_path)
    other.close()
    assert not result.passed
    assert "317 holdings vs v1 318" in result.detail and "1 not found" in result.detail


def test_v1_tie_fails_when_the_v1_filing_is_missing_from_bulk(staged, bulk_dir, tmp_path):
    v1_path = tmp_path / "v1.duckdb"
    _mini_v1(v1_path, staged)
    src, z = bulk_dir / f"{QUARTER}_nport.zip", tmp_path / "no_sr.zip"
    for table in ("SUBMISSION", "REGISTRANT", "FUND_REPORTED_INFO", "FUND_REPORTED_HOLDING"):
        _rewrite(src, z, table, lambda lines: [ln for ln in lines if not ln.startswith(SR_ACC)])
        src = tmp_path / "step.zip"
        shutil.copy(z, src)
    other = _staged_from(ingest.connect(tmp_path / "no_sr.duckdb"), z)
    (result,) = checks.check_v1_tie(other, v1_path)
    other.close()
    assert not result.passed and result.severity == "critical"
    assert f"{SR_ACC}: v1 parsed its XML" in result.detail and "not in the bulk data" in result.detail


def test_v1_tie_sums_lots_of_one_security(staged, bulk_dir, tmp_path):
    # The same cat bond in two lots: two bulk rows with one CUSIP, and two v1 rows (bond_id, bond_id~2).
    # Values are compared per identifier, so the lots are not cross-matched or counted twice.
    v1_path = tmp_path / "v1.duckdb"
    _mini_v1(v1_path, staged, lots=VERAISON)

    def split(lines):
        out = []
        for ln in lines:
            f = ln.rstrip("\n").split("\t")
            if ln.startswith(SR_ACC) and f[5] == VERAISON:
                value = float(f[10])
                first = round(value * 0.4, 2)
                out.append("\t".join([*f[:10], str(first), *f[11:]]) + "\n")
                f[1], f[10] = str(int(f[1]) + 10**9), str(round(value - first, 2))
            out.append("\t".join(f) + "\n")
        return out

    z = tmp_path / "lots.zip"
    _rewrite(bulk_dir / f"{QUARTER}_nport.zip", z, "FUND_REPORTED_HOLDING", split)
    other = _staged_from(ingest.connect(tmp_path / "lots.duckdb"), z)
    (result,) = checks.check_v1_tie(other, v1_path)
    other.close()
    assert result.passed, result.detail
    assert "319 holdings vs v1 319" in result.detail and "274 v1 cat bonds in the XML" in result.detail


def test_row_count_check_catches_a_short_load(staged, tmp_path):
    staged.execute(
        "UPDATE market_load_log SET rows_loaded = rows_loaded - 1 WHERE table_name = 'IDENTIFIERS'"
    )
    failed = checks.critical_failures(checks.run_checks(staged, v1_path=tmp_path / "no_v1.duckdb"))
    assert [r.check_name for r in failed] == ["raw_rows_match_file:IDENTIFIERS"]


def _staging_rows(con) -> dict[str, list[tuple]]:
    return {t: con.execute(f"SELECT * FROM {t} ORDER BY ALL").fetchall() for t in stage.STAGING_TABLES}


def test_isolated_staging_matches_in_process(con, bulk_dir, tmp_path):
    ingest.load_quarter(con, QUARTER, bulk_dir=bulk_dir)
    in_process = stage.build_staging(con)
    in_process_rows = _staging_rows(con)
    con.close()  # the child process needs the file to itself
    db = tmp_path / "market.duckdb"
    assert stage.build_staging_isolated(db, full=True) == in_process
    with ingest.connect(db) as again:
        assert _staging_rows(again) == in_process_rows  # same contents, not just the same counts
        assert stage.quarters_to_stage(again) == []
        n = again.execute("SELECT holdings FROM market_stage_log WHERE quarter = ?", [QUARTER]).fetchone()[0]
        assert n == _expected_rows()["FUND_REPORTED_HOLDING"]


def test_failed_child_leaves_a_usable_warehouse(con, bulk_dir, tmp_path, monkeypatch):
    import subprocess

    ingest.load_quarter(con, QUARTER, bulk_dir=bulk_dir)
    stage.build_staging(con)
    con.close()
    db = tmp_path / "market.duckdb"
    monkeypatch.setattr(
        stage.subprocess, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, returncode=3)
    )
    with pytest.raises(RuntimeError, match="exit 3"):
        stage.build_staging_isolated(db, full=True)  # full: _prepare drops stg_holding first
    with ingest.connect(db) as after:
        assert stage._object_type(after, "stg_holding") == "VIEW"
        failed = checks.critical_failures(checks.run_checks(after, v1_path=tmp_path / "no_v1.duckdb"))
        assert [(r.check_name, r.detail) for r in failed] == [("quarter_staged", "not staged")]


def test_failed_quarter_in_process_leaves_a_usable_warehouse(staged, tmp_path, monkeypatch):
    def boom(con, quarter, digest):
        raise RuntimeError("disk full")

    monkeypatch.setattr(stage, "stage_quarter", boom)
    with pytest.raises(RuntimeError, match="disk full"):
        stage.build_staging(staged, full=True)
    assert stage._object_type(staged, "stg_holding") == "VIEW"
    failed = checks.critical_failures(checks.run_checks(staged, v1_path=tmp_path / "no_v1.duckdb"))
    assert [r.check_name for r in failed] == ["quarter_staged"]


def test_unstaged_quarter_fails_the_checks(staged, tmp_path):
    staged.execute("DELETE FROM market_stage_log")  # as if a run stopped after loading
    failed = checks.critical_failures(checks.run_checks(staged, v1_path=tmp_path / "no_v1.duckdb"))
    assert [(r.check_name, r.detail) for r in failed] == [("quarter_staged", "not staged")]


def test_r7_exclusion_by_name_and_by_cik(staged):
    (result,) = checks.check_answer_key_exclusion(staged)
    assert result.passed and "CIK1581005" in result.detail  # the interval fund: by name and by CIK
    # a constructed rename: the interval fund without "Stone Ridge" in its name is left out by CIK only
    staged.execute(
        "UPDATE stg_fund SET series_name = 'Reinsurance Risk Premium Interval Fund' "
        "WHERE fund_key = 'CIK1581005'"
    )
    (result,) = checks.check_answer_key_exclusion(staged)
    assert not result.passed and "CIK only" in result.detail
