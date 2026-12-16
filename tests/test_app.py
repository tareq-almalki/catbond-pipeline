"""Smoke test: every dashboard page runs against the committed snapshot without raising."""

import os

import pytest
from streamlit.testing.v1 import AppTest

from catbond import config

PAGES = ["overview", "exposure", "marks", "ian", "scenarios", "optimizer", "quality"]
APP = config.ROOT / "app" / "dashboard.py"


@pytest.mark.skipif(not (config.ROOT / "app" / "snapshot" / "meta.json").is_file(), reason="no snapshot")
@pytest.mark.parametrize("page", PAGES)
def test_page_runs(page):
    at = AppTest.from_file(str(APP), default_timeout=120)
    at.run()
    at.switch_page(f"app_pages/{page}.py")
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.title, "page should render a title"


@pytest.mark.skipif(not (config.ROOT / "app" / "snapshot" / "meta.json").is_file(), reason="no snapshot")
def test_scenario_presets_match_pipeline():
    """Every dashboard preset on the latest book reproduces the pipeline's saved loss."""
    import pandas as pd

    saved = pd.read_parquet(config.ROOT / "app" / "snapshot" / "scenarios.parquet").set_index("scenario")
    labels = {
        "ian_like": "Ian-like",
        "ian_like_severe": "Ian-like, severe",
        "us_wind_minus30_multiperil_minus15": "US wind −30%, multiperil −15%",
        "us_quake_minus40": "US quake −40%",
    }
    at = AppTest.from_file(str(APP), default_timeout=120)
    at.run()
    at.switch_page("app_pages/scenarios.py")
    at.run()
    for name, label in labels.items():
        at.segmented_control(key="preset").set_value(label).run()
        assert not at.exception
        shown = next(m.value for m in at.metric if m.label == "Loss")
        expected = f"${saved.loc[name, 'loss_usd'] / 1e6:,.1f}m"
        assert shown == expected, (label, shown, expected)


FUNDS = sorted(p.parent.name for p in (config.ROOT / "app" / "snapshot" / "funds").glob("*/meta.json"))


@pytest.mark.skipif(not FUNDS, reason="no fund snapshots (python -m catbond.pipeline fund <id>)")
@pytest.mark.parametrize("fund", FUNDS)
def test_fund_picker_shows_other_funds(fund):
    at = AppTest.from_file(str(APP), default_timeout=120)
    at.run()
    assert at.sidebar.selectbox(key="fund").value == "CIK1581005"  # Stone Ridge stays the default
    at.sidebar.selectbox(key="fund").set_value(fund).run()
    assert not at.exception, [e.value for e in at.exception]
    assert at.title and at.title[0].value != "Cat bond holdings monitor"
    assert any(m.label == "Cat bond book" for m in at.metric)


def test_a_refreshed_snapshot_is_read_again(tmp_path, monkeypatch):
    """Streamlit Cloud pulls new files into the running app: a cached table must not outlive its file."""
    import pandas as pd

    monkeypatch.syspath_prepend(str(config.ROOT / "app"))
    import snapshot_data as sd

    monkeypatch.setattr(sd, "SNAPSHOT", tmp_path)
    for i, (day, rows) in enumerate((("2026-12-13", 1), ("2026-12-15", 2))):
        (tmp_path / "meta.json").write_text(f'{{"generated_at": "{day}"}}', encoding="utf-8")
        pd.DataFrame({"x": range(rows)}).to_parquet(tmp_path / "periods.parquet")
        # same-size files written moments apart: set distinct times, as a coarse-clock filesystem might not
        for f in ("meta.json", "periods.parquet"):
            os.utime(tmp_path / f, ns=(1_800_000_000_000_000_000 + i * 10**9,) * 2)
        assert sd.meta()["generated_at"] == day
        assert len(sd.table("periods")) == rows


@pytest.mark.skipif(not (config.ROOT / "app" / "snapshot" / "meta.json").is_file(), reason="no snapshot")
def test_optimizer_explains_an_infeasible_choice():
    at = AppTest.from_file(str(APP), default_timeout=120)
    at.run()
    at.switch_page("app_pages/optimizer.py").run()
    # 0.5% per bond cannot fill a book of the few bonds with a published EL
    next(s for s in at.slider if s.label.startswith("Max weight")).set_value(0.5)
    next(t for t in at.toggle if t.label.startswith("Include bonds")).set_value(False)
    at.button[0].click().run()
    assert not at.exception, [e.value for e in at.exception]
    assert any("No feasible portfolio" in e.value for e in at.error)
