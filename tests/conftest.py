from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


def pytest_addoption(parser):
    parser.addoption("--run-network", action="store_true", help="run tests that call SEC EDGAR")


def pytest_collection_modifyitems(config, items):
    if config.getoption("--run-network"):
        return
    skip = pytest.mark.skip(reason="needs --run-network")
    for item in items:
        if "network" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES


# ---- market history: three quarters of real N-PORT data, shared by the market and fund tests ----------
HISTORY_QUARTERS = ("2019q4", "2022q4", "2026q3")
HISTORY_REPORTS = ("2019-10-31", "2022-10-31", "2026-07-31")  # Stone Ridge's report in each, whole


@pytest.fixture(scope="session")
def history_env(tmp_path_factory) -> dict:
    """The 2019q4, 2022q4 and 2026q3 fixtures loaded, staged, screened and built into marts, with a mini
    v1 warehouse of Stone Ridge's event-linked bonds in the three reports (scripts/make_screen_fixture.py)."""
    import shutil

    from catbond.market import ingest, marts, screen, stage
    from tests.test_screen import _mini_v1

    tmp = tmp_path_factory.mktemp("history")
    bulk = tmp / "bulk"
    bulk.mkdir()
    for q in HISTORY_QUARTERS:
        shutil.copy(FIXTURES / f"nport_bulk_{q}_sample.zip", bulk / f"{q}_nport.zip")
        ingest.write_sidecar(bulk / f"{q}_nport.zip", ingest.zip_url(q))
    con = ingest.connect(tmp / "market.duckdb")
    for q in HISTORY_QUARTERS:
        ingest.load_quarter(con, q, bulk_dir=bulk)
    stage.build_staging(con)
    keys = tuple(FIXTURES / f"v1_stone_ridge_catbonds_{d}.csv" for d in HISTORY_REPORTS)
    v1 = _mini_v1(tmp / "v1.duckdb", answer_keys=keys)
    screen.build_screen(con, v1_path=v1)
    scores = {str(s.report_date): s for s in screen.evaluate(con, v1_path=v1)}
    marts.build_marts(con, v1_path=v1)
    market_dir = tmp / "market"
    marts.export_marts(con, market_dir)
    yield {"con": con, "scores": scores, "v1": v1, "market_dir": market_dir, "tmp": tmp}
    con.close()


@pytest.fixture(scope="session")
def history(history_env):
    return history_env["con"], history_env["scores"]
