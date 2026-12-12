"""Smoke test: every dashboard page runs against the committed snapshot without raising."""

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
