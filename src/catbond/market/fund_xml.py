"""A fund's own N-PORT XML files as extra reports for ``fund`` (Phase 11; METHODOLOGY.md §11.6).

Each ``*.xml`` or ``*.xml.gz`` file in the folder is parsed with v1's ``parse/nport_xml.py``. A filing of the
fund (same series ID; same CIK for a fund with no series) in a period the marts do not cover becomes one
more report. Its holdings go through the screener's SQL (``screen.sql``, same rules and version) in a scratch
database; a debt holding also counts when its CUSIP or ISIN is a bond the marts already hold, the way R6 and
R7 draw on other funds' filings. Bond keys come from the marts' bonds, else ``marts.assign_bonds``. The marts
win for any period they cover: the data sets apply amendments across filings, a lone XML file cannot.
"""

from __future__ import annotations

import gzip
import logging
import re
from pathlib import Path

import duckdb
import pandas as pd

from catbond.market import marts, screen
from catbond.parse.nport_xml import NportFiling, parse_nport

log = logging.getLogger(__name__)

CUSIP = re.compile(r"[0-9A-Z*@#]{8}[0-9]")
ISIN = re.compile(r"[A-Z]{2}[0-9A-Z]{9}[0-9]")
PLACEHOLDER_CUSIPS = {"000000000", "999999999"}  # as staging (stage_macros.sql)


def _read(path: Path) -> NportFiling:
    raw = path.read_bytes()
    return parse_nport(gzip.decompress(raw) if path.name.endswith(".gz") else raw)


def _is_fund(filing: NportFiling, fund) -> bool:
    if fund.series_id:
        return filing.series_id == fund.series_id
    return filing.reg_cik is not None and str(int(filing.reg_cik)) == fund.cik and not filing.series_id


def _period(d) -> str:
    return f"{d.year}Q{(d.month - 1) // 3 + 1}"


def _stg_rows(filing: NportFiling, fund, label: str) -> pd.DataFrame:
    """The filing's holdings in ``stg_holding``'s shape (the columns ``screen.sql`` reads)."""
    rows = []
    for h in filing.holdings:
        cusip = (
            h.cusip if h.cusip and CUSIP.fullmatch(h.cusip) and h.cusip not in PLACEHOLDER_CUSIPS else None
        )
        isin = h.isin if h.isin and ISIN.fullmatch(h.isin) else None
        price = None
        principal = h.units == "PA" and (h.balance or 0) > 0 and h.value_usd is not None
        if principal and (h.currency == "USD" or (h.exchange_rate or 0) > 0):
            price = h.value_usd * (h.exchange_rate or 1) / h.balance * 100
        rows.append(
            {
                "quarter": label,
                "accession": label,
                "holding_id": h.seq,
                "fund_key": fund.fund_key,
                "cik": fund.cik,
                "report_date": filing.report_date,
                "issuer_name": h.name or None,
                "issuer_title": h.title,
                "issuer_lei": h.lei,
                "cusip": cusip,
                "isin": isin,
                "ticker": None,
                "asset_cat": h.asset_cat,
                "issuer_type": h.issuer_cat,
                "country": h.inv_country,
                "currency_code": h.currency,
                "balance": h.balance,
                "unit": h.units,
                "value_usd": h.value_usd,
                "pct_nav": h.pct_val,
                "price_pct": price,
                "is_restricted": h.is_restricted,
                "fair_value_level": h.fair_value_level,
                "maturity_date": h.maturity_date,
                "coupon_type": h.coupon_kind,
                "annualized_rate_pct": h.annualized_rate,
            }
        )
    return pd.DataFrame(rows)


def _screen(stg: pd.DataFrame, fund, v1_path: Path | None) -> pd.DataFrame:
    """Run ``screen.sql`` on the rows in a scratch database; returns ``mart_screen``."""
    scratch = duckdb.connect()
    try:
        scratch.register("_stg", stg)
        scratch.execute(
            """CREATE TABLE stg_holding AS SELECT quarter, accession, holding_id::BIGINT AS holding_id,
                   fund_key, cik, report_date::DATE AS report_date, issuer_name, issuer_title, issuer_lei,
                   cusip, isin, ticker::VARCHAR AS ticker, asset_cat, issuer_type, country, currency_code,
                   balance::DOUBLE AS balance, unit, value_usd::DOUBLE AS value_usd,
                   pct_nav::DOUBLE AS pct_nav,
                   price_pct::DOUBLE AS price_pct, is_restricted::BOOLEAN AS is_restricted, fair_value_level,
                   maturity_date::DATE AS maturity_date, coupon_type,
                   annualized_rate_pct::DOUBLE AS annualized_rate_pct
               FROM _stg"""
        )
        scratch.execute(
            "CREATE TABLE stg_fund AS SELECT ? AS fund_key, ? AS series_name", [fund.fund_key, fund.name]
        )
        screen.build_screen(scratch, v1_path=v1_path)
        return scratch.execute("SELECT * FROM mart_screen").df()
    finally:
        scratch.close()


