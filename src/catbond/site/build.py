"""Build the static cat bond directory in ``site/`` (Phase 12; METHODOLOGY.md §11.8).

``python -m catbond.pipeline site`` reads only committed files: the market marts and Phase 13's analytics in
``data/market/``, Phase 11's fund pipeline (run per fund on the same marts), ``data/reference/`` and
METHODOLOGY.md. It writes plain HTML, CSS, a little JavaScript and JSON; links are relative, so the site works
from any folder or a GitHub Pages project path, and needs no server or network.

Pages: home, browse (bond table with filters kept in URL parameters), one page per bond and per fund,
pricing (margins and spreads over time), compare (two to four funds), alerts, methodology (from
METHODOLOGY.md) and sources (every data set and filing used). Deal metadata appears only from
``deal_metadata.csv`` rows with ``verified=true``.
"""

from __future__ import annotations

import json
import logging
import math
import shutil
from datetime import UTC, datetime
from html import escape
from pathlib import Path

import pandas as pd
from jinja2 import Environment, FileSystemLoader, select_autoescape

from catbond import config
from catbond.market import analytics, ingest
from catbond.market.marts import PAR_PRICE_MAX
from catbond.market.pricing import MIN_BONDS
from catbond.site import charts
from catbond.site.markdown import to_html

log = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
SITE_DIR = config.ROOT / "site"
MARKET_DIR = config.DATA_DIR / "market"
UNCLASSIFIED = "Unclassified"
PRICING_PERILS = ("Windstorm", "Multiperil", "Earthquake")  # the perils with enough bonds for a median
PRICING_COLORS = ("#2563a6", "#d97706", "#9333ea")
FIRST_QUARTER = "2019q4"  # the first N-PORT data set (METHODOLOGY §11, fact F1)
EDGAR_FILING = "https://www.sec.gov/Archives/edgar/data/{cik}/{acc}/"
SEC_DATASETS_PAGE = "https://www.sec.gov/data-research/sec-markets-data/form-n-port-data-sets"


# ---- formatting ----------------------------------------------------------------------------------
def usd(v: float | None, unit: str = "m") -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "—"
    d = {"m": 1e6, "bn": 1e9}[unit]
    return f"{'−' if v < 0 else ''}${abs(v) / d:,.{1 if unit == 'm' else 2}f}{unit}"


def shown_maturity(h: pd.DataFrame, scheduled: pd.Series) -> pd.Series:
    """Each holding's maturity as fund pages show it (METHODOLOGY §11.5, as the dashboard).

    A fund that reports the final (extended) date gets the bond's scheduled one until that date passes,
    then the date it reports.
    """
    sched = pd.to_datetime(h.bond_key.map(scheduled))
    mat = pd.to_datetime(h.maturity_date)
    swap = (mat > sched + pd.Timedelta(days=31)) & (pd.to_datetime(h.report_date) <= sched)
    return mat.where(~swap, sched)


def last_report(hb: pd.DataFrame) -> pd.DataFrame:
    """Each fund's row from its latest report, indexed by fund_key.

    Not ``groupby().last()``: that takes the last non-null value of each column separately, so a price
    blanked in the latest report (§11.6) would show an older report's price."""
    return hb.sort_values("report_date").groupby("fund_key").tail(1).set_index("fund_key")


def num(v, fmt: str = "{:,.2f}") -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)) or v is pd.NaT:
        return "—"
    return fmt.format(v).replace("-", "−")  # a typographic minus, as in usd()


def _clean(d: dict) -> dict:
    """A record for a template: missing scalars (NaN, NaT) become None, so Jinja treats them as absent."""
    return {
        k: (
            None if not isinstance(v, list | tuple | dict) and pd.api.types.is_scalar(v) and pd.isna(v) else v
        )
        for k, v in d.items()
    }


def day(v) -> str:
    return "—" if v is None or pd.isna(v) else str(pd.Timestamp(v).date())


def month(v) -> str:
    return "—" if v is None or pd.isna(v) else pd.Timestamp(v).strftime("%Y-%m")


