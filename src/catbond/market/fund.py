"""One fund's v1 result tables from the market marts (Phase 11; METHODOLOGY.md §11.6).

* ``resolve`` finds the fund from a series ID (``S000039565``), a CIK (``1616037``), a mart key
  (``CIK1581005``) or a share-class ticker (SEC's mutual fund ticker list, fetched through the EDGAR client).
* ``build_fund_db`` fills an in-memory database with v1's tables (``periods``, ``bonds``, ``holdings``, deal
  metadata) from the committed marts in ``data/market/``, and optionally from a folder of the fund's own
  N-PORT XML files (``fund_xml``), so v1's views and analytics run on it unchanged.
* ``run_fund`` runs them: book summary, exposure by region and peril (``Unclassified`` where v1 does not
  know the bond), concentration, maturity ladder, coupon margin over the T-bill, marks, and the Hurricane
  Ian constant-holdings study on the fund's own reports around landfall. Scenarios and the optimizer need
  v1's printed schedules and deal metadata and are left to Stone Ridge.
* ``write_fund`` writes CSVs to ``output/funds/<fund_key>/`` and, for funds other than Stone Ridge, the
  dashboard's parquet files to ``app/snapshot/funds/<fund_key>/``. Stone Ridge keeps v1's richer snapshot;
  ``compare_with_v1`` measures how far the marts-based version of it is from v1.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

import duckdb
import pandas as pd

from catbond import config
from catbond.analytics import exposure
from catbond.analytics.event_study import MIN_PRE_PRICE, UNCLASSIFIED, fund_windows, run_event_study
from catbond.db import load as v1_load
from catbond.enrich import metadata
from catbond.market.marts import PAR_PRICE_MAX

log = logging.getLogger(__name__)

MARKET_DIR = config.DATA_DIR / "market"
OUTPUT_DIR = config.OUTPUT_DIR / "funds"
SNAPSHOT_DIR = config.ROOT / "app" / "snapshot" / "funds"
V1_FUND_KEY = f"CIK{config.CIK}"
TICKERS_URL = "https://www.sec.gov/files/company_tickers_mf.json"
TICKERS_CACHE = config.CACHE_DIR / "reference" / "company_tickers_mf.json"
TICKERS_MAX_AGE_S = 7 * 24 * 3600
# The dashboard's holdings columns (report/export.py's HOLDING_COLS); HTML-only ones are NULL here.
HOLDING_COLS = """period_date, bond_id, description, deal_name, class, region, peril, currency, principal,
    principal_usd, fair_value_usd, xml_value_usd, cost_usd, price_pct, pct_nav, acquisition_date,
    maturity_date, coupon_index, spread_bps, fixed_rate_pct, current_rate_pct, fair_value_level,
    match_method, sponsor, trigger_type, expected_loss_pct, attachment_prob_pct, metadata_source_url,
    metadata_verified, metadata_missing"""
# Fields v1 reads from the printed schedule, which the N-PORT data sets do not carry.
NOT_IN_NPORT = {
    "cost_usd": "cost is in the schedule of investments only",
    "acquisition_date": "acquisition dates are in the schedule only, so new purchases are not dated",
    "coupon_index": "the coupon's index and printed spread are in the schedule only; spread_bps here is the "
    "annualized rate minus the 3-month T-bill (USD floating coupons only)",
    "region / peril": "from v1 where v1 knows the bond, else Unclassified",
}


# ---- which fund ----------------------------------------------------------------------------------
@dataclass(frozen=True)
class Fund:
    fund_key: str
    name: str
    cik: str
    series_id: str | None


def _parquet(market_dir: Path, name: str) -> str:
    return (Path(market_dir) / f"{name}.parquet").as_posix()


def sec_tickers(client=None) -> dict[str, tuple[str | None, str]]:
    """Share-class ticker -> (series ID, CIK), from SEC's mutual fund ticker list (cached for a week)."""
    from catbond.edgar.client import EdgarClient

    raw = (client or EdgarClient()).get_cached(TICKERS_URL, TICKERS_CACHE, max_age_s=TICKERS_MAX_AGE_S)
    data = json.loads(raw)
    col = {name: i for i, name in enumerate(data["fields"])}
    return {
        str(row[col["symbol"]]).upper(): (row[col["seriesId"]] or None, str(int(row[col["cik"]])))
        for row in data["data"]
        if row[col["symbol"]]
    }


