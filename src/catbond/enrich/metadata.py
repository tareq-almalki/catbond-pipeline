"""Deal metadata: load the hand-curated CSV, match it to bonds, report coverage, build the worklist.

``data/reference/deal_metadata.csv`` has one row per deal class (or per deal, with ``class`` blank, for
deal-wide facts such as sponsor and trigger). Every row carries a ``source_url``; rows proposed by the
assistant have ``verified=false`` until a human checks them. Values are never estimated: a field that
the source does not state stays blank.

Matching (``bond_metadata``): the CSV ``deal_key`` = ``name_key("<deal_name> Class <class>")`` is compared
with the ``name_key`` of every description a bond had in any period:

* ``exact``  same key;
* ``fuzzy``  rapidfuzz token-set ratio ≥ 95, the same class, and identical tokens containing digits
  (series ``2025-1`` vs ``2026-1`` differ by one character, so similarity alone would pair them);
* ``deal``   a class-blank row whose deal name matches the bond's deal name (sponsor / trigger only).
"""

from __future__ import annotations

import logging
from datetime import date
from pathlib import Path

import duckdb
import pandas as pd
from rapidfuzz import fuzz

from catbond import config
from catbond.normalize.names import name_key, split_class

log = logging.getLogger(__name__)

METADATA_CSV = config.REFERENCE_DIR / "deal_metadata.csv"
WORKLIST_CSV = config.REFERENCE_DIR / "metadata_worklist.csv"
CSV_COLUMNS = [
    "deal_name",
    "class",
    "sponsor",
    "trigger_type",
    "expected_loss_pct",
    "attachment_prob_pct",
    "exhaustion_prob_pct",
    "issue_size_usd",
    "issue_date",
    "covered_area",
    "source_url",
    "source_method",
    "verified",
    "notes",
]
TRIGGER_TYPES = {"indemnity", "industry_index", "parametric", "modeled_loss", "mixed"}
FUZZY_MIN = 95


def _present(value) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _numeric_tokens(key: str) -> set[str]:
    return {t for t in key.split() if any(ch.isdigit() for ch in t)}


def deal_key(deal_name: str, class_: str | None) -> str:
    cls = class_.strip() if _present(class_) else ""
    return name_key(f"{deal_name} Class {cls}" if cls else deal_name)


def read_metadata_csv(path: Path = METADATA_CSV) -> pd.DataFrame:
    if not path.is_file():
        return pd.DataFrame(columns=["deal_key", *CSV_COLUMNS])
    df = pd.read_csv(path, dtype=object, keep_default_na=False)
    df = df.map(lambda v: v.strip() if _present(v) else None)
    missing = [c for c in CSV_COLUMNS if c not in df.columns]
    if missing:
        raise ValueError(f"{path.name} lacks columns {missing}")
    problems = []
    for i, r in df.iterrows():
        if not _present(r["source_url"]) or not r["source_url"].startswith("http"):
            problems.append(f"row {i + 2}: missing source_url")
        if _present(r["trigger_type"]) and r["trigger_type"] not in TRIGGER_TYPES:
            problems.append(f"row {i + 2}: trigger_type {r['trigger_type']!r} not in {sorted(TRIGGER_TYPES)}")
    if problems:
        raise ValueError("deal_metadata.csv: " + "; ".join(problems))
    for col in ("expected_loss_pct", "attachment_prob_pct", "exhaustion_prob_pct", "issue_size_usd"):
        df[col] = pd.to_numeric(df[col])
    df["verified"] = df["verified"].map(lambda v: _present(v) and v.lower() in ("true", "1", "yes"))
    df["issue_date"] = pd.to_datetime(df["issue_date"]).dt.date
    df.insert(0, "deal_key", [deal_key(d, c) for d, c in zip(df.deal_name, df["class"], strict=True)])
    dup = df.deal_key[df.deal_key.duplicated()]
    if len(dup):
        raise ValueError(f"deal_metadata.csv: duplicate deal/class rows {sorted(set(dup))}")
    return df


def match_bonds(bond_names: pd.DataFrame, meta: pd.DataFrame) -> pd.DataFrame:
    """``bond_names``: bond_id, description (one row per distinct description). Returns bond_metadata rows."""
    if meta.empty or bond_names.empty:
        return pd.DataFrame(columns=["bond_id", "deal_key", "match_method", "match_score"])
    has_class = meta["class"].map(_present)
    class_rows = meta[has_class]
    deal_rows = meta[~has_class]
    by_key = dict(zip(class_rows.deal_key, class_rows.deal_key, strict=True))
    deal_by_key = {name_key(d): k for d, k in zip(deal_rows.deal_name, deal_rows.deal_key, strict=True)}
    class_of = dict(zip(class_rows.deal_key, class_rows["class"].str.upper(), strict=True))

    best: dict[str, tuple[int, str, str, float]] = {}  # bond_id -> (rank, deal_key, method, score)
    for bond_id, desc in bond_names[["bond_id", "description"]].itertuples(index=False):
        key = name_key(desc)
        deal, cls = split_class(desc)
        candidates: list[tuple[int, str, str, float]] = []
        if key in by_key:
            candidates.append((0, by_key[key], "exact", 100.0))
        else:
            for mk in by_key:
                if cls and class_of.get(mk) == cls.upper() and _numeric_tokens(mk) == _numeric_tokens(key):
                    s = fuzz.token_set_ratio(key, mk)
                    if s >= FUZZY_MIN:
                        candidates.append((1, mk, "fuzzy", float(s)))
        dk = deal_by_key.get(name_key(deal))
        if dk:
            candidates.append((2, dk, "deal", 100.0))
        for c in candidates:
            if bond_id not in best or (c[0], -c[3]) < (best[bond_id][0], -best[bond_id][3]):
                best[bond_id] = c
    return pd.DataFrame(
        [(b, k, m, s) for b, (_, k, m, s) in best.items()],
        columns=["bond_id", "deal_key", "match_method", "match_score"],
    )


