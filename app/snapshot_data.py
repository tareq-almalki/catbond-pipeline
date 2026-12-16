"""Shared data access and chart helpers for the dashboard. Reads only app/snapshot (no warehouse needed)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd
import streamlit as st

APP_DIR = Path(__file__).resolve().parent
SNAPSHOT = APP_DIR / "snapshot"
SRC = APP_DIR.parent / "src"
if str(SRC) not in sys.path:  # use the repo's package without installing it (Streamlit Community Cloud)
    sys.path.insert(0, str(SRC))

GROUP_LABELS = {
    "treated": "US windstorm / multiperil",
    "us_other": "US flood & other",
    "control": "Earthquake & non-US",
    "unclassified": "Unclassified (v1 does not know the bond)",
}
FUNDS = SNAPSHOT / "funds"  # other funds, from the market marts (python -m catbond.pipeline fund <id>)
STONE_RIDGE = "CIK1581005"


# Streamlit Cloud pulls new snapshots into the running app without restarting it, so caches are keyed on the
# file's modification time and size as well as its path: a refreshed file is read again.
def stamp(path: Path) -> tuple[int, int]:
    s = path.stat()
    return s.st_mtime_ns, s.st_size


@st.cache_data(max_entries=200, show_spinner=False)
def _parquet(path: str, version: tuple[int, int]) -> pd.DataFrame:
    return pd.read_parquet(path)


@st.cache_data(max_entries=50, show_spinner=False)
def _json(path: str, version: tuple[int, int]) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def read_parquet(path: Path) -> pd.DataFrame:
    return _parquet(str(path), stamp(path))


def read_json(path: Path) -> dict:
    return _json(str(path), stamp(path))


def table(name: str) -> pd.DataFrame:
    return read_parquet(SNAPSHOT / f"{name}.parquet")


def meta() -> dict:
    return read_json(SNAPSHOT / "meta.json")


def qlabel(ts) -> str:
    return pd.Timestamp(ts).strftime("%Y-%m-%d")


def period_labels() -> list[str]:
    return [qlabel(p) for p in sorted(table("periods").period_date.unique())]


def usd_m(x: float) -> str:
    return f"{'−' if x < 0 else ''}${abs(x) / 1e6:,.1f}m"


def with_label(df: pd.DataFrame, col: str = "period_date", out: str = "quarter") -> pd.DataFrame:
    return df.assign(**{out: pd.to_datetime(df[col]).dt.strftime("%Y-%m")})


def line_spec(df: pd.DataFrame, x: str, series: dict[str, str], y_name: str, fmt: str, **extra) -> dict:
    """Line chart over a category x-axis; ``series`` maps column -> legend name."""
    spec = {
        "tooltip": {"trigger": "axis", "valueFormatter": fmt},
        "dataset": {"source": df[[x, *series]]},
        "xAxis": {"type": "category"},
        "yAxis": {"type": "value", "name": y_name},
        "grid": {"left": 60, "right": 20, "top": 40, "bottom": 40},
        "series": [
            {"type": "line", "name": name, "encode": {"x": x, "y": col}, "showSymbol": len(df) < 40}
            for col, name in series.items()
        ],
    }
    if len(series) > 1:
        spec["legend"] = {"top": 0}
    spec.update(extra)
    return spec


def stacked_share_spec(long: pd.DataFrame, cat: str, value: str, top_n: int, y_name: str) -> dict:
    """Stacked area of shares over time; categories beyond ``top_n`` fold into "Other" (fixed order)."""
    order = long.groupby(cat)[value].sum().sort_values(ascending=False).index.tolist()
    keep = [c for c in order if c != "Other"][:top_n]  # a native "Other" joins the folded remainder
    folded = long.assign(**{cat: long[cat].where(long[cat].isin(keep), "Other")})
    wide = folded.pivot_table(index="quarter", columns=cat, values=value, aggfunc="sum").fillna(0.0)
    cols = [c for c in [*keep, "Other"] if c in wide.columns]
    wide = wide[cols].reset_index()
    return {
        "tooltip": {"trigger": "axis", "valueFormatter": "%.1f%"},
        "legend": {"top": 0},
        "dataset": {"source": wide},
        "xAxis": {"type": "category", "boundaryGap": False},
        "yAxis": {"type": "value", "name": y_name, "max": 100},
        "grid": {"left": 55, "right": 20, "top": 50, "bottom": 40},
        "series": [
            {
                "type": "line",
                "name": c,
                "stack": "share",
                "areaStyle": {},
                "showSymbol": False,
                "lineStyle": {"width": 1},
                "encode": {"x": "quarter", "y": c},
            }
            for c in cols
        ],
    }


def fund_names() -> dict[str, str]:
    """Fund key -> name: Stone Ridge (v1's snapshot) first, then every fund in app/snapshot/funds/."""
    names = {STONE_RIDGE: "Stone Ridge Reinsurance Risk Premium Interval Fund"}
    for path in sorted(FUNDS.glob("*/meta.json")) if FUNDS.is_dir() else []:
        names[path.parent.name] = read_json(path)["name"]
    return names


def fund_table(key: str, name: str) -> pd.DataFrame:
    return read_parquet(FUNDS / key / f"{name}.parquet")


def fund_meta(key: str) -> dict:
    return read_json(FUNDS / key / "meta.json")