# ---- data ----------------------------------------------------------------------------------------
class Data:
    """The marts and analytics tables as DataFrames, with a label for each bond."""

    def __init__(self, market_dir: Path = MARKET_DIR):
        def read(name: str) -> pd.DataFrame:
            return pd.read_parquet(Path(market_dir) / f"{name}.parquet")

        def read_a(name: str) -> pd.DataFrame:
            return pd.read_parquet(Path(market_dir) / "analytics" / f"{name}.parquet")

        self.market_dir = Path(market_dir)
        self.h = read("mart_catbond_holding")
        self.b = read("mart_bond")
        self.f = read("mart_fund")
        self.fp = read("mart_fund_period")
        self.p = read("mart_period").sort_values("period", ignore_index=True)
        self.disp = read_a("dispersion_bond_month")
        self.disp_period = read_a("dispersion_by_period")
        self.ian_funds = read_a("ian_market_funds")
        self.ian_groups = read_a("ian_market_groups")
        self.flows = read_a("fund_flows")
        self.market_flows = read_a("market_flows")
        self.alerts = read_a("alerts")
        self.price_bond = read_a("pricing_bond_period")
        self.price_period = read_a("pricing_by_period")
        self.price_new = read_a("pricing_new_bond")
        self.price_year = read_a("pricing_new_by_year")
        self.price_excluded = read_a("pricing_spread_only_fund")
        self.summary = json.loads(
            (Path(market_dir) / "analytics" / "summary.json").read_text(encoding="utf-8")
        )
        b = self.b
        b["label"] = [
            f"{d} Class {c}"
            if isinstance(d, str) and isinstance(c, str)
            else d
            if isinstance(d, str)
            else t or n
            for d, c, t, n in zip(b.deal_name, b["class"], b.issuer_title, b.issuer_name, strict=True)
        ]
        b["region"] = b.region.fillna(UNCLASSIFIED)
        b["peril"] = b.peril.fillna(UNCLASSIFIED)
        self.f["name"] = self.f.series_name.fillna(self.f.registrant_name)
        self.latest = self.p[self.p.complete].period.max()
        self.h["par_price"] = self.h.price_pct.where(self.h.price_pct <= PAR_PRICE_MAX)


def verified_metadata(path: Path | None = None) -> pd.DataFrame:
    """Rows of deal_metadata.csv marked verified (none until a person checks them)."""
    md = pd.read_csv(path or config.REFERENCE_DIR / "deal_metadata.csv", dtype=str)
    return md[md.verified.str.strip().str.lower() == "true"]


