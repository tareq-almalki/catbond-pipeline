from __future__ import annotations

import pytest

from catbond.db import load as db
from tests.warehouse_helpers import fixture_warehouse


@pytest.fixture
def wh(tmp_path):
    con, counts, parses, manifest = fixture_warehouse(tmp_path)
    yield con, counts, parses, manifest
    con.close()


def test_reload_is_idempotent(wh):
    con, counts, parses, manifest = wh
    again = db.load_frames(con, db.build_frames(parses, manifest))
    assert again == counts
    assert counts["periods"] == 2 and counts["holdings"] > 300


def test_views_reproduce_schedule_totals(wh):
    con, *_ = wh
    rows = con.execute(
        """SELECT b.period_date, b.catbond_value_usd, p.elb_value_reported_usd, b.catbond_pct_nav,
                  p.elb_pct_nav_reported
           FROM v_book_summary b JOIN periods p USING (period_date) ORDER BY 1"""
    ).fetchall()
    for _, parsed, reported, pct, pct_reported in rows:
        assert parsed == pytest.approx(reported, abs=1)
        assert pct == pytest.approx(pct_reported, abs=0.06)


def test_fx_adjusted_price_for_eur_bond(wh):
    con, *_ = wh
    px, cur, fx = con.execute(
        """SELECT price_pct, currency, fx_rate FROM v_catbond_holdings
           WHERE description LIKE 'Azzurro Re II%' AND period_date = DATE '2022-10-31'"""
    ).fetchone()
    assert cur == "EUR" and 1.0 < fx < 1.03  # EUR per USD on 2022-10-31
    assert 95 < px < 102


def test_bond_ids_are_identifier_based_when_possible(wh):
    con, *_ = wh
    src = dict(con.execute("SELECT id_source, COUNT(*) FROM bonds GROUP BY 1").fetchall())
    assert src.get("cusip", 0) > 100
    bid = con.execute(
        "SELECT bond_id FROM holdings WHERE description = 'Integrity Re 2020-1 Class A'"
    ).fetchone()[0]
    assert len(bid) == 9  # CUSIP
