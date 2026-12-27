"""Load the four CSV files into an in-memory staging area, exactly as written."""

from __future__ import annotations

import csv
from pathlib import Path

import duckdb

from minicdp.config import REQUIRED_COLUMNS


class InputError(Exception):
    """The data folder does not have the expected layout."""


def quote(name: str) -> str:
    """Quote a SQL identifier taken from a file header."""
    return '"' + name.replace('"', '""') + '"'


def insert_rows(con: duckdb.DuckDBPyConnection, table: str, rows: list[tuple]) -> None:
    """Bulk insert from Python (far faster than executemany)."""
    if rows:
        columns = [list(column) for column in zip(*rows, strict=True)]
        unnest = ", ".join("unnest(?)" for _ in columns)
        con.execute(f"INSERT INTO {table} SELECT {unnest}", columns)


def read_header(path: Path, table: str) -> list[str]:
    if not path.is_file():
        raise InputError(f"missing file: {path.name}")
    with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
        header = next(csv.reader(handle), [])
    missing = [c for c in REQUIRED_COLUMNS[table] if c not in header]
    if missing:
        raise InputError(f"{path.name} is missing columns: {', '.join(missing)}")
    return header


def prepare(path: Path, scratch: Path) -> tuple[Path, int, list[int]]:
    """Count lines, note empty ones, and make line endings uniform.

    A file mixing "\\n" and "\\r\\n" (rows appended from another system) cannot be parsed
    as is, so it is rewritten into the private scratch folder, which is deleted afterwards.
    """
    total = crlf = unterminated = 0
    empty: list[int] = []
    with path.open("rb") as handle:
        for line in handle:
            total += 1
            crlf += line.endswith(b"\r\n")
            unterminated += not line.endswith(b"\n")
            if not line.rstrip(b"\r\n"):
                empty.append(total)
    if 0 < crlf < total - unterminated:
        uniform = scratch / path.name
        with path.open("rb") as source, uniform.open("wb") as target:
            target.writelines(line.replace(b"\r\n", b"\n") for line in source)
        path = uniform
    return path, total, empty


def load(con: duckdb.DuckDBPyConnection, data_dir: Path, scratch: Path) -> dict[str, list[str]]:
    """Create raw_<table> with a `line` column; record unreadable lines in the audit table.

    Line numbers count the header as line 1. Every line of each file must end up loaded,
    rejected or noted as empty; otherwise the run stops. Returns each table's header.
    """
    headers = {}
    for table in REQUIRED_COLUMNS:
        source = data_dir / f"{table}.csv"
        header = read_header(source, table)
        headers[table] = header
        path, total, empty = prepare(source, scratch)
        columns = ", ".join("'" + c.replace("'", "''") + "': 'VARCHAR'" for c in header)
        con.execute(
            f"""
            CREATE TABLE stage AS SELECT * FROM read_csv(
                ?, columns = {{{columns}}}, header = true, delim = ',', quote = '"',
                escape = '"', auto_detect = false, store_rejects = true)
            """,
            [str(path)],
        )
        con.execute("CREATE TABLE bad AS SELECT DISTINCT line FROM reject_errors")
        con.execute("DELETE FROM reject_errors")
        con.execute("DELETE FROM reject_scans")
        con.execute("INSERT INTO audit SELECT ?, line, 'row.malformed' FROM bad", [table])
        con.execute("CREATE TABLE empty (line BIGINT)")
        insert_rows(con, "empty", [(n,) for n in empty])
        con.execute("INSERT INTO audit SELECT ?, line, 'row.empty_line' FROM empty", [table])

        breaks = " + ".join(
            f"coalesce(length({quote(c)}) - length(replace({quote(c)}, chr(10), '')), 0)"
            for c in header
        )
        row = con.execute(
            f"SELECT count(*), coalesce(sum({breaks}), 0), (SELECT count(*) FROM bad) FROM stage"
        ).fetchone()
        assert row is not None
        loaded, inside_fields, rejected = row
        unexplained = total - 1 - loaded - rejected - len(empty) - inside_fields
        if unexplained:
            raise InputError(
                f"{table}.csv: {unexplained} line(s) cannot be accounted for, most likely an "
                "unbalanced quote swallowing later lines. Nothing was published."
            )

        # Trim every field and treat blank text as NULL.
        cleaned = ", ".join(f"nullif(trim({quote(c)}), '') AS {quote(c)}" for c in header)
        con.execute(
            f"""
            CREATE TABLE raw_{table} AS
            WITH good AS (SELECT row_number() OVER () AS n, {cleaned} FROM stage),
                 skipped AS (SELECT line FROM bad UNION SELECT line FROM empty),
                 lines AS (
                    SELECT line, row_number() OVER (ORDER BY line) AS n
                    FROM range(2, 2 + {loaded} + (SELECT count(*) FROM skipped)) AS r(line)
                    WHERE line NOT IN (SELECT line FROM skipped))
            SELECT lines.line, good.* EXCLUDE (n) FROM good JOIN lines USING (n)
            ORDER BY lines.line
            """
        )
        for leftover in ("stage", "bad", "empty"):
            con.execute(f"DROP TABLE {leftover}")
    return headers


def blank_counts(
    con: duckdb.DuckDBPyConnection, headers: dict[str, list[str]]
) -> dict[str, dict[str, int]]:
    """Blank fields per column, for the report."""
    result: dict[str, dict[str, int]] = {}
    for table, header in headers.items():
        counts = ", ".join(f"count(*) - count({quote(c)})" for c in header)
        row = con.execute(f"SELECT {counts} FROM raw_{table}").fetchone()
        assert row is not None
        result[table] = {c: n for c, n in zip(header, row, strict=True) if n}
    return result
