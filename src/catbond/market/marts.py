"""Market marts: cat bond holdings, bonds, funds and periods, built from the screener's flagged holdings.

* **Bond identity** (``assign_bonds``): holdings that share an identifier are one bond. A CUSIP and an
  ISIN reported on the same holding are linked, and an ISIN whose middle nine characters are a CUSIP
  seen elsewhere is that CUSIP's bond (ISINs for US/Canadian and CINS numbers embed them). The linked
  groups are connected components. A holding with no identifier joins the bond whose holdings carry the
  same normalised name (v1's ``name_key``) and maturity, when exactly one does; otherwise it gets its
  own ``H…`` key, as in v1. The bond key is v1's ``bond_id`` for bonds v1 knows, else the group's only
  CUSIP, else the ISIN its holdings share (see ``assign_bonds``).
* **Period**: the calendar quarter of the report date (``2026Q3``). Funds file a public report for the
  last month of each fiscal quarter, so each fund has one report per calendar quarter; when a fund has
  two, period tables use the later one. A period is complete when the zips for its quarter and the
  next are loaded (reports are due 60 days after the month they cover).
* ``build_marts`` writes ``mart_holding_bond``, ``mart_catbond_holding``, ``mart_bond``, ``mart_fund``,
  ``mart_fund_period`` and ``mart_period``. ``export_marts`` writes them as parquet to ``data/market/``
  and the coverage and who-holds tables to ``output/market/``.

Rules and the evidence for them: METHODOLOGY.md §11.5.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

import duckdb
import pandas as pd

from catbond import config
from catbond.market import stage
from catbond.normalize.entities import valid_cusip, valid_isin
from catbond.normalize.names import name_key

log = logging.getLogger(__name__)

SQL_PATH = Path(__file__).with_name("marts.sql")
MART_TABLES = ("mart_catbond_holding", "mart_bond", "mart_fund", "mart_fund_period", "mart_period")
EXPORT_DIR = config.DATA_DIR / "market"
# The marts keep price_pct as filed (value / balance x 100). Readers that compare marks (fund pipeline, market
# analytics) treat a price above this as not a price per 100 of par. Up to screener v3 the marts held Sector
# Re V sidecar notes, whose balance is not their par ("prices" of 350 to 19,000); v4 drops them and nothing
# is above the limit now, so it is kept as a guard (METHODOLOGY §11.6).
PAR_PRICE_MAX = 150.0


# ---- bond identity -------------------------------------------------------------------------------
class _Groups:
    """Union-find over identifier nodes."""

    def __init__(self) -> None:
        self.parent: dict[str, str] = {}

    def add(self, node: str) -> None:
        self.parent.setdefault(node, node)

    def find(self, node: str) -> str:
        root = node
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[node] != root:  # path compression
            self.parent[node], node = root, self.parent[node]
        return root

    def union(self, a: str, b: str) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.parent[max(ra, rb)] = min(ra, rb)


# One fund appends the terms to the name: "KING MAX RE DAC CAT BOND 01/05/27   /" or "... CAT VAR RT ...".
_TERMS = re.compile(r"\s+CAT\s+(BOND|VAR RT)\s+\d{2}/\d{2}/\d{2}\s*/?\s*$", re.I)


def _hash_key(alias: str) -> str:
    return "H" + hashlib.sha1(alias.encode("utf-8")).hexdigest()[:12]


def _alias(title: str | None, issuer: str | None, maturity) -> str:
    when = maturity.isoformat() if maturity is not None and not pd.isna(maturity) else ""
    return f"{name_key(_TERMS.sub('', title or issuer or ''))}|{when}"


def _text(value) -> str | None:
    return None if value is None or (isinstance(value, float) and pd.isna(value)) else str(value)


def _ignored(cusip: str | None, isin: str | None) -> str | None:
    """A US or Canadian ISIN is ``country + CUSIP + check digit``. When it embeds a different CUSIP from
    the one reported beside it, one of the two is wrong: the CUSIP is ignored if its check digit fails and
    the ISIN's passes, otherwise the ISIN is. Returns ``"cusip"``, ``"isin"`` or None."""
    if not (cusip and isin and isin[:2] in ("US", "CA") and isin[2:11] != cusip):
        return None
    return "cusip" if not valid_cusip(cusip) and valid_isin(isin) else "isin"