def resolve(
    query: str,
    market_dir: Path = MARKET_DIR,
    tickers: Callable[[], dict[str, tuple[str | None, str]]] | None = None,
) -> Fund:
    """The fund a series ID, CIK, mart key or ticker names, among funds that held a cat bond."""
    funds = duckdb.execute(
        "SELECT fund_key, series_name, cik, series_id FROM read_parquet(?)",
        [_parquet(market_dir, "mart_fund")],
    ).df()
    q = query.strip().upper()

    def pick(rows: pd.DataFrame, what: str) -> Fund:
        if len(rows) == 1:
            r = rows.iloc[0]
            return Fund(
                r.fund_key, r.series_name, r.cik, r.series_id if isinstance(r.series_id, str) else None
            )
        if rows.empty:
            raise LookupError(f"{what}: no such fund in the market marts (it held no cat bond in any period)")
        listed = "; ".join(f"{k} ({n})" for k, n in zip(rows.fund_key, rows.series_name, strict=True))
        raise LookupError(f"{what} has {len(rows)} series that held cat bonds; name one: {listed}")

    if re.fullmatch(r"S\d{9}|CIK\d+", q):
        return pick(funds[funds.fund_key == q], q)
    if q.isdigit():
        return pick(funds[funds.cik == str(int(q))], f"CIK {int(q)}")
    ids = (tickers or sec_tickers)()
    if q not in ids:
        raise LookupError(f"{query}: not a series ID, a CIK or a ticker in SEC's mutual fund list")
    series_id, cik = ids[q]
    rows = funds[funds.fund_key == series_id] if series_id else funds[funds.cik == cik]
    return pick(rows, f"{query} ({series_id or 'CIK ' + cik})")


# ---- v1's tables from the marts --------------------------------------------------------------------
def _description(bond: str, title: str) -> str:
    """v1's description ("Sierra 2021-1 Class A") for a bond v1 knows, else the fund's own title."""
    return (
        f"CASE WHEN {bond}.deal_name IS NOT NULL "
        f"THEN {bond}.deal_name || COALESCE(' Class ' || {bond}.class, '') ELSE {title} END"
    )


def build_fund_db(
    fund: Fund, market_dir: Path = MARKET_DIR, xml_dir: Path | None = None, v1_path: Path | None = None
) -> tuple[duckdb.DuckDBPyConnection, list[dict]]:
    """The fund's v1-shaped database, and a record per XML file read (empty without ``xml_dir``)."""
    con = duckdb.connect()
    v1_load.init_schema(con)
    con.execute(
        "CREATE TEMP TABLE m_bond AS SELECT * FROM read_parquet(?)", [_parquet(market_dir, "mart_bond")]
    )
    con.execute(
        "CREATE TEMP TABLE m_fp AS SELECT * FROM read_parquet(?) WHERE fund_key = ?",
        [_parquet(market_dir, "mart_fund_period"), fund.fund_key],
    )
    con.execute(
        "CREATE TEMP TABLE m_hold AS SELECT * FROM read_parquet(?) WHERE fund_key = ? AND latest_in_period",
        [_parquet(market_dir, "mart_catbond_holding"), fund.fund_key],
    )
    xml_reports = []
    if xml_dir is not None:
        from catbond.market import fund_xml

        xml_reports = fund_xml.add_reports(con, fund, Path(xml_dir), market_dir, v1_path)
    con.execute(
        """
        INSERT INTO periods (period_date, accession, xml_accession, net_assets_usd, net_assets_xml_usd)
        SELECT report_date, accessions, accessions, net_assets_usd, net_assets_usd
        FROM m_fp ORDER BY report_date
        """
    )
    con.execute(
        f"""
        INSERT INTO holdings (accession, bond_id, period_date, section, region, peril, description, currency,
            units, principal, principal_usd, fair_value_usd, xml_value_usd, price_pct, pct_nav, maturity_date,
            spread_bps, fixed_rate_pct, current_rate_pct, coupon_parsed, fair_value_level, match_method,
            bond_id_source)
        SELECT fp.accessions, h.bond_key, h.report_date, 'EVENT LINKED BONDS',
            COALESCE(b.region, '{UNCLASSIFIED}'), COALESCE(b.peril, '{UNCLASSIFIED}'),
            {_description("b", "COALESCE(h.issuer_title, h.issuer_name)")},
            h.currency_code,
            CASE h.unit WHEN 'PA' THEN 'PRINCIPAL' WHEN 'NS' THEN 'SHARES' ELSE h.unit END,
            h.balance,
            -- principal in USD: the balance for a USD principal amount (written-down bonds at par, as v1);
            -- otherwise value / price, which needs a positive price
            CASE WHEN h.unit = 'PA' AND h.currency_code = 'USD' THEN h.balance
                 WHEN h.price_pct > 0 AND h.price_pct <= {PAR_PRICE_MAX}
                 THEN h.value_usd * 100 / h.price_pct END,
            h.value_usd, h.value_usd,
            CASE WHEN h.price_pct <= {PAR_PRICE_MAX} THEN h.price_pct END,  -- else not a price per 100 of par
            h.pct_nav,
            -- a fund that reports the final (extended) date gets the scheduled one until that date passes
            CASE WHEN h.maturity_date > b.maturity_date + 31 AND h.report_date <= b.maturity_date
                 THEN b.maturity_date ELSE h.maturity_date END,
            h.margin_pct * 100,
            CASE WHEN h.coupon_type = 'Fixed' THEN h.annualized_rate_pct END,
            h.annualized_rate_pct, FALSE, h.fair_value_level, h.id_method, b.id_source
        FROM m_hold h
        JOIN m_fp fp USING (report_date)
        LEFT JOIN m_bond b USING (bond_key)
        """
    )
    con.execute(
        f"""
        INSERT INTO bonds (bond_id, id_source, deal_name, class, description, cusip, isin, maturity_date,
            currency, region, peril, section, first_period, last_period, n_periods)
        SELECT h.bond_id, b.id_source, b.deal_name, b.class,
            FIRST(h.description ORDER BY h.period_date DESC),
            b.cusips[1], b.isins[1], b.maturity_date, b.currency_code,
            COALESCE(b.region, '{UNCLASSIFIED}'), COALESCE(b.peril, '{UNCLASSIFIED}'), 'EVENT LINKED BONDS',
            MIN(h.period_date), MAX(h.period_date), COUNT(*)
        FROM holdings h LEFT JOIN m_bond b ON b.bond_key = h.bond_id
        GROUP BY ALL
        """
    )
    metadata.load_metadata(con)  # v1's curated deal metadata, matched by description as in v1
    return con, xml_reports


