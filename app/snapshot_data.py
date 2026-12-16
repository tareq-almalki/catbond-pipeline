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


def line_spec(
    df: pd.DataFrame,
    x: str,
    series: dict[str, str],
    y_name: str,
    fmt: str,
    events: list[tuple[str, str]] | None = None,
    **extra,
) -> dict:
    """Line chart over a category x-axis; ``series`` maps column -> legend name. One series gets a soft area
    and its latest value at the line's end; several get a legend. ``events`` mark ``(category, label)``."""
    single = len(series) == 1
    single_extra = {
        "areaStyle": {"opacity": 0.12},
        "endLabel": {"show": True, "formatter": fmt, "fontWeight": 600},
    }
    spec: dict = {
        "tooltip": {"trigger": "axis", "valueFormatter": fmt},
        "dataset": {"source": df[[x, *series]]},
        "xAxis": {"type": "category", "boundaryGap": False},
        "yAxis": {"type": "value", "name": y_name},
        "series": [
            {
                "type": "line",
                "name": name,
                "encode": {"x": x, "y": col},
                **(single_extra if single else {}),
            }
            for col, name in series.items()
        ],
    }
    if single:
        spec["grid"] = {"right": 64}
    else:
        spec["legend"] = {"top": 0}
    if events:
        spec["series"][0]["markLine"] = event_lines(events)
    spec.update(extra)
    return spec


def event_lines(events: list[tuple[str, str]]) -> dict:
    """Dashed vertical markers at category x values, labelled at the top."""
    return {
        "silent": True,
        "symbol": "none",
        "lineStyle": {"type": "dashed", "width": 1, "color": "#8a949e"},
        "label": {"position": "end", "formatter": "{b}", "color": "#8a949e", "fontSize": 11},
        "data": [{"xAxis": at, "name": label} for at, label in events],
    }


def ian_marker(categories: pd.Series | list[str]) -> list[tuple[str, str]]:
    """Hurricane Ian (landfall 2022-09-28) at the first "%Y-%m" category on or after landfall, if any."""
    after = sorted(c for c in categories if c >= "2022-09")
    return [(after[0], "Hurricane Ian")] if after and after[0] <= "2023-01" else []


def _merge(base: dict, over: dict) -> dict:
    """``over`` wins; nested dicts merge."""
    out = dict(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def _axes(spec: dict, key: str) -> list[dict]:
    ax = spec.get(key)
    return ax if isinstance(ax, list) else [ax] if isinstance(ax, dict) else []


def styled(spec: dict) -> dict:
    """The shared chart look (same as the directory site's): recessive grid and axes, 2px lines without
    markers, a crosshair tooltip, bars rounded at their data end, a compact legend top left. Colours stay
    with the app theme (light and dark). Anything the spec sets itself wins."""
    spec = dict(spec)
    x_named = any(a.get("type") == "value" and a.get("name") for a in _axes(spec, "xAxis"))
    spec["grid"] = _merge(
        {
            "left": 8,
            "right": 20,
            "top": 56 if "legend" in spec else 28,
            "bottom": 30 if x_named else 8,
            "containLabel": True,
        },
        spec.get("grid", {}),
    )
    if "legend" in spec:
        spec["legend"] = _merge(
            {"top": 0, "left": 0, "icon": "roundRect", "itemWidth": 14, "itemHeight": 4, "itemGap": 16},
            spec["legend"],
        )
    tip = spec.get("tooltip")
    if isinstance(tip, dict) and tip.get("trigger") == "axis":
        kind = "shadow" if any(s.get("type") == "bar" for s in spec.get("series", [])) else "line"
        spec["tooltip"] = _merge({"axisPointer": {"type": kind}}, tip)
    horizontal = any(a.get("type") == "category" for a in _axes(spec, "yAxis"))
    for key in ("xAxis", "yAxis"):
        styled_axes = []
        for ax in _axes(spec, key):
            if ax.get("type") == "value":
                ax = _merge(
                    {
                        "axisLine": {"show": False},
                        "axisTick": {"show": False},
                        "splitLine": {"lineStyle": {"opacity": 0.55}},
                        **(
                            {"nameTextStyle": {"align": "left"}}
                            if key == "yAxis"
                            else {"nameLocation": "middle", "nameGap": 28}
                        ),
                    },
                    ax,
                )
            elif ax.get("type") == "category":
                quiet = {"axisTick": {"alignWithLabel": True}, "axisLine": {"lineStyle": {"opacity": 0.6}}}
                ax = _merge(quiet, ax)
            styled_axes.append(ax)
        if styled_axes:
            spec[key] = styled_axes if isinstance(spec[key], list) else styled_axes[0]
    source = spec.get("dataset", {}).get("source")
    series = []
    for s in spec.get("series", []):
        kind = s.get("type")
        if kind == "line":
            many = len(source) > 16 if isinstance(source, pd.DataFrame) else len(s.get("data", [])) > 16
            base = {"lineStyle": {"width": 2}, "symbol": "circle", "symbolSize": 6, "showSymbol": not many}
            if "stack" in s:  # stacked shares: solid fills, no outline
                base = {"lineStyle": {"width": 0}, "symbol": "none", "areaStyle": {"opacity": 0.9}}
            s = _merge(base, s)
        elif kind == "bar":
            col = s.get("encode", {}).get("x" if horizontal else "y")
            mixed = isinstance(source, pd.DataFrame) and col in source and (source[col] < 0).any()
            end = [0, 4, 4, 0] if horizontal else [4, 4, 0, 0]
            s = _merge({"barMaxWidth": 28, "itemStyle": {"borderRadius": 2 if mixed else end}}, s)
        elif kind == "scatter":
            s = _merge({"itemStyle": {"opacity": 0.75}}, s)
        series.append(s)
    if series:
        spec["series"] = series
    return spec


def chart(spec: dict, **kwargs) -> None:
    """``st.echarts_chart`` with the shared look (``styled``)."""
    st.echarts_chart(styled(spec), **kwargs)


def stacked_share_spec(long: pd.DataFrame, cat: str, value: str, top_n: int, y_name: str) -> dict:
    """Stacked area of shares over time; categories beyond ``top_n`` fold into "Other" (fixed order)."""
    order = long.groupby(cat)[value].sum().sort_values(ascending=False).index.tolist()
    keep = [c for c in order if c != "Other"][:top_n]  # a native "Other" joins the folded remainder
    folded = long.assign(**{cat: long[cat].where(long[cat].isin(keep), "Other")})
    wide = folded.pivot_table(index="quarter", columns=cat, values=value, aggfunc="sum").fillna(0.0)
    cols = [c for c in [*keep, "Other"] if c in wide.columns]
    wide = wide[cols].reset_index()
    return {
        "tooltip": {"trigger": "axis", "valueFormatter": "%.1f%%"},
        "legend": {"top": 0},
        "dataset": {"source": wide},
        "xAxis": {"type": "category", "boundaryGap": False},
        "yAxis": {"type": "value", "name": y_name, "max": 100},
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
