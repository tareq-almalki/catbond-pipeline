"""Turn parsed periods into warehouse tables and load them idempotently.

Every table is written with delete-by-key + insert inside one transaction (period for period-scoped
tables, bond_id for bonds, accession for filings), so re-running a load never duplicates rows.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, date, datetime
from importlib import resources
from pathlib import Path
from statistics import median

import duckdb
import pandas as pd

from catbond import config
from catbond.normalize.entities import AliasResolver, hash_id, valid_cusip, valid_isin
from catbond.normalize.names import name_key
from catbond.parse.run import PeriodParse

log = logging.getLogger(__name__)

VALUE_MISMATCH_ABS = 10_000.0
VALUE_MISMATCH_REL = 0.01


# ---- connection / schema ---------------------------------------------------------------------------
def _sql(name: str) -> str:
    return resources.files("catbond.db").joinpath(name).read_text(encoding="utf-8")


def _statements(sql: str) -> list[str]:
    lines = [ln for ln in sql.splitlines() if not ln.strip().startswith("--")]
    return [s.strip() for s in "\n".join(lines).split(";") if s.strip()]


def connect(path: Path | str | None = None, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    path = Path(path or config.WAREHOUSE_PATH)
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(str(path), read_only=read_only)


def init_schema(con: duckdb.DuckDBPyConnection) -> None:
    for stmt in _statements(_sql("schema.sql")):
        con.execute(stmt)
    create_views(con)


def create_views(con: duckdb.DuckDBPyConnection) -> None:
    for stmt in _statements(_sql("views.sql")):
        con.execute(stmt)


# ---- frames ----------------------------------------------------------------------------------------
@dataclass
class Frames:
    periods: pd.DataFrame
    filings: pd.DataFrame
    bonds: pd.DataFrame
    holdings: pd.DataFrame
    bond_alias: pd.DataFrame
    reconcile_issues: pd.DataFrame


def _isin_to_cusip(parses: list[PeriodParse]) -> dict[str, str]:
    cross: dict[str, str] = {}
    for pp in parses:
        for h in pp.nport.holdings if pp.nport else []:
            if valid_cusip(h.cusip) and valid_isin(h.isin):
                cross.setdefault(h.isin, h.cusip)
    return cross


def _xml_id(x, cross: dict[str, str]) -> tuple[str | None, str]:
    if valid_cusip(x.cusip):
        return x.cusip, "cusip"
    if valid_isin(x.isin):
        return (cross[x.isin], "cusip") if x.isin in cross else (x.isin, "isin")
    return None, "hash"


def _fx_by_currency(pp: PeriodParse) -> dict[str, float]:
    rates: dict[str, list[float]] = defaultdict(list)
    for m in pp.matches:
        if m.xml and m.xml.exchange_rate and m.xml.currency != "USD":
            rates[m.xml.currency].append(m.xml.exchange_rate)
    return {cur: median(v) for cur, v in rates.items()}


def build_frames(parses: list[PeriodParse], manifest: dict) -> Frames:
    cross = _isin_to_cusip(parses)
    resolver = AliasResolver()
    # pass 1: identifier-based ids for matched rows
    ids: dict[tuple[date, int], tuple[str, str]] = {}
    for pp in parses:
        for k, m in enumerate(pp.matches):
            if m.html is None or m.xml is None:
                continue
            bid, src = _xml_id(m.xml, cross)
            if bid is None:
                bid, src = hash_id(m.html.description, m.html.maturity_date), "hash"
            ids[(pp.period_date, k)] = (bid, src)
            resolver.add(m.html.description, m.html.maturity_date, bid)

    holdings, issues, periods = [], [], []
    for pp in parses:
        fx = _fx_by_currency(pp)
        s = pp.schedule
        nav = s.net_assets or (pp.nport.net_assets if pp.nport else None)
        acc = pp.filing_accession
        html_acc = pp.html_ref["accession"] if pp.html_ref else None
        periods.append(
            {
                "period_date": pp.period_date,
                "accession": acc,
                "xml_accession": pp.xml_ref["accession"] if pp.xml_ref else None,
                "html_accession": html_acc,
                "html_source": pp.html_ref.get("source") if pp.html_ref else None,
                "net_assets_usd": nav,
                "net_assets_xml_usd": pp.nport.net_assets if pp.nport else None,
                "total_investments_usd": s.total_investments,
                "elb_value_reported_usd": s.section_totals.get("EVENT LINKED BONDS"),
                "elb_pct_nav_reported": s.section_pct_nav.get("EVENT LINKED BONDS"),
                "xml_holdings_value_usd": (
                    sum(h.value_usd or 0 for h in pp.nport.holdings) if pp.nport else None
                ),
            }
        )
        for raw, issue in s.issues:
            issues.append(_issue(acc, pp.period_date, "html", raw, "parse_issue", issue))
        for label in sorted(set(s.unknown_labels)):
            issues.append(
                _issue(acc, pp.period_date, "html", label, "unknown_label", "treated as region/peril")
            )

        seen: dict[str, int] = defaultdict(int)
        for k, m in enumerate(pp.matches):
            if m.html is None:  # XML holding with no schedule row: logged, not a holding
                x = m.xml
                issues.append(
                    _issue(
                        acc,
                        pp.period_date,
                        "xml",
                        x.title or x.name,
                        "xml_unmatched",
                        json.dumps(
                            {"value_usd": x.value_usd, "balance": x.balance, "cusip": x.cusip, "isin": x.isin}
                        ),
                    )
                )
                continue
            h = m.html
            if (pp.period_date, k) in ids:
                bid, src = ids[(pp.period_date, k)]
            else:
                bid, how = resolver.resolve(h.description, h.maturity_date)
                src = how if bid else "hash"
                bid = bid or hash_id(h.description, h.maturity_date)
                if pp.nport is not None:
                    issues.append(
                        _issue(
                            acc, pp.period_date, "html", h.raw_text, "html_unmatched", f"bond_id via {src}"
                        )
                    )
            seen[bid] += 1
            if seen[bid] > 1:
                issues.append(
                    _issue(
                        acc, pp.period_date, "html", h.raw_text, "duplicate_bond_id", f"{bid} #{seen[bid]}"
                    )
                )
                bid = f"{bid}~{seen[bid]}"
            x = m.xml
            if x is not None and x.value_usd is not None:
                diff = abs(x.value_usd - h.fair_value)
                if diff > max(VALUE_MISMATCH_ABS, VALUE_MISMATCH_REL * abs(h.fair_value)):
                    issues.append(
                        _issue(
                            acc,
                            pp.period_date,
                            "both",
                            h.description,
                            "value_mismatch",
                            f"html={h.fair_value:,.0f} xml={x.value_usd:,.0f} ({m.method})",
                        )
                    )
            currency = x.currency if x is not None and x.currency else h.currency
            if x is not None and x.currency and x.currency != h.currency:
                issues.append(
                    _issue(
                        acc,
                        pp.period_date,
                        "both",
                        h.description,
                        "currency_mismatch",
                        f"schedule {h.currency}, XML {x.currency}; XML used",
                    )
                )
            rate = (
                1.0 if currency == "USD" else (x.exchange_rate if x and x.exchange_rate else fx.get(currency))
            )
            principal_usd = h.principal / rate if (h.principal is not None and rate) else None
            price = (
                h.fair_value / principal_usd * 100
                if (h.units == "PRINCIPAL" and principal_usd and principal_usd > 0)
                else None
            )
            holdings.append(
                {
                    "accession": acc,
                    "bond_id": bid,
                    "period_date": pp.period_date,
                    "section": h.section,
                    "subsection": h.subsection,
                    "region": h.region,
                    "peril": h.peril,
                    "description": h.description,
                    "currency": currency,
                    "units": h.units,
                    "principal": h.principal,
                    "fx_rate": rate,
                    "principal_usd": principal_usd if h.units == "PRINCIPAL" else None,
                    "fair_value_usd": h.fair_value,
                    "xml_value_usd": x.value_usd if x else None,
                    "cost_usd": h.cost,
                    "price_pct": price,
                    "pct_nav": h.fair_value / nav * 100 if nav else None,
                    "acquisition_date": h.acquisition_date,
                    "maturity_date": h.maturity_date,
                    "coupon_index": h.coupon.index,
                    "spread_bps": h.coupon.spread_bps,
                    "fixed_rate_pct": h.coupon.fixed_rate_pct,
                    "current_rate_pct": h.current_rate_pct,
                    "coupon_parsed": h.coupon.parsed,
                    "fair_value_level": x.fair_value_level if x else None,
                    "footnotes": h.footnotes,
                    "match_method": m.method,
                    "match_score": m.score,
                    "bond_id_source": src,
                    "html_accession": html_acc,
                    "_cusip": x.cusip if x else None,
                    "_isin": x.isin if x else None,
                    "_deal_name": h.deal_name,
                    "_class": h.class_,
                }
            )

    hold = pd.DataFrame(holdings)
    return Frames(
        periods=pd.DataFrame(periods),
        filings=_filings_frame(manifest, parses),
        bonds=_bonds_frame(hold),
        holdings=hold.drop(columns=[c for c in hold.columns if c.startswith("_")]),
        bond_alias=pd.DataFrame(resolver.aliases(), columns=["alias_key", "bond_id", "n_obs"]),
        reconcile_issues=pd.DataFrame(
            issues, columns=["accession", "period_date", "side", "raw_text", "issue", "detail"]
        ),
    )


def _issue(acc, period, side, raw, issue, detail) -> tuple:
    return (acc, period, side, raw, issue, detail)


def _bonds_frame(hold: pd.DataFrame) -> pd.DataFrame:
    ordered = hold.sort_values(["bond_id", "period_date"])
    last = ordered.groupby("bond_id").tail(1).set_index("bond_id")
    agg = ordered.groupby("bond_id").agg(
        first_period=("period_date", "min"),
        last_period=("period_date", "max"),
        n_periods=("period_date", "nunique"),
        cusip=("_cusip", lambda s: next((v for v in s if v), None)),
        isin=("_isin", lambda s: next((v for v in s if v), None)),
    )
    out = agg.join(
        last[
            [
                "_deal_name",
                "_class",
                "description",
                "maturity_date",
                "currency",
                "coupon_index",
                "spread_bps",
                "region",
                "peril",
                "section",
            ]
        ]
    ).reset_index()
    out = out.rename(columns={"_deal_name": "deal_name", "_class": "class"})
    out["name_key"] = out["description"].map(name_key)
    out["id_source"] = out["bond_id"].map(_id_source)
    return out


def _id_source(bond_id: str) -> str:
    base = bond_id.split("~")[0]
    if valid_cusip(base):
        return "cusip"
    return "isin" if valid_isin(base) else "hash"


def _filings_frame(manifest: dict, parses: list[PeriodParse]) -> pd.DataFrame:
    used: dict[str, str] = {}
    superseded: set[str] = set()
    for p in manifest["periods"]:
        if p["xml"]:
            used[p["xml"]["accession"]] = "xml"
        if p["html"]:
            used.setdefault(p["html"]["accession"], "html")
        for fb in p.get("html_fallbacks", []):
            used.setdefault(fb["accession"], "fallback")
        superseded.update(p.get("superseded", []))
    xml_facts = {pp.xml_ref["accession"]: pp.nport for pp in parses if pp.xml_ref and pp.nport}
    now = datetime.now(UTC).replace(tzinfo=None)
    rows = []
    for f in manifest["filings"]:
        n = xml_facts.get(f["accession"])
        rows.append(
            {
                "accession": f["accession"],
                "cik": f["cik"],
                "form_type": f["form_type"],
                "filed_date": date.fromisoformat(f["filed_date"]),
                "period_date": date.fromisoformat(f["period_date"]),
                "series_id": (n.series_id or n.series_lei) if n else None,
                "is_amendment": f["form_type"].endswith("/A"),
                "superseded": f["accession"] in superseded,
                "used_as": used.get(f["accession"]),
                "net_assets_usd": n.net_assets if n else None,
                "total_assets_usd": n.total_assets if n else None,
                "source_url": (
                    f"https://www.sec.gov/Archives/edgar/data/{int(f['cik'])}/"
                    f"{f['accession'].replace('-', '')}/{f['primary_document'].split('/')[-1]}"
                ),
                "ingested_at": now,
            }
        )
    return pd.DataFrame(rows)


# ---- load ------------------------------------------------------------------------------------------
def _insert(con: duckdb.DuckDBPyConnection, table: str, df: pd.DataFrame) -> None:
    if df.empty:
        return
    cols = [c[0] for c in con.execute(f"SELECT * FROM {table} LIMIT 0").description]
    df = df[[c for c in cols if c in df.columns]]
    con.register("_df", df)
    con.execute(f"INSERT INTO {table} ({', '.join(df.columns)}) SELECT {', '.join(df.columns)} FROM _df")
    con.unregister("_df")


def _delete_keys(con, table: str, key: str, values) -> None:
    vals = pd.DataFrame({key: list(pd.unique(pd.Series(list(values))))})
    if vals.empty:
        return
    con.register("_keys", vals)
    con.execute(f"DELETE FROM {table} WHERE {key} IN (SELECT {key} FROM _keys)")
    con.unregister("_keys")


def load_frames(con: duckdb.DuckDBPyConnection, f: Frames) -> dict[str, int]:
    """Idempotent upsert of all frames in one transaction. Returns row counts per table."""
    init_schema(con)
    periods = f.periods["period_date"]
    con.execute("BEGIN TRANSACTION")
    try:
        for table in ("holdings", "reconcile_issues", "periods"):
            _delete_keys(con, table, "period_date", periods)
        _delete_keys(con, "bonds", "bond_id", f.bonds["bond_id"])
        _delete_keys(con, "filings", "accession", f.filings["accession"])
        _delete_keys(con, "bond_alias", "alias_key", f.bond_alias["alias_key"])
        _insert(con, "periods", f.periods)
        _insert(con, "filings", f.filings)
        _insert(con, "bonds", f.bonds)
        _insert(con, "holdings", f.holdings)
        _insert(con, "bond_alias", f.bond_alias)
        _insert(con, "reconcile_issues", f.reconcile_issues)
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {
        t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("filings", "periods", "bonds", "holdings", "bond_alias", "reconcile_issues")
    }
