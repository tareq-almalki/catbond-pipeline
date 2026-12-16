"""The directory site (src/catbond/site/) built from a slice of the real marts, offline.

The marts are ``tests/fixtures/analytics_marts/`` (four funds around Hurricane Ian and in 2026Q1-Q2); Phase
13's
analytics are run on them first, as ``market-analytics`` does before ``site`` in a real build.
"""

from __future__ import annotations

import json
import re
import shutil

import pandas as pd
import pytest

from catbond import config, pipeline
from catbond.market import analytics
from catbond.site import build, charts, linkcheck
from catbond.site.markdown import to_html
from tests.conftest import FIXTURES

MARTS = FIXTURES / "analytics_marts"


@pytest.fixture(scope="module")
def site(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("site")
    market = tmp / "market"
    shutil.copytree(MARTS, market)
    analytics.write(analytics.run(market), market / "analytics", tmp / "out")
    out = tmp / "site"
    counts = build.build(out, market)
    return out, counts


def test_every_bond_and_fund_has_a_page(site):
    out, counts = site
    bonds = pd.read_parquet(MARTS / "mart_bond.parquet").bond_key
    funds = pd.read_parquet(MARTS / "mart_fund.parquet").fund_key
    assert counts["bonds"] == len(bonds) and counts["funds"] == len(funds) == 4
    assert all((out / "bonds" / f"{k}.html").is_file() for k in bonds)
    assert all((out / "funds" / f"{k}.html").is_file() for k in funds)
    for page in ("index", "bonds", "funds", "pricing", "compare", "alerts", "methodology", "sources"):
        assert (out / f"{page}.html").is_file(), page
    assert (out / ".nojekyll").is_file() and (out / "assets" / "site.css").is_file()


def test_links_resolve(site):
    out, _ = site
    rep = linkcheck.check(out)
    assert rep.broken == [], rep.broken[:5]
    assert rep.local > 1000
    hosts = {u.split("/")[2] for u in rep.external}
    assert hosts <= {"www.sec.gov", "fred.stlouisfed.org", "github.com"}


def test_bond_page_shows_holders_and_the_spread(site):
    out, _ = site
    # FloodSmart Re 2023-1 Class B (33975CAN5): Pioneer's two funds and Stone Ridge's high-yield fund mark it
    # apart (METHODOLOGY §11.7); Stone Ridge's interval fund never held it, so v1 has no region or peril
    html = (out / "bonds" / "33975CAN5.html").read_text(encoding="utf-8")
    assert "FloodSmart Re 2023-1 Class B" in html and "Unclassified" in html
    assert "Pioneer ILS Interval Fund" in html and "Stone Ridge High Yield" in html
    assert "Price spread between funds" in html and "<svg" in html
    assert "Deal terms" not in html  # hidden: no row of deal_metadata.csv is verified


def test_bond_page_shows_scheduled_and_final_maturity(site):
    out, _ = site
    # FloodSmart Re 2023-1 Class B: scheduled 2026-03-11, final 2030-03-11, held after that
    html = (out / "bonds" / "33975CAN5.html").read_text(encoding="utf-8")
    assert "Scheduled maturity</dt><dd>2026-03-11" in html and "held after this date" in html
    assert "Final maturity</dt><dd>2030-03-11" in html
    rows = json.loads((out / "bonds.json").read_text(encoding="utf-8"))
    assert next(r["m"] for r in rows if r["k"] == "33975CAN5") == "2026"


def test_fund_pages_show_the_scheduled_maturity_until_it_passes():
    sched = pd.Series(pd.to_datetime(["2026-03-11", "2026-03-11"]), index=["A", "B"])
    h = pd.DataFrame(
        {
            "bond_key": ["A", "A", "B", "B"],
            "report_date": pd.to_datetime(["2026-01-31", "2026-07-31", "2026-01-31", "2026-01-31"]),
            "maturity_date": pd.to_datetime(["2030-03-11", "2030-03-11", "2026-03-13", None]),
        }
    )
    shown = build.shown_maturity(h, sched)
    # before the scheduled date: the scheduled one; after it: the final date the fund reports;
    # within 31 days of the scheduled date, or missing: as reported
    assert shown.tolist()[:3] == list(pd.to_datetime(["2026-03-11", "2030-03-11", "2026-03-13"]))
    assert pd.isna(shown.iloc[3])


def test_fund_page_ties_to_the_marts(site):
    out, _ = site
    html = (out / "funds" / "CIK1581005.html").read_text(encoding="utf-8")
    fp = pd.read_parquet(MARTS / "mart_fund_period.parquet")
    last = fp[(fp.fund_key == "CIK1581005") & (fp.catbond_usd > 0)].sort_values("period").iloc[-1]
    assert build.usd(last.catbond_usd) in html
    assert "−$18.4m" in html  # Ian: v1's constant-holdings impact (METHODOLOGY §8, §11.7)
    assert "https://www.sec.gov/Archives/edgar/data/1581005/" in html
    assert "series nan" not in html.lower()


def test_browse_and_compare_carry_their_data(site):
    out, _ = site
    for page in ("bonds.html", "compare.html"):
        html = (out / page).read_text(encoding="utf-8")
        assert '<script type="application/json" id="data">' in html
        assert "var CB" in html  # works opened from a folder, without fetching files


def test_only_verified_metadata(tmp_path):
    src = (build.config.REFERENCE_DIR / "deal_metadata.csv").read_text(encoding="utf-8")
    p = tmp_path / "md.csv"
    p.write_text(src, encoding="utf-8")
    assert build.verified_metadata(p).empty  # none verified yet
    df = pd.read_csv(p, dtype=str)
    df.loc[0, "verified"] = "true"
    df.to_csv(p, index=False)
    assert len(build.verified_metadata(p)) == 1


def test_markdown_and_charts():
    html, toc = to_html(
        "## 1. A\n\nText with **bold**, `code` and <b>tags</b>.\n\n"
        "| a | b |\n|---|---|\n| 1 | 2 |\n\n- x\n  - y\n"
    )
    assert '<h2 id="1-a">' in html and "<strong>bold</strong>" in html and "&lt;b&gt;" in html
    assert "<table" in html and "<li>x<ul><li>y</li></ul></li>" in html
    assert toc == [(2, "1-a", "1. A")]
    assert charts._nice_ticks(0, 9.87) == [0, 2.5, 5.0, 7.5, 10.0]
    svg = charts.line_chart(["a", "b"], {"s": [1.0, None]}, "t")
    assert svg.startswith("<svg") and "<title>t</title>" in svg


def test_site_is_not_in_all():
    assert "site" not in pipeline.STAGES and "site" not in pipeline.MARKET_STAGES


def test_link_urls_cannot_break_out_of_the_attribute():
    html, _ = to_html('[x](https://a"onmouseover=alert(1))')
    assert 'onmouseover=alert(1)">' not in html and "&quot;" in html


def test_last_report_keeps_a_blank_price_blank():
    hb = pd.DataFrame(
        {
            "fund_key": ["F", "F"],
            "report_date": pd.to_datetime(["2023-01-31", "2023-04-30"]),
            "value_usd": [1.0, 2.0],
            "par_price": [99.0, None],
            "fair_value_level": ["2", None],
        }
    )
    row = build.last_report(hb).loc["F"]
    assert row.value_usd == 2.0 and pd.isna(row.par_price) and pd.isna(row.fair_value_level)


def test_line_chart_styles():
    x = ["2019Q4", "2020Q1", "2020Q2"]
    one = charts.line_chart(x, {"s": [1.0, None, 3.0]}, "t", events=[("2020Q1", "Storm")])
    assert one.startswith("<svg") and "<title>t</title>" in one
    assert ">2020<" in one and "Storm" in one and 'class="chart-data"' in one
    assert one.count("<polyline") == 0 and one.count("<polygon") == 2  # the gap splits area and line
    assert 'class="end-v">3<' in one  # the latest value is labelled
    two = charts.line_chart(x, {"hi": [2.0, 3.0, 4.0], "lo": [1.0, None, 2.0]}, "u", band=True, connect=True)
    assert 'class="band"' in two and 'class="legend"' in two and "end-v" not in two
    assert two.count("<polyline") == 2  # connect joins "lo" across its gap
    same = {"s": [1.0, 2.0, 3.0]}
    assert charts.line_chart(x, same, "t") == charts.line_chart(x, same, "t")  # deterministic output
    assert charts.line_chart([], {"s": []}, "t").startswith('<p class="note">')


def test_header_has_the_title_and_last_updated_date(site):
    out, _ = site
    home = (out / "index.html").read_text(encoding="utf-8")
    assert "<title>A Cat Bond Directory</title>" in home
    assert '<a class="brand" href="index.html">A Cat Bond Directory</a>' in home
    stamp = r'Last updated <time datetime="\d{4}-\d{2}-\d{2}">[A-Z][a-z]{2} \d{1,2}, \d{4}</time>'
    assert re.search(stamp, home)
    funds = (out / "funds.html").read_text(encoding="utf-8")
    assert "<title>Funds · A Cat Bond Directory</title>" in funds and "Last updated" in funds


def test_pricing_page_ties_to_its_table(site):
    out, _ = site
    html = (out / "pricing.html").read_text(encoding="utf-8")
    table = pd.read_parquet(out.parent / "market" / "analytics" / "pricing_by_period.parquet")
    last = table[(table.peril == "All") & table.complete].sort_values("period").iloc[-1]
    assert f"{last.median_spread_at_mark_pct:.2f}%" in html and last.period in html  # chart data
    kpis = html.split('<div class="kpis">', 1)[1].split("<svg", 1)[0]  # the headline figures
    assert f'<div class="v">{last.median_spread_at_mark_pct:.1f}%</div>' in kpis
    assert f'<div class="v">{last.median_margin_pct:.1f}%</div>' in kpis
    assert html.count("<svg") == 2 and "nan" not in html.lower()
    assert "No adjustment for risk" in html


def test_year_ticks_always_label_the_latest_year():
    for years in (10, 11):
        x = [f"{2019 + y}Q{q}" for y in range(years) for q in range(1, 5)]
        ticks = charts._year_ticks(x, lambda i: i * 10.0)
        assert ticks[-1][1] == x[-1][:4]
        assert [lab for _, lab in ticks if lab][-2] == str(2019 + years - 3)  # every other year


def test_pages_carry_no_internal_notes(site):
    out, _ = site
    internal = re.compile(
        r"screener|METHODOLOGY\.md(?!\")|verified|warehouse|data/market"
        r"|python -m|http\.server|answer key|Phase \d|\bv1\b",
        re.IGNORECASE,
    )
    shipped = [*out.glob("*.html"), *out.glob("bonds/*.html"), *out.glob("funds/*.html")]
    for page in [*shipped, *out.glob("assets/*.js"), *out.glob("*.json")]:
        html = page.read_text(encoding="utf-8")
        assert not (m := internal.search(html)), (page.name, m.group(0))


def test_methodology_page_figures_match_the_documentation(site):
    """The page states the method in plain words; its figures must still be the documented ones."""
    out, _ = site
    page = (out / "methodology.html").read_text(encoding="utf-8")
    doc = (config.ROOT / "METHODOLOGY.md").read_text(encoding="utf-8")
    for on_page, in_doc in (
        ("about 99%", "99.0%"),  # screener recall, §11.4
        ("95% of estimates", "95%"),  # margin check against printed spreads, §11.9
        ("1 to 30 points", "between 1 and 30 points"),
        ("priced at 80 or more", "80"),
        ("2022-09-28", "2022-09-28"),
        ("300 days", "300 days"),
    ):
        assert on_page in page, on_page
        assert in_doc in doc, in_doc
