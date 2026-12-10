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