# ---- analytics -------------------------------------------------------------------------------------
@dataclass
class FundResult:
    fund: Fund
    tables: dict[str, pd.DataFrame]
    meta: dict = field(default_factory=dict)


def _flat(df: pd.DataFrame) -> pd.DataFrame:
    return df.reset_index() if df.index.name or isinstance(df.index, pd.MultiIndex) else df


def _jsonable(d: dict) -> dict:
    return {k: (v.isoformat() if isinstance(v, date) else v) for k, v in d.items()}


def run_fund(
    fund: Fund, market_dir: Path = MARKET_DIR, xml_dir: Path | None = None, v1_path: Path | None = None
) -> FundResult:
    con, xml_reports = build_fund_db(fund, market_dir, xml_dir, v1_path)
    v1_load.create_views(con)
    held = [r[0] for r in con.execute("SELECT DISTINCT period_date FROM holdings ORDER BY 1").fetchall()]
    if not held:
        raise LookupError(f"{fund.fund_key}: no cat bond holdings in the marts")
    first, latest = held[0], held[-1]
    q = lambda sql: con.execute(sql).df()  # noqa: E731
    tables = {
        "holdings": q(f"SELECT {HOLDING_COLS} FROM v_catbond_holdings ORDER BY period_date, bond_id"),
        "periods": q("SELECT * FROM periods ORDER BY period_date"),
        "deal_metadata": q("SELECT * FROM deal_metadata ORDER BY deal_key"),
        "book_summary": exposure.book_summary(con),
        "peril_mix": exposure.peril_mix(con),
        "region_mix": exposure.region_mix(con),
        "region_peril": exposure.region_peril(con),
        "concentration": exposure.concentration(con),
        "maturity_ladder": exposure.maturity_ladder(con),
        "spread_history": exposure.spread_history(con),
        "trigger_mix": exposure.trigger_mix(con),
        "top_holdings_latest": exposure.top_holdings(con, latest),
        "peril_shift": _flat(exposure.peril_shift(con, first, latest)),
        "mark_history": q("SELECT * FROM v_mark_history ORDER BY bond_id, period_date"),
    }
    meta = {
        "fund_key": fund.fund_key,
        "name": fund.name,
        "cik": fund.cik,
        "series_id": fund.series_id,
        "source": "SEC Form N-PORT data sets (screener v"
        + str(con.execute("SELECT MAX(screener_version) FROM m_hold").fetchone()[0])
        + "), data/market/",
        "first_period": str(first),
        "latest_period": str(latest),
        "n_periods": len(held),
        "not_in_nport": NOT_IN_NPORT,
        "xml_reports": xml_reports,
        "n_price_not_par": con.execute(
            f"SELECT COUNT(*) FROM m_hold WHERE price_pct > {PAR_PRICE_MAX}"
        ).fetchone()[0],  # rows whose value / balance is not a price per 100 of par (price left NULL)
    }
    windows = fund_windows(held)
    n_constant = 0
    if windows:
        pre, post, _ = windows
        # bonds priced at both dates and at 80 or more before (v1's rule); with none, v1's group table is
        # empty
        n_constant = con.execute(
            "SELECT COUNT(*) FROM (SELECT bond_id FROM holdings WHERE period_date = ? "
            "AND price_pct >= ? INTERSECT SELECT bond_id FROM holdings WHERE period_date = ? "
            "AND price_pct IS NOT NULL)",
            [pre, MIN_PRE_PRICE, post],
        ).fetchone()[0]
    if windows and n_constant:
        es = run_event_study(con, *windows)
        tables |= {
            "ian_panel": es.panel,
            "ian_by_group": _flat(es.by_group),
            "ian_largest_markdowns": es.largest_markdowns,
            "ian_recovery": _flat(es.recovery),
            "ian_seasons": es.seasons,
        }
        meta["ian"] = _jsonable(es.fund_impact) | {"tests": es.tests, "turnover": es.turnover}
        meta["ian_windows"] = {
            "pre": str(windows[0]),
            "post": str(windows[1]),
            "recovery": list(map(str, windows[2])),
        }
    else:
        meta["ian"] = None  # no reports either side of landfall, or no bond held at both priced 80+ before
    con.close()
    return FundResult(fund, tables, meta)