def load_metadata(con: duckdb.DuckDBPyConnection, path: Path = METADATA_CSV) -> dict[str, int]:
    """Replace deal_metadata and bond_metadata from the CSV (idempotent)."""
    meta = read_metadata_csv(path)
    names = con.execute(
        "SELECT DISTINCT bond_id, description FROM holdings WHERE section = 'EVENT LINKED BONDS'"
    ).df()
    mapping = match_bonds(names, meta)
    con.execute("BEGIN TRANSACTION")
    try:
        con.execute("DELETE FROM bond_metadata")
        con.execute("DELETE FROM deal_metadata")
        cols = [c[0] for c in con.execute("SELECT * FROM deal_metadata LIMIT 0").description]
        if not meta.empty:
            con.register("_m", meta[[c for c in cols if c in meta.columns]])
            present = ", ".join(c for c in cols if c in meta.columns)
            con.execute(f"INSERT INTO deal_metadata ({present}) SELECT * FROM _m")
            con.unregister("_m")
        if not mapping.empty:
            con.register("_bm", mapping)
            con.execute(
                "INSERT INTO bond_metadata SELECT bond_id, deal_key, match_method, match_score FROM _bm"
            )
            con.unregister("_bm")
        con.execute("COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    bond_deals = {name_key(split_class(d)[0]) for d in names.description}
    used = set(mapping.deal_key)
    unmatched = sorted(
        k
        for k, cls, deal in zip(meta.deal_key, meta["class"], meta.deal_name, strict=True)
        if k not in used and (_present(cls) or name_key(deal) not in bond_deals)
    )
    if unmatched:
        log.warning("metadata rows matching no bond: %s", unmatched)
    return {"metadata_rows": len(meta), "bonds_matched": len(mapping), "rows_unmatched": len(unmatched)}


def coverage(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """Per period: % of the cat bond book (by fair value) with any metadata, with EL, with trigger type."""
    return con.execute(
        """
        SELECT period_date,
               SUM(fair_value_usd) AS book_usd,
               100.0 * SUM(CASE WHEN NOT metadata_missing THEN fair_value_usd ELSE 0 END)
                 / SUM(fair_value_usd) AS pct_any,
               100.0 * SUM(CASE WHEN expected_loss_pct IS NOT NULL THEN fair_value_usd ELSE 0 END)
                 / SUM(fair_value_usd) AS pct_el,
               100.0 * SUM(CASE WHEN trigger_type IS NOT NULL THEN fair_value_usd ELSE 0 END)
                 / SUM(fair_value_usd) AS pct_trigger,
               100.0 * SUM(CASE WHEN metadata_verified THEN fair_value_usd ELSE 0 END)
                 / SUM(fair_value_usd) AS pct_verified
        FROM v_catbond_holdings GROUP BY 1 ORDER BY 1
        """
    ).df()


def build_worklist(con: duckdb.DuckDBPyConnection, latest: date | None = None) -> pd.DataFrame:
    """Bonds needing metadata: the latest book by value, then Jul-2022 US windstorm / multiperil bonds."""
    latest = latest or con.execute("SELECT MAX(period_date) FROM periods").fetchone()[0]
    df = con.execute(
        f"""
        WITH latest AS (
          SELECT bond_id, description, deal_name, class, region, peril, fair_value_usd,
                 'latest_book' AS reason, period_date
          FROM v_catbond_holdings WHERE period_date = DATE '{latest}'
        ), ian AS (
          SELECT bond_id, description, deal_name, class, region, peril, fair_value_usd,
                 'ian_pre_us_wind_multiperil' AS reason, period_date
          FROM v_catbond_holdings
          WHERE period_date = DATE '2022-07-31' AND region = 'United States'
            AND peril IN ('Windstorm', 'Multiperil')
        )
        SELECT u.*, NOT v.metadata_missing AS has_metadata, v.expected_loss_pct IS NOT NULL AS has_el
        FROM (SELECT * FROM latest UNION ALL SELECT * FROM ian) u
        JOIN v_catbond_holdings v ON v.bond_id = u.bond_id AND v.period_date = u.period_date
        ORDER BY u.reason DESC, u.fair_value_usd DESC
        """
    ).df()
    total = df[df.reason == "latest_book"].fair_value_usd.sum()
    df["pct_latest_book"] = (100 * df.fair_value_usd / total).where(df.reason == "latest_book")
    return df
