import duckdb
import pytest

from catbond.db import load as db
from catbond.db.sync import objects_to_sync, sync
from tests.warehouse_helpers import fixture_warehouse


def test_sync_copies_tables_and_materialises_views(tmp_path):
    con, counts, _, _ = fixture_warehouse(tmp_path)
    db.create_views(con)
    con.execute(f"ATTACH '{(tmp_path / 'target.duckdb').as_posix()}' AS tgt")

    names = dict(objects_to_sync(con))
    assert names["holdings"] == "table"
    assert names["v_catbond_holdings"] == "view"

    copied = sync(con, "tgt")
    assert copied["holdings"] == counts["holdings"]
    n_view = con.execute("SELECT COUNT(*) FROM v_catbond_holdings").fetchone()[0]
    assert copied["v_catbond_holdings"] == n_view
    kind = con.execute(
        """SELECT COUNT(*) FROM duckdb_tables()
           WHERE database_name = 'tgt' AND schema_name = 'catbond' AND table_name = 'v_catbond_holdings'"""
    ).fetchone()[0]
    assert kind == 1  # a plain table in the target, not a view

    again = sync(con, "tgt")  # idempotent: replaces, never appends
    assert again == copied
    con.close()


def test_sync_rejects_unsafe_identifiers():
    con = duckdb.connect()
    with pytest.raises(ValueError):
        sync(con, "tgt; DROP TABLE x", "catbond")
