"""Optional copy of the warehouse to Postgres (e.g. a free Supabase project) for a hosted SQL endpoint.

Uses DuckDB's ``postgres`` extension, so no extra Python dependency. Copies every base table (raw holdings,
filings, metadata, DQ results, ``res_*`` analytics tables) and a materialised copy of every ``v_*`` view into
one Postgres schema. Postgres receives plain tables, so it never has to run DuckDB SQL. Each run drops and
recreates the target tables: the warehouse stays the source of truth and the copy is idempotent.
"""

from __future__ import annotations

import logging
import re

import duckdb

log = logging.getLogger(__name__)
SCHEMA = "catbond"
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def objects_to_sync(con: duckdb.DuckDBPyConnection) -> list[tuple[str, str]]:
    """(name, 'table' | 'view') for the warehouse's own tables and views, tables first."""
    tables = con.execute(
        """SELECT table_name FROM duckdb_tables()
           WHERE database_name = current_database() AND schema_name = 'main' ORDER BY table_name"""
    ).fetchall()
    views = con.execute(
        """SELECT view_name FROM duckdb_views()
           WHERE database_name = current_database() AND schema_name = 'main' AND NOT internal
           ORDER BY view_name"""
    ).fetchall()
    return [(t, "table") for (t,) in tables] + [(v, "view") for (v,) in views]


def sync(con: duckdb.DuckDBPyConnection, target: str, schema: str = SCHEMA) -> dict[str, int]:
    """Copy every table and materialised view into ``target.schema`` (an attached database)."""
    for name in (target, schema):
        if not _IDENT.match(name):
            raise ValueError(f"unsafe identifier: {name!r}")
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {target}.{schema}")
    counts = {}
    for name, _kind in objects_to_sync(con):
        con.execute(f"DROP TABLE IF EXISTS {target}.{schema}.{name}")
        con.execute(f"CREATE TABLE {target}.{schema}.{name} AS SELECT * FROM main.{name}")
        counts[name] = con.execute(f"SELECT COUNT(*) FROM {target}.{schema}.{name}").fetchone()[0]
    return counts


def sync_postgres(con: duckdb.DuckDBPyConnection, url: str, schema: str = SCHEMA) -> dict[str, int]:
    """Attach the Postgres database at ``url`` (libpq URI or key=value string) and copy into it."""
    con.execute("INSTALL postgres")
    con.execute("LOAD postgres")
    quoted = url.replace("'", "''")
    con.execute(f"ATTACH '{quoted}' AS pg (TYPE postgres)")
    try:
        return sync(con, "pg", schema)
    finally:
        con.execute("DETACH pg")