def assign_bonds(holdings: pd.DataFrame, known: dict[str, str] | None = None) -> pd.DataFrame:
    """One bond key per holding.

    ``holdings`` has quarter, holding_id, cusip, isin, issuer_name, issuer_title, maturity_date and
    optionally fund_key. ``known`` maps an identifier (CUSIP, ISIN or v1 bond_id) to v1's bond_id. Returns
    quarter, holding_id, bond_key, id_method (``identifier``, ``name+maturity`` or ``name_only``) and
    ignored_id (``cusip`` or ``isin`` when the two contradicted each other, see ``_ignored``).

    The key of a group of linked identifiers: v1's bond_id when the group holds an identifier of a bond v1
    knows; else its only valid CUSIP; else, when funds report several CUSIP-field values (some report
    internal IDs there), the ISIN they share; else the most-reported identifier. "Most reported" counts
    distinct funds first, then holdings.
    """
    known = known or {}
    groups = _Groups()
    rows = list(holdings.itertuples(index=False))
    ids: list[tuple[str | None, str | None]] = []
    for r in rows:
        cusip, isin = _text(r.cusip), _text(r.isin)
        ignored = _ignored(cusip, isin)
        if ignored == "cusip":
            cusip = None
        elif ignored == "isin":
            isin = None
        ids.append((cusip, isin))
        if cusip:
            groups.add("C:" + cusip)
        if isin:
            groups.add("I:" + isin)
        if cusip and isin:
            groups.union("C:" + cusip, "I:" + isin)
    for node in list(groups.parent):
        if node.startswith("I:") and "C:" + node[4:13] in groups.parent:
            groups.union(node, "C:" + node[4:13])

    funds: dict[str, set] = defaultdict(set)
    count: Counter = Counter()
    members: dict[str, set[str]] = defaultdict(set)
    has_fund = "fund_key" in holdings.columns
    for r, (cusip, isin) in zip(rows, ids, strict=True):
        for node in ([f"C:{cusip}"] if cusip else []) + ([f"I:{isin}"] if isin else []):
            count[node] += 1
            funds[node].add(r.fund_key if has_fund else None)
            members[groups.find(node)].add(node)

    def reach(node: str) -> tuple[int, int]:
        return (len(funds[node]), count[node])

    def best(nodes) -> str:
        return min(nodes, key=lambda n: (-reach(n)[0], -reach(n)[1], n))[2:]

    key_of: dict[str, str] = {}
    for root, nodes in members.items():
        v1 = {}
        for n in nodes:
            if n[2:] in known:
                bid = known[n[2:]]
                v1[bid] = max(v1.get(bid, (0, 0)), reach(n))
        cusips = [n for n in nodes if n[0] == "C" and valid_cusip(n[2:])]
        isins = [n for n in nodes if n[0] == "I" and valid_isin(n[2:])]
        if v1:
            key_of[root] = min(v1, key=lambda b: (-v1[b][0], -v1[b][1], b))
        elif len(cusips) == 1:
            key_of[root] = cusips[0][2:]
        elif isins:
            key_of[root] = best(isins)
        else:
            key_of[root] = best(cusips or nodes)

    # Names: an identifier-less holding joins the one bond seen with the same name and maturity.
    alias_bonds: dict[str, set[str]] = defaultdict(set)
    out = []
    for r, (cusip, isin) in zip(rows, ids, strict=True):
        ignored = _ignored(_text(r.cusip), _text(r.isin))
        if cusip or isin:
            key = key_of[groups.find("C:" + cusip if cusip else "I:" + isin)]
            alias_bonds[_alias(_text(r.issuer_title), _text(r.issuer_name), r.maturity_date)].add(key)
            out.append([r.quarter, r.holding_id, key, "identifier", ignored])
        else:
            out.append([r.quarter, r.holding_id, None, None, ignored])
    for row, r in zip(out, rows, strict=True):
        if row[2] is None:
            alias = _alias(_text(r.issuer_title), _text(r.issuer_name), r.maturity_date)
            bonds = alias_bonds.get(alias, set())
            row[2:4] = (
                [next(iter(bonds)), "name+maturity"] if len(bonds) == 1 else [_hash_key(alias), "name_only"]
            )
    return pd.DataFrame(out, columns=["quarter", "holding_id", "bond_key", "id_method", "ignored_id"])


