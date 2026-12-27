"""Small DuckDB helpers shared by the pipeline."""

from __future__ import annotations

from pathlib import Path

import duckdb


def quote(name: str) -> str:
    """A column or table name, safe to put into SQL."""
    return '"' + name.replace('"', '""') + '"'


def literal(path: Path) -> str:
    """A file path as a SQL string."""
    return "'" + str(path).replace("'", "''") + "'"


def insert_rows(con: duckdb.DuckDBPyConnection, table: str, rows: list[tuple]) -> None:
    """Bulk insert from Python (far faster than executemany)."""
    if rows:
        columns = [list(column) for column in zip(*rows, strict=True)]
        unnest = ", ".join("unnest(?)" for _ in columns)
        con.execute(f"INSERT INTO {table} SELECT {unnest}", columns)


def strings(con: duckdb.DuckDBPyConnection, sql: str) -> list[str]:
    """The non-null values of a one-column query."""
    return [value for (value,) in con.execute(sql).fetchall() if value is not None]


def one(con: duckdb.DuckDBPyConnection, sql: str) -> tuple:
    """The single row of a query that always returns one."""
    row = con.execute(sql).fetchone()
    assert row is not None
    return row
