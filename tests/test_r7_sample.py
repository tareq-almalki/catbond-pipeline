"""scripts/sample_r7_only.py: the R7-only sample regenerates from the committed marts (no warehouse)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pandas as pd

SCRIPT = Path(__file__).parents[1] / "scripts" / "sample_r7_only.py"


def _script():
    spec = importlib.util.spec_from_file_location("sample_r7_only", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pool_is_r7_only_and_outside_the_answer_key():
    pool = _script().r7_only_pool()
    rules = pool.rules.str.split()
    assert rules.map(lambda r: "R7" in r and "R1" not in r and "R4" not in r).all()
    assert (pool.cik != "1581005").all()
    assert pool.groupby("stratum").size().to_dict() == {"ADB": 2, "IBRD": 136, "other": 352}


def test_committed_sample_regenerates():
    s = _script()
    fresh = s.draw(s.r7_only_pool())
    committed = pd.read_csv(s.OUT, dtype={"cik": str})
    cols = ["stratum", "fund_key", "cik", "report_date", "bond_key", "accessions", "value_usd"]
    got = fresh[cols].assign(report_date=fresh.report_date.astype(str)).reset_index(drop=True)
    pd.testing.assert_frame_equal(got, committed[cols], check_dtype=False)
    assert committed.stratum.value_counts().to_dict() == {"other": 30, "IBRD": 15, "ADB": 2}
