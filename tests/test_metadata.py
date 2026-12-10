from __future__ import annotations

import pandas as pd
import pytest

from catbond.enrich import el_proxy, metadata
from tests.warehouse_helpers import fixture_warehouse

HEADER = ",".join(metadata.CSV_COLUMNS)


def _csv(tmp_path, rows: list[str]):
    path = tmp_path / "deal_metadata.csv"
    path.write_text("\n".join([HEADER, *rows]) + "\n", encoding="utf-8")
    return path


def test_csv_requires_source_url(tmp_path):
    path = _csv(tmp_path, ["Alpha Re 2025-1,A,Sponsor,indemnity,1.0,,,,,,,web_search_summary,false,"])
    with pytest.raises(ValueError, match="missing source_url"):
        metadata.read_metadata_csv(path)


def test_csv_rejects_unknown_trigger(tmp_path):
    path = _csv(tmp_path, ["Alpha Re 2025-1,A,S,weather,1.0,,,,,,https://x.org/a,web,false,"])
    with pytest.raises(ValueError, match="trigger_type"):
        metadata.read_metadata_csv(path)


def test_csv_blank_cells_and_keys(tmp_path):
    path = _csv(
        tmp_path,
        [
            "Alpha Re Ltd 2025-1,A,S,indemnity,1.50,2.0,,,,,https://x.org/a,web,false,",
            "Alpha Re 2025-1,,S,,,,,300000000,2025-04-01,,https://x.org/b,web,true,",
        ],
    )
    df = metadata.read_metadata_csv(path).set_index("deal_key")
    assert df.loc["ALPHA 2025-1 A", "expected_loss_pct"] == 1.5
    assert df.loc["ALPHA 2025-1", "verified"] is True or df.loc["ALPHA 2025-1", "verified"]
    assert pd.isna(df.loc["ALPHA 2025-1", "trigger_type"])


def test_match_exact_deal_and_series_guard():
    meta = pd.DataFrame(
        {
            "deal_key": ["GOLDEN BEAR 2026-1 A", "EVERGLADES II 2025-1"],
            "deal_name": ["Golden Bear Re 2026-1", "Everglades Re II 2025-1"],
            "class": ["A", None],
        }
    )
    bonds = pd.DataFrame(
        {
            "bond_id": ["b1", "b2", "b3", "b4"],
            "description": [
                "Golden Bear Re Ltd 2026-1 Class A",  # exact after normalisation
                "Golden Bear Re 2026-2 Class A",  # different series: must NOT match
                "Everglades Re II 2025-1 Class C",  # deal-level row
                "Everglades Re II 2026-1 Class C",  # different series: no match
            ],
        }
    )
    m = metadata.match_bonds(bonds, meta).set_index("bond_id")
    assert m.loc["b1", "match_method"] == "exact"
    assert m.loc["b3", "match_method"] == "deal"
    assert "b2" not in m.index and "b4" not in m.index


@pytest.fixture
def wh(tmp_path):
    con, *_ = fixture_warehouse(tmp_path)
    yield con
    con.close()


def test_load_metadata_and_el_proxy(tmp_path, wh):
    # Cite-shaped rows for five 2024-07-31 bonds so the period multiple is computed from them.
    descs = wh.execute(
        """SELECT description, spread_bps FROM v_catbond_holdings
           WHERE period_date = DATE '2024-07-31' AND spread_bps > 100 AND description LIKE '% Class %'
           ORDER BY fair_value_usd DESC LIMIT 6"""
    ).fetchall()
    rows = []
    for desc, spread in descs:
        deal, cls = desc.rsplit(" Class ", 1)
        rows.append(f"{deal},{cls},S,indemnity,{spread / 100 / 4:.4f},,,,,,https://x.org/{cls},test,false,")
    path = _csv(tmp_path, rows)
    stats = metadata.load_metadata(wh, path)
    assert stats["bonds_matched"] >= 5

    df = el_proxy.expected_loss_table(wh, pd.Timestamp("2024-07-31").date())
    assert df.multiple_source.iloc[0] == "period"
    assert df.spread_el_multiple.iloc[0] == pytest.approx(4.0, rel=1e-3)
    proxy = df[df.el_source == "proxy"]
    assert len(proxy) > 0
    assert (proxy.el_used_pct - proxy.spread_bps / 100 / 4).abs().max() < 1e-9
    assert set(df.el_source) <= {"published_unverified", "proxy", "missing"}
    # zero-margin or fixed-coupon bonds get no proxy
    assert df.loc[~(df.spread_bps > 0), "el_source"].eq("missing").all()


def test_el_proxy_pools_when_period_is_thin(tmp_path, wh):
    path = _csv(tmp_path, [])
    metadata.load_metadata(wh, path)
    df = el_proxy.expected_loss_table(wh, pd.Timestamp("2022-10-31").date())
    assert df.multiple_source.iloc[0] == "none"
    assert df.el_source.eq("missing").all()