def _lots_to_rows(lots: pd.DataFrame) -> pd.DataFrame:
    """One row per report × bond, as ``mart_catbond_holding`` (lots summed; text from the largest lot)."""
    out = []
    for (report_date, bond_key), g in lots.sort_values("value_usd", ascending=False).groupby(
        ["report_date", "bond_key"], sort=True
    ):
        top = g.iloc[0]
        one_ccy = g.currency_code.nunique(dropna=False) <= 1
        priced = g.price_pct.notna().all() and one_ccy and g.balance.sum() > 0
        out.append(
            {
                "period": _period(report_date),
                "report_date": report_date,
                "bond_key": bond_key,
                "latest_in_period": True,
                "issuer_name": top.issuer_name,
                "issuer_title": top.issuer_title,
                "cusip": top.cusip,
                "isin": top.isin,
                "n_lots": len(g),
                "accessions": top.accession,
                "currency_code": top.currency_code,
                "unit": top.unit,
                "balance": g.balance.sum() if one_ccy else None,
                "value_usd": round(g.value_usd.sum(), 2),
                "pct_nav": round(g.pct_nav.sum(), 8),
                "price_pct": (g.price_pct * g.balance).sum() / g.balance.sum() if priced else None,
                "maturity_date": top.maturity_date,
                "coupon_type": top.coupon_type,
                "annualized_rate_pct": top.annualized_rate_pct,
                "margin_pct": top.margin_pct,
                "fair_value_level": top.fair_value_level,
                "confidence": top.confidence,
                "flagged_by": "rules" if top.flag_rules else "known_identifier",
                "id_method": top.id_method,
                "screener_version": screen.SCREENER_VERSION,
            }
        )
    return pd.DataFrame(out)


def add_reports(
    con: duckdb.DuckDBPyConnection, fund, xml_dir: Path, market_dir: Path, v1_path: Path | None = None
) -> list[dict]:
    """Append the folder's reports of the fund to ``m_hold`` and ``m_fp`` (built by ``fund.build_fund_db``).
    Returns one record per XML file: its report date and whether it was used, and why not."""
    covered = {r[0] for r in con.execute("SELECT period FROM m_fp").fetchall()}
    known = dict(
        con.execute(
            """SELECT id, bond_key FROM (
                   SELECT UNNEST(cusips) AS id, bond_key FROM m_bond
                   UNION ALL SELECT UNNEST(isins), bond_key FROM m_bond
               ) WHERE id IS NOT NULL"""
        ).fetchall()
    )
    records, frames = [], []
    for path in sorted(p for p in Path(xml_dir).iterdir() if re.search(r"\.xml(\.gz)?$", p.name, re.I)):
        filing = _read(path)
        rec = {"file": path.name, "report_date": str(filing.report_date), "used": False}
        if not _is_fund(filing, fund):
            rec["reason"] = f"another fund ({filing.series_id or 'CIK ' + str(filing.reg_cik)})"
        elif filing.report_date is None:
            rec["reason"] = "no report date"
        elif _period(filing.report_date) in covered:
            rec["reason"] = f"the marts cover {_period(filing.report_date)}"
        else:
            covered.add(_period(filing.report_date))
            stg = _stg_rows(filing, fund, f"xml:{path.name}")
            s = _screen(stg, fund, v1_path)
            in_market = s["cusip"].isin(list(known)) | s["isin"].isin(list(known))
            lots = s[s.flag | (in_market & s.r2_debt)].copy()
            keys = (
                marts.assign_bonds(lots, known)
                if len(lots)
                else pd.DataFrame(columns=["quarter", "holding_id"])
            )
            lots = lots.merge(keys, on=["quarter", "holding_id"], how="left")
            if len(lots):
                frames.append(_lots_to_rows(lots).assign(fund_key=fund.fund_key, cik=fund.cik))
            con.execute(
                "INSERT INTO m_fp (fund_key, period, report_date, cik, accessions, net_assets_usd) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    fund.fund_key,
                    _period(filing.report_date),
                    filing.report_date,
                    fund.cik,
                    f"xml:{path.name}",
                    filing.net_assets,
                ],
            )
            rec |= {"used": True, "holdings": len(stg), "catbonds": len(lots)}
        records.append(rec)
    if frames:
        con.register("_xml_rows", pd.concat(frames, ignore_index=True))
        con.execute("INSERT INTO m_hold BY NAME SELECT * FROM _xml_rows")
        con.unregister("_xml_rows")
    log.info("XML reports for %s: %s", fund.fund_key, records)
    return records