# ---- build ---------------------------------------------------------------------------------------
def _load_v1_bonds(con: duckdb.DuckDBPyConnection, v1_path: Path | None) -> int:
    """``ref_v1_bond``: v1's bonds with their labels (deal, class, region, peril, section). Columns a
    v1 warehouse lacks come out NULL; with no v1 warehouse the table is empty."""
    v1_path = Path(v1_path or config.WAREHOUSE_PATH)
    cols = ("bond_id", "cusip", "isin", "deal_name", "class", "region", "peril", "section")
    df = pd.DataFrame({c: pd.Series(dtype="object") for c in cols})
    if v1_path.is_file():
        v1 = duckdb.connect(str(v1_path), read_only=True)
        try:
            have = {
                r[0]
                for r in v1.execute(
                    "SELECT column_name FROM information_schema.columns WHERE table_name = 'bonds'"
                ).fetchall()
            }
            if have:
                select = ", ".join(c if c in have else f"NULL::VARCHAR AS {c}" for c in cols)
                df = v1.execute(f"SELECT {select} FROM bonds").df()
        finally:
            v1.close()
    else:
        log.warning("No v1 warehouse at %s: bonds get no deal, region or peril labels", v1_path)
    con.register("_v1b", df)
    con.execute(
        "CREATE OR REPLACE TABLE ref_v1_bond AS SELECT "
        + ", ".join(f"CAST({c} AS VARCHAR) AS {c}" for c in cols)
        + " FROM _v1b"
    )
    con.unregister("_v1b")
    return len(df)


def _load_periods(con: duckdb.DuckDBPyConnection) -> None:
    """``_loaded_quarter``: the zip quarters in the raw layer, for period completeness."""
    con.execute(
        "CREATE OR REPLACE TEMP TABLE _loaded_quarter AS "
        "SELECT DISTINCT UPPER(quarter) AS q FROM market_load_log"
    )


def build_marts(con: duckdb.DuckDBPyConnection, v1_path: Path | None = None) -> dict[str, int]:
    """Rebuild every mart from ``mart_screen`` (run ``market-screen`` first). Returns row counts."""
    if not con.execute(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_name = 'mart_screen'"
    ).fetchone()[0]:
        raise RuntimeError("mart_screen is missing: run market-screen first")
    t0 = time.perf_counter()
    flagged = con.execute(
        "SELECT quarter, holding_id, fund_key, cusip, isin, issuer_name, issuer_title, maturity_date "
        "FROM mart_screen WHERE flag ORDER BY quarter, holding_id"
    ).df()
    n_v1 = _load_v1_bonds(con, v1_path)
    known: dict[str, str] = {}
    for bond_id, cusip, isin in con.execute(
        "SELECT bond_id, cusip, isin FROM ref_v1_bond ORDER BY bond_id DESC"
    ).fetchall():
        for ident in (bond_id, cusip, isin):
            if ident:
                known[ident] = bond_id  # the lowest bond_id wins when two v1 bonds share an identifier
    bonds = assign_bonds(flagged, known)
    _load_periods(con)
    con.begin()
    try:
        con.register("_hb", bonds)
        con.execute("CREATE OR REPLACE TABLE mart_holding_bond AS SELECT * FROM _hb")
        con.unregister("_hb")
        for statement in stage.statements(SQL_PATH.read_text(encoding="utf-8")):
            con.execute(statement)
        con.commit()
    except Exception:
        con.rollback()
        raise
    counts = {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in MART_TABLES}
    counts["v1_bonds"] = n_v1
    log.info("marts built in %.1f s: %s", time.perf_counter() - t0, counts)
    return counts