def write_fund(
    result: FundResult, out_dir: Path = OUTPUT_DIR, snapshot_dir: Path | None = SNAPSHOT_DIR
) -> dict[str, Path]:
    """CSVs and meta.json in ``out_dir/<fund_key>``; the dashboard's parquet, unless it is Stone Ridge."""
    key = result.fund.fund_key
    meta = result.meta | {"generated_at": datetime.now(UTC).isoformat(timespec="seconds")}
    meta["tables"] = sorted(result.tables)
    paths = {"output": Path(out_dir) / key}
    paths["output"].mkdir(parents=True, exist_ok=True)
    for name, df in result.tables.items():
        df.to_csv(paths["output"] / f"{name}.csv", index=False)
    (paths["output"] / "meta.json").write_text(json.dumps(meta, indent=2, default=str), encoding="utf-8")
    if snapshot_dir is not None and key != V1_FUND_KEY:
        paths["snapshot"] = Path(snapshot_dir) / key
        paths["snapshot"].mkdir(parents=True, exist_ok=True)
        for name, df in result.tables.items():
            df.to_parquet(paths["snapshot"] / f"{name}.parquet", index=False)
        (paths["snapshot"] / "meta.json").write_text(
            json.dumps(meta, indent=2, default=str), encoding="utf-8"
        )
    return paths


# ---- Stone Ridge against v1 --------------------------------------------------------------------------
def compare_with_v1(result: FundResult, v1_path: Path | None = None) -> dict[str, pd.DataFrame]:
    """Per report date: bonds, value, net assets and share of NAV, from the marts and from v1; and the
    largest gap in any region or peril share. v1 uses the printed schedule's values and net assets."""
    v1 = duckdb.connect(str(v1_path or config.WAREHOUSE_PATH), read_only=True)
    try:
        v1.execute("PRAGMA disable_progress_bar")
        v1_book = v1.execute(
            """SELECT b.period_date, b.n_bonds, b.catbond_value_usd, b.net_assets_usd, b.catbond_pct_nav,
                      p.net_assets_xml_usd, x.xml_value_usd
               FROM v_book_summary b JOIN periods p USING (period_date)
               JOIN (SELECT period_date, SUM(xml_value_usd) AS xml_value_usd FROM v_catbond_holdings
                     GROUP BY 1) x USING (period_date)"""
        ).df()
        v1_mix = {
            k: v1.execute(f"SELECT period_date, {k}, pct_book FROM v_exposure_by_{k}").df()
            for k in ("region", "peril")
        }
    finally:
        v1.close()
    mine = result.tables["book_summary"][["period_date", "n_bonds", "catbond_value_usd", "net_assets_usd"]]
    book = v1_book.merge(mine, on="period_date", suffixes=("_v1", ""), how="outer").sort_values("period_date")
    book["d_n_bonds"] = book.n_bonds - book.n_bonds_v1
    book["d_value_vs_v1_xml_pct"] = 100 * (book.catbond_value_usd / book.xml_value_usd - 1)
    book["d_value_vs_v1_schedule_pct"] = 100 * (book.catbond_value_usd / book.catbond_value_usd_v1 - 1)
    book["d_nav_vs_v1_xml_pct"] = 100 * (book.net_assets_usd / book.net_assets_xml_usd - 1)
    gaps = []
    for k, df in v1_mix.items():
        m = result.tables[f"{k}_mix"][["period_date", k, "pct_book"]]
        j = df.merge(m, on=["period_date", k], how="outer", suffixes=("_v1", "")).fillna({"pct_book": 0.0})
        j = j[j.period_date.isin(mine.period_date) & j.period_date.isin(df.period_date)]
        j["gap_pp"] = (j.pct_book - j.pct_book_v1.fillna(0.0)).abs()
        gaps.append(j.groupby("period_date").gap_pp.max().rename(f"max_{k}_gap_pp"))
    book = book.merge(pd.concat(gaps, axis=1).reset_index(), on="period_date", how="left")
    return {"book": book}