# ---- pages ---------------------------------------------------------------------------------------
class Site:
    def __init__(self, data: Data, out: Path, fund_results: dict | None = None):
        self.d = data
        self.out = Path(out)
        self.env = Environment(
            loader=FileSystemLoader(HERE / "templates"),
            autoescape=select_autoescape(["html"]),
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self.env.filters |= {"usd": usd, "num": num, "day": day, "month": month}
        now = datetime.now(UTC)
        self.generated = now.strftime("%Y-%m-%d")
        self.generated_label = f"{now:%b} {now.day}, {now.year}"
        self.fund_results = fund_results or {}
        self.pages: list[Path] = []

    def render(self, template: str, path: str, **ctx) -> None:
        depth = path.count("/")
        target = self.out / path
        target.parent.mkdir(parents=True, exist_ok=True)
        html = self.env.get_template(template).render(
            root="../" * depth,
            generated=self.generated,
            generated_label=self.generated_label,
            latest=self.d.latest,
            page=path,
            **ctx,
        )
        target.write_text(html, encoding="utf-8")
        self.pages.append(target)

    # -- shared bits
    def period_series(self) -> pd.DataFrame:
        p = self.d.p[self.d.p.complete]
        return p.assign(bn=p.catbond_usd / 1e9)

    def write_json(self, name: str, obj) -> None:
        (self.out / name).write_text(json.dumps(obj, separators=(",", ":"), default=str), encoding="utf-8")

    def market_prices(self) -> tuple[pd.DataFrame, dict, dict]:
        """All-bond price medians for complete periods, then the latest and the widest-spread one."""
        pp = self.d.price_period
        allb = pp[pp.complete & (pp.peril == "All")].sort_values("period", ignore_index=True)
        peak = allb.loc[allb.median_spread_at_mark_pct.idxmax()]
        return allb, allb.iloc[-1].to_dict(), peak.to_dict()

    # -- home
    def home(self) -> None:
        d, s = self.d, self.d.summary
        p = self.period_series()
        last = p.iloc[-1]
        chart_size = charts.line_chart(
            list(p.period),
            {"Cat bonds held by US funds": [round(v, 2) for v in p.bn]},
            "Cat bonds held by US registered funds, $bn",
            y_fmt=lambda v: f"${v:.1f}bn" if v else "$0",
            events=[("2022Q3", "Hurricane Ian")],
            tick_fmt=lambda v: f"${v:g}bn" if v else "$0",
        )
        chart_funds = charts.line_chart(
            list(p.period),
            {"Funds holding cat bonds": list(p.n_funds_holding)},
            "Funds holding cat bonds",
        )
        dp = d.disp_period[d.disp_period.complete.fillna(False)]
        chart_disp = charts.line_chart(
            list(dp.period),
            {"Mean gap between managers' marks": list(dp.mean_manager_range_pts)},
            "Mean gap between managers' marks for the same bond, price points",
            y_fmt=lambda v: f"{v:.2f}",
            tick_fmt=lambda v: f"{v:g}",
            events=[("2022Q3", "Hurricane Ian")],
        )
        ian_t = s["dispersion_ian"].get("treated", {})
        latest_alerts = d.alerts[d.alerts.period == d.latest].kind.value_counts().to_dict()
        self.render(
            "index.html",
            "index.html",
            last=last,
            n_periods=len(p),
            n_bonds_all=len(d.b),
            n_funds_all=len(d.f),
            chart_size=chart_size,
            chart_funds=chart_funds,
            chart_disp=chart_disp,
            disp=s["dispersion_all"],
            ian_t=ian_t,
            ian=s["ian_market"],
            ian_groups=d.ian_groups.set_index("group").to_dict("index"),
            latest_alerts=latest_alerts,
            price_now=self.market_prices()[1],
            price_peak=self.market_prices()[2],
            first_period=p.period.iloc[0],
        )

    # -- bonds
    def bond_rows(self) -> list[dict]:
        d = self.d
        cur = d.h[(d.h.period == d.latest) & d.h.latest_in_period]
        now = cur.groupby("bond_key").agg(n_now=("fund_key", "nunique"), usd_now=("value_usd", "sum"))
        b = d.b.merge(now, left_on="bond_key", right_index=True, how="left")
        margin = d.price_bond.sort_values("period").groupby("bond_key").margin_pct.last().to_dict()
        rows = []
        for r in b.itertuples():
            rows.append(
                {
                    "k": r.bond_key,
                    "n": r.label,
                    "i": r.issuer_name or "",
                    "r": r.region,
                    "p": r.peril,
                    "m": "" if pd.isna(r.maturity_date) else str(pd.Timestamp(r.maturity_date).year),
                    "c": None if r.bond_key not in margin else round(float(margin[r.bond_key]), 2),
                    "f": int(r.n_funds),
                    "fn": 0 if pd.isna(r.n_now) else int(r.n_now),
                    "v": 0.0 if pd.isna(r.usd_now) else round(float(r.usd_now), 2),
                    "a": r.first_period,
                    "z": r.last_period,
                }
            )
        return rows

    def browse(self) -> None:
        rows = self.bond_rows()
        self.write_json("bonds.json", rows)
        self.render(
            "bonds.html",
            "bonds.html",
            data=_inline_json(rows),
            inline_js=_site_js(),
            regions=sorted({r["r"] for r in rows}),
            perils=sorted({r["p"] for r in rows}),
            years=sorted({r["m"] for r in rows if r["m"]}),
            n=len(rows),
        )

    def bond_pages(self) -> None:
        d = self.d
        md = verified_metadata()
        names = d.f.set_index("fund_key").name.to_dict()
        hold = d.h.sort_values("report_date")
        by_bond = dict(tuple(hold.groupby("bond_key")))
        disp = dict(tuple(d.disp.groupby("bond_key")))
        price = d.price_bond.sort_values("period").drop_duplicates("bond_key", keep="last")
        price = {r["bond_key"]: _clean(r) for r in price.to_dict("records")}
        for r in d.b.itertuples():
            hb = by_bond.get(r.bond_key, hold.iloc[0:0])
            holders = (
                hb.groupby("fund_key")
                .agg(
                    reports=("report_date", "count"),
                    first=("report_date", "min"),
                    last=("report_date", "max"),
                )
                .join(last_report(hb)[["value_usd", "par_price", "fair_value_level"]])
                .sort_values(["last", "value_usd"], ascending=[False, False])
                .reset_index()
            )
            holders["name"] = holders.fund_key.map(names)
            # marks by fund over time: the funds with the most reports first (at most eight lines)
            months = sorted({month(x) for x in hb.report_date})
            series = {}
            for key in holders.sort_values("reports", ascending=False).fund_key.head(8):
                g = hb[hb.fund_key == key].assign(m=lambda x: x.report_date.map(month))
                mp = g.groupby("m").par_price.last()
                series[names.get(key, key)] = [
                    None if pd.isna(mp.get(m)) else float(mp.get(m)) for m in months
                ]
            marks = (
                charts.line_chart(
                    months,
                    series,
                    f"Price per 100 of par by fund: {r.label}",
                    y_fmt=lambda v: f"{v:g}",
                    y_zero=False,
                    connect=True,
                )
                if any(v is not None for s in series.values() for v in s)
                else '<p class="note">No price per 100 of par reported for this bond.</p>'
            )
            dd = disp.get(r.bond_key)
            spread_chart = ""
            if dd is not None and len(dd) >= 2:
                xm = [month(x) for x in dd.mark_month]
                spread_chart = charts.line_chart(
                    xm,
                    {"Highest mark": list(dd.max_price), "Lowest mark": list(dd.min_price)},
                    f"Highest and lowest fund marks in the same month: {r.label}",
                    y_fmt=lambda v: f"{v:g}",
                    y_zero=False,
                    band=True,
                )
            cls = d.b.loc[r.Index, "class"]
            cls = cls if isinstance(cls, str) else ""
            meta = md[md.deal_name.eq(r.deal_name) & md["class"].fillna("").eq(cls)]  # verified rows only
            self.render(
                "bond.html",
                f"bonds/{r.bond_key}.html",
                b=_clean(r._asdict()),
                cls=cls,
                past_scheduled=bool(pd.notna(r.maturity_date) and r.last_report_date > r.maturity_date),
                holders=holders.to_dict("records"),
                marks=marks,
                spread=None
                if dd is None
                else dd.sort_values("mark_month", ascending=False).to_dict("records"),
                spread_chart=spread_chart,
                metadata=meta.to_dict("records"),
                price=price.get(r.bond_key),
            )

    # -- pricing
    def pricing(self) -> None:
        d = self.d
        allb, now, peak = self.market_prices()
        periods = list(allb.period)
        pp = d.price_period[d.price_period.n_bonds >= MIN_BONDS]
        spread = {
            p: pp[pp.peril == p].set_index("period").median_spread_at_mark_pct.to_dict()
            for p in PRICING_PERILS
        }
        style = {
            "y_fmt": lambda v: f"{v:.2f}%",
            "tick_fmt": lambda v: f"{v:g}%",
            "events": [("2022Q3", "Hurricane Ian")],
            "palette": PRICING_COLORS,
        }
        chart_market = charts.line_chart(
            periods,
            {
                "Spread at funds' prices": list(allb.median_spread_at_mark_pct),
                "Coupon margin": list(allb.median_margin_pct),
            },
            "Median coupon margin and spread at funds' prices, % over the 3-month T-bill",
            **style,
        )
        chart_peril = charts.line_chart(
            periods,
            {p: [spread[p].get(q) for q in periods] for p in PRICING_PERILS},
            "Median spread at funds' prices by peril, % over the 3-month T-bill",
            **style,
        )
        uncl = d.price_period[
            (d.price_period.period == now["period"]) & (d.price_period.peril == UNCLASSIFIED)
        ]
        years = []
        for y, g in d.price_year.groupby("year"):
            rows = g.set_index("peril").to_dict("index")
            a = rows["All"]
            part = "" if a["last_period"].endswith("Q4") else f" to {a['last_period'][4:]}"
            years.append(
                {
                    "label": f"{y}{part}",
                    "n": a["n_bonds"],
                    "median": a["median_margin_pct"],
                    "p25": a["p25_margin_pct"],
                    "p75": a["p75_margin_pct"],
                    "perils": [
                        {"n": rows[p]["n_bonds"], "median": rows[p]["median_margin_pct"]}
                        if p in rows and rows[p]["n_bonds"] >= MIN_BONDS
                        else None
                        for p in PRICING_PERILS
                    ],
                }
            )
        newest = d.price_new[d.price_new.period == d.latest].drop(columns=["peril", "maturity_date"])
        newest = newest.merge(d.b[["bond_key", "label", "region", "peril", "maturity_date"]], on="bond_key")
        names = d.f.set_index("fund_key").name
        self.render(
            "pricing.html",
            "pricing.html",
            now=now,
            peak=peak,
            new_last=None
            if not years
            else {
                "label": years[-1]["label"],
                "median_margin_pct": years[-1]["median"],
                "n_bonds": years[-1]["n"],
            },
            chart_market=chart_market,
            chart_peril=chart_peril,
            n_unclassified=int(uncl.n_bonds.sum()),
            perils=PRICING_PERILS,
            years=years[::-1],
            newest=newest.sort_values("issue_margin_pct", ascending=False).to_dict("records"),
            excluded=[names.get(k, k) for k in d.price_excluded.fund_key],
            min_bonds=MIN_BONDS,
        )

    # -- funds
    def fund_list(self) -> None:
        f = self.d.f.sort_values(["latest_catbond_usd", "peak_catbond_usd"], ascending=False)
        self.render("funds.html", "funds.html", funds=[_clean(x) for x in f.to_dict("records")])

    def fund_pages(self) -> None:
        d = self.d
        ian = d.ian_funds.set_index("fund_key")
        bonds = d.b.set_index("bond_key")
        for r in d.f.itertuples():
            fp = d.fp[d.fp.fund_key == r.fund_key].sort_values("period")
            held = fp[fp.catbond_usd > 0]
            x = list(fp.period)
            chart_usd = charts.line_chart(
                x,
                {"Cat bonds": list(fp.catbond_usd / 1e6)},
                f"{r.name}: cat bonds held, $m",
                y_fmt=lambda v: f"${v:,.1f}m",
                tick_fmt=lambda v: f"${v:,.0f}m" if v >= 10 or v == 0 else f"${v:g}m",
            )
            chart_nav = charts.line_chart(
                x,
                {"% of net assets": list(fp.catbond_pct_nav)},
                f"{r.name}: cat bonds as % of net assets",
                y_fmt=lambda v: f"{v:.2f}%",
                tick_fmt=lambda v: f"{v:g}%",
            )
            last_period = held.period.max() if len(held) else None
            hl = d.h[(d.h.fund_key == r.fund_key) & (d.h.period == last_period) & d.h.latest_in_period]
            hl = hl.join(bonds[["label", "region", "peril"]], on="bond_key")
            hl["maturity_date"] = shown_maturity(hl, bonds.maturity_date)
            hl = hl.sort_values("value_usd", ascending=False)
            total = hl.value_usd.sum()
            peril = (
                (hl.groupby("peril").value_usd.sum() / total * 100).sort_values(ascending=False)
                if total
                else None
            )
            region = (
                (hl.groupby("region").value_usd.sum() / total * 100).sort_values(ascending=False)
                if total
                else None
            )
            classified = 100 - (peril.get(UNCLASSIFIED, 0.0) if peril is not None else 0.0)
            fl = d.flows[d.flows.fund_key == r.fund_key].sort_values("period", ascending=False)
            reports = fl.merge(fp[["period", "accessions"]], on="period", how="left")
            reports["filings"] = [
                [(a, EDGAR_FILING.format(cik=int(r.cik), acc=a.replace("-", ""))) for a in _accessions(x)]
                for x in reports.accessions
            ]
            res = self.fund_results.get(r.fund_key)
            self.render(
                "fund.html",
                f"funds/{r.fund_key}.html",
                f=_clean(r._asdict()),
                chart_usd=chart_usd,
                chart_nav=chart_nav,
                last_period=last_period,
                last_report=held.iloc[-1].to_dict() if len(held) else None,
                top=hl.head(15).to_dict("records"),
                n_holdings=len(hl),
                peril=charts.bar_list(list(peril.items())) if peril is not None else "",
                region=charts.bar_list(list(region.items())) if region is not None else "",
                classified=classified,
                reports=reports.to_dict("records"),
                ian=_clean(ian.loc[r.fund_key].to_dict()) if r.fund_key in ian.index else None,
                fund_meta=res.meta if res else None,
            )

    # -- compare
    def compare(self) -> None:
        d = self.d
        bonds = d.b.set_index("bond_key")
        periods = list(d.p.period)
        funds = []
        for r in d.f.sort_values("peak_catbond_usd", ascending=False).itertuples():
            fp = d.fp[d.fp.fund_key == r.fund_key].set_index("period")
            hl = d.h[(d.h.fund_key == r.fund_key) & (d.h.period == r.latest_period) & d.h.latest_in_period]
            total = hl.value_usd.sum()
            mix = (
                hl.join(bonds[["peril"]], on="bond_key")
                .groupby("peril")
                .value_usd.sum()
                .div(total)
                .mul(100)
                .round(1)
                if total
                else pd.Series(dtype=float)
            )
            funds.append(
                {
                    "k": r.fund_key,
                    "n": r.name,
                    "usd": [
                        None if p not in fp.index else round(float(fp.loc[p, "catbond_usd"]), 2)
                        for p in periods
                    ],
                    "nav": [
                        None
                        if p not in fp.index or pd.isna(fp.loc[p, "catbond_pct_nav"])
                        else round(float(fp.loc[p, "catbond_pct_nav"]), 3)
                        for p in periods
                    ],
                    "nb": [None if p not in fp.index else int(fp.loc[p, "n_bonds"]) for p in periods],
                    "lp": r.latest_period,
                    "mix": mix.to_dict(),
                    "bonds": sorted(hl.bond_key),
                }
            )
        data = {"periods": periods, "funds": funds}
        self.write_json("compare.json", data)
        self.render(
            "compare.html",
            "compare.html",
            funds=[(f["k"], f["n"]) for f in funds],
            data=_inline_json(data),
            inline_js=_site_js(),
        )

    # -- alerts
    def alerts_page(self) -> None:
        con = analytics.connect(self.d.market_dir)
        try:
            a = analytics.alerts(con, self.d.latest)
            text = analytics.digest(a, analytics.flows(con)["market_flows"])
        finally:
            con.close()
        body, _ = to_html(text.split("\n", 1)[1])  # the page has its own title
        counts = self.d.alerts.pivot_table(index="period", columns="kind", values="detail", aggfunc="count")
        counts = counts.fillna(0).astype(int).sort_index(ascending=False).reset_index()
        self.render(
            "alerts.html",
            "alerts.html",
            body=_link_bonds(body, set(self.d.b.bond_key)),
            counts=counts.to_dict("records"),
            period=self.d.latest,
        )

    # -- methodology and sources
    def methodology(self, md_path: Path | None = None) -> None:
        html, toc = to_html((md_path or config.ROOT / "METHODOLOGY.md").read_text(encoding="utf-8"))
        self.render("methodology.html", "methodology.html", body=html, toc=toc)

    def sources(self) -> None:
        d = self.d
        last_q = d.p.period.max().lower()
        quarters = []
        y, q = int(FIRST_QUARTER[:4]), int(FIRST_QUARTER[-1])
        while f"{y}q{q}" <= last_q:
            quarters.append((f"{y}q{q}", ingest.zip_url(f"{y}q{q}")))
            y, q = (y + 1, 1) if q == 4 else (y, q + 1)
        names = d.f.set_index("fund_key").name.to_dict()
        fp = d.fp[d.fp.catbond_usd > 0].sort_values(["fund_key", "report_date"])
        filings = [
            {
                "fund": names.get(r.fund_key, r.fund_key),
                "fund_key": r.fund_key,
                "date": day(r.report_date),
                "links": [
                    (a, EDGAR_FILING.format(cik=int(r.cik), acc=a.replace("-", "")))
                    for a in _accessions(r.accessions)
                ],
            }
            for r in fp.itertuples()
        ]
        tbill = json.loads((config.REFERENCE_DIR / "tbill_3m.json").read_text(encoding="utf-8"))
        self.render(
            "sources.html",
            "sources.html",
            quarters=quarters,
            filings=filings,
            tbill=tbill,
            datasets_page=SEC_DATASETS_PAGE,
        )

    def search_index(self) -> None:
        d = self.d
        items = [
            {
                "t": "bond",
                "k": r.bond_key,
                "n": r.label,
                "s": " ".join(
                    [
                        *list(r.cusips if r.cusips is not None else []),
                        *list(r.isins if r.isins is not None else []),
                        r.issuer_name or "",
                    ]
                ),
            }
            for r in d.b.itertuples()
        ] + [
            {"t": "fund", "k": r.fund_key, "n": r.name, "s": f"{r.cik} {r.series_id or ''}"}
            for r in d.f.itertuples()
        ]
        self.write_json("search.json", items)


def _site_js() -> str:
    """site.js inlined in the pages that need it to work at all (browse, compare), so they also work opened
    from a local folder, where browsers load no data files."""
    return (HERE / "static" / "site.js").read_text(encoding="utf-8").replace("</", "<\\/")


def _inline_json(obj) -> str:
    """JSON for a <script type="application/json"> block (``</`` escaped so it cannot close the tag)."""
    return json.dumps(obj, separators=(",", ":"), default=str).replace("</", "<\\/")


def _accessions(value) -> list[str]:
    if value is None or (isinstance(value, float) and math.isnan(value)):
        return []
    return [a for a in str(value).replace(";", ",").replace(" ", ",").split(",") if a]


def _link_bonds(html: str, keys: set[str]) -> str:
    """Link bond keys in the alerts digest's table cells to their pages."""
    import re

    return re.sub(
        r"<td>([A-Z0-9]{9,12})</td>",
        lambda m: (
            f'<td><a href="bonds/{m.group(1)}.html">{escape(m.group(1))}</a></td>'
            if m.group(1) in keys
            else m.group(0)
        ),
        html,
    )


def fund_results(market_dir: Path = MARKET_DIR, keys: list[str] | None = None) -> dict:
    """Phase 11's fund pipeline for each fund (meta: Ian windows, fields not in N-PORT, price counts)."""
    from catbond.market import fund

    out = {}
    funds = pd.read_parquet(Path(market_dir) / "mart_fund.parquet")
    for key in keys if keys is not None else list(funds.fund_key):
        try:
            out[key] = fund.run_fund(fund.resolve(key, market_dir), market_dir)
        except LookupError as e:  # a fund in the marts with no report holding a bond
            log.info("fund pipeline skipped %s: %s", key, e)
    return out


def build(out: Path = SITE_DIR, market_dir: Path = MARKET_DIR, with_funds: bool = True) -> dict[str, int]:
    """Build the whole site into ``out`` (emptied first). Returns page and file counts."""
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    (out / "assets").mkdir(parents=True)
    for f in (HERE / "static").iterdir():
        shutil.copy(f, out / "assets" / f.name)
    data = Data(market_dir)
    site = Site(data, out, fund_results(market_dir) if with_funds else None)
    site.home()
    site.browse()
    site.bond_pages()
    site.fund_list()
    site.fund_pages()
    site.pricing()
    site.compare()
    site.alerts_page()
    site.methodology()
    site.sources()
    site.search_index()
    (out / ".nojekyll").write_text("", encoding="utf-8")  # serve files as they are on GitHub Pages
    files = sum(1 for p in out.rglob("*") if p.is_file())
    return {"pages": len(site.pages), "files": files, "bonds": len(data.b), "funds": len(data.f)}