# ---- outputs -------------------------------------------------------------------------------------
def coverage(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Funds × periods: cat bond value in $m (blank: no report that period; 0: reported, none held)."""
    df = con.execute(
        """
        SELECT f.series_name AS fund, f.fund_key, p.period, ROUND(p.catbond_usd / 1e6, 1) AS usd_m
        FROM mart_fund_period p JOIN mart_fund f USING (fund_key)
        """
    ).df()
    if df.empty:
        return df
    wide = df.pivot_table(index=["fund", "fund_key"], columns="period", values="usd_m", aggfunc="first")
    wide = wide.reindex(sorted(wide.columns), axis=1)
    order = wide.max(axis=1).sort_values(ascending=False).index
    return wide.loc[order].reset_index()


def who_holds(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Every fund holding cat bonds in every period, largest first."""
    return con.execute(
        """
        SELECT p.period, RANK() OVER (PARTITION BY p.period ORDER BY p.catbond_usd DESC) AS rank,
               f.series_name AS fund, f.registrant_name AS registrant, p.fund_key, p.cik,
               CAST(p.report_date AS VARCHAR) AS report_date,
               ROUND(p.catbond_usd / 1e6, 2) AS catbond_usd_m, ROUND(p.catbond_pct_nav, 2) AS pct_nav,
               p.n_bonds, ROUND(p.net_assets_usd / 1e6, 1) AS net_assets_usd_m
        FROM mart_fund_period p JOIN mart_fund f USING (fund_key)
        WHERE p.catbond_usd > 0
        ORDER BY p.period, rank, fund
        """
    ).df()


def write_outputs(con: duckdb.DuckDBPyConnection, out_dir: Path | None = None) -> Path:
    """Coverage and who-holds CSVs plus a markdown summary in ``output/market/``."""
    from catbond.pipeline import md_table

    out = Path(out_dir or config.MARKET_OUTPUT_DIR)
    out.mkdir(parents=True, exist_ok=True)
    cov = coverage(con)
    cov.to_csv(out / "catbond_coverage_by_period.csv", index=False)
    who = who_holds(con)
    who.to_csv(out / "who_holds_catbonds.csv", index=False)
    periods = con.execute(
        """
        SELECT period, CASE WHEN complete THEN 'yes' ELSE 'partial' END AS complete, n_funds_reporting,
               n_funds_holding, n_bonds, n_holdings, ROUND(catbond_usd / 1e9, 3) AS catbond_usd_bn,
               ROUND(100 * usd_known_to_v1 / NULLIF(catbond_usd, 0), 1) AS pct_value_stone_ridge_bonds,
               ROUND(100 * usd_classified / NULLIF(catbond_usd, 0), 1) AS pct_value_with_region
        FROM mart_period ORDER BY period
        """
    ).df()
    ident = con.execute(
        """
        SELECT b.id_method, COUNT(*) AS holdings, ROUND(SUM(s.value_usd) / 1e6, 1) AS usd_m
        FROM mart_holding_bond b JOIN mart_screen s USING (quarter, holding_id)
        GROUP BY 1 ORDER BY 2 DESC
        """
    ).df()
    latest = con.execute("SELECT MAX(period) FROM mart_period WHERE complete").fetchone()[0]
    top = who[who.period == latest].head(25) if latest else who.head(0)
    lines = [
        "# Cat bonds across all funds",
        "",
        "Built from the SEC's quarterly N-PORT data sets and the cat bond screener",
        "(METHODOLOGY.md §11.4–11.5). Period = calendar quarter of the report date. A period is partial",
        "when the zip for it or for the next quarter is not loaded, so not every fund's report for it is",
        "in yet.",
        "",
        "## Market by period",
        "",
        md_table(periods),
        "",
        "## How holdings were matched to bonds",
        "",
        md_table(ident),
        "",
        f"## Who holds cat bonds, {latest} (top 25 of {int((who.period == latest).sum())})"
        if latest
        else "## Who holds cat bonds",
        "",
        md_table(top.drop(columns=["period"])) if len(top) else "(no complete period)",
        "",
        "Every period: `who_holds_catbonds.csv`. Funds × periods: `catbond_coverage_by_period.csv`.",
        "",
    ]
    path = out / "market_catbonds.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


def export_marts(con: duckdb.DuckDBPyConnection, export_dir: Path | None = None) -> dict[str, int]:
    """Each mart as ``data/market/<table>.parquet`` (zstd), sorted so a rebuild gives the same file."""
    d = Path(export_dir or EXPORT_DIR)
    d.mkdir(parents=True, exist_ok=True)
    order = {
        "mart_catbond_holding": "period, fund_key, report_date, bond_key",
        "mart_bond": "bond_key",
        "mart_fund": "fund_key",
        "mart_fund_period": "fund_key, period",
        "mart_period": "period",
    }
    sizes = {}
    for table, by in order.items():
        path = d / f"{table}.parquet"
        con.execute(
            f"COPY (SELECT * FROM {table} ORDER BY {by}) TO '{path.as_posix()}' "
            "(FORMAT PARQUET, COMPRESSION ZSTD)"
        )
        sizes[table] = path.stat().st_size
    return sizes
