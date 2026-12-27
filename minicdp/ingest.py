"""Load the four CSV files into an in-memory staging area."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

import duckdb

from minicdp.config import REQUIRED_COLUMNS

EXTRA = "_extra"  # any other columns, folded into one so they still count for duplicates
csv.field_size_limit(100_000_000)  # one very long field must not crash the reader


class InputError(Exception):
    """The data folder does not have the expected layout."""


@dataclass
class Loaded:
    """What ingestion learned besides the rows themselves."""

    blank_fields: dict[str, dict[str, int]] = field(default_factory=dict)
    # Rejected patient lines: they may hold names and IDs that must still be screened for.
    rejected_patient_lines: list[str] = field(default_factory=list)
    data_lines: dict[str, int] = field(default_factory=dict)  # lines after each header
    continuation: dict[str, int] = field(default_factory=dict)  # extra lines of accepted rows


def quote(name: str) -> str:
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
    repeated = [c for c in REQUIRED_COLUMNS[table] if header.count(c) > 1]
    if repeated:
        raise InputError(f"{path.name} has columns more than once: {', '.join(repeated)}")
    return header


def prepare(path: Path, scratch: Path) -> tuple[Path, int, set[int]]:
    """Count lines, note empty ones, and make line endings uniform.

    A file mixing "\\n" and "\\r\\n" (rows appended from another system) cannot be parsed
    as is, so it is rewritten into the private scratch folder, which is deleted afterwards.
    """
    total = crlf = unterminated = 0
    empty: set[int] = set()
    with path.open("rb") as handle:
        for line in handle:
            total += 1
            crlf += line.endswith(b"\r\n")
            unterminated += not line.endswith(b"\n")
            if not line.rstrip(b"\r\n"):
                empty.add(total)
    if 0 < crlf < total - unterminated:
        uniform = scratch / path.name
        with path.open("rb") as source, uniform.open("wb") as target:
            target.writelines(line.replace(b"\r\n", b"\n") for line in source)
        path = uniform
    return path, total, empty


def record_spans(path: Path, width: int) -> list[tuple[int, int, bool, bool]]:
    """(first line, last line, is empty, holds rows) of each record after the header.

    "Holds rows": a continuation line has enough commas to be a row, as when two stray quotes
    swallow rows. A heuristic, not a proof: a short damaged line looks like a genuine line break,
    and a comma-rich genuine value looks like a row.
    """
    consumed: list[str] = []

    def remember(handle):
        for line in handle:
            consumed.append(line)
            yield line

    with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
        reader = csv.reader(remember(handle))
        next(reader, None)
        records, start = [], reader.line_num + 1
        consumed.clear()
        for row in reader:
            holds_rows = any(line.count(",") >= width - 1 for line in consumed[1:])
            records.append((start, reader.line_num, not row, holds_rows))
            start = reader.line_num + 1
            consumed.clear()
    return records


def _load_table(
    con: duckdb.DuckDBPyConnection, table: str, data_dir: Path, scratch: Path, loaded: Loaded
) -> None:
    source = data_dir / f"{table}.csv"
    header = read_header(source, table)
    path, total, empty = prepare(source, scratch)
    # Columns are read by position, so odd header names can never clash with ours.
    positions = [f"c{i}" for i in range(len(header))]
    columns = ", ".join(f"'{c}': 'VARCHAR'" for c in positions)
    con.execute(
        f"""
        CREATE TABLE stage AS SELECT * FROM read_csv(
            ?, columns = {{{columns}}}, header = true, delim = ',', quote = '"',
            escape = '"', auto_detect = false, store_rejects = true)
        """,
        [str(path)],
    )
    if table == "patients":
        rows = con.execute("SELECT DISTINCT csv_line FROM reject_errors").fetchall()
        loaded.rejected_patient_lines = [line for (line,) in rows if line]
    rejected = {n for (n,) in con.execute("SELECT line FROM reject_errors").fetchall()}
    con.execute("DELETE FROM reject_errors")
    con.execute("DELETE FROM reject_scans")

    breaks = " + ".join(
        f"coalesce(length({c}) - length(replace({c}, chr(10), '')), 0)" for c in positions
    )
    blanks = ", ".join(f"count(*) - count(nullif(trim({c}), ''))" for c in positions)
    row = con.execute(f"SELECT count(*), coalesce(sum({breaks}), 0), {blanks} FROM stage")
    good, inside_fields, *blank = row.fetchone() or (0, 0)
    loaded.blank_fields[table] = {c: n for c, n in zip(header, blank, strict=True) if n}

    # Every line must be a header, a kept row, a rejected row, empty, or part of a field.
    # The reader numbers records; that equals the line number unless a field spans lines.
    spans = record_spans(path, len(header)) if inside_fields else []
    if spans:
        empty = {number for number, span in enumerate(spans, start=2) if span[2]}
        if len(spans) != good + len(rejected) + len(empty):
            raise InputError(
                f"{table}.csv: the file cannot be split into rows reliably (check for stray "
                "quotes). Nothing was published."
            )
    unexplained = total - 1 - good - len(rejected) - len(empty) - inside_fields
    if unexplained:
        raise InputError(
            f"{table}.csv: {unexplained} line(s) cannot be accounted for, most likely an "
            "unbalanced quote swallowing later lines. Nothing was published."
        )
    line_of = {number: span[0] for number, span in enumerate(spans, start=2)}
    for rule, numbers in (("row.malformed", rejected), ("row.empty_line", empty)):
        insert_rows(con, "audit", [(table, line_of.get(n, n), rule) for n in sorted(numbers)])

    con.execute("CREATE TABLE skipped (line BIGINT)")
    insert_rows(con, "skipped", [(n,) for n in rejected | empty])
    con.execute("CREATE TABLE translate (record BIGINT, line BIGINT)")
    insert_rows(con, "translate", list(line_of.items()))

    wanted = REQUIRED_COLUMNS[table]
    named = [f"nullif(trim(c{header.index(c)}), '') AS {quote(c)}" for c in wanted]
    others = [
        f"coalesce({p}, '')" for p, c in zip(positions, header, strict=True) if c not in wanted
    ]
    extra = f"concat_ws(chr(31), {', '.join(others)})" if others else "''"
    loaded.data_lines[table] = total - 1
    con.execute(
        f"""
        CREATE TABLE whole AS
        WITH good AS (
                SELECT row_number() OVER () AS n, {", ".join(named)}, {extra} AS {EXTRA},
                       {breaks} AS _breaks
                FROM stage),
             records AS (
                SELECT record, row_number() OVER (ORDER BY record) AS n
                FROM range(2, 2 + {good} + (SELECT count(*) FROM skipped)) AS r(record)
                WHERE record NOT IN (SELECT line FROM skipped))
        SELECT coalesce(t.line, records.record) AS line, good.* EXCLUDE (n)
        FROM good JOIN records USING (n) LEFT JOIN translate t USING (record)
        ORDER BY line
        """
    )
    _resolve_spanning(con, table, spans, loaded)
    for leftover in ("stage", "skipped", "translate", "whole"):
        con.execute(f"DROP TABLE {leftover}")


def _resolve_spanning(
    con: duckdb.DuckDBPyConnection,
    table: str,
    spans: list[tuple[int, int, bool, bool]],
    loaded: Loaded,
) -> None:
    """Accept a spanning record, or reject all its lines if one looks like a row (record_spans).

    Accepted records have line breaks turned into spaces and every line flagged for review.
    """
    known = {first: (last, holds_rows) for first, last, _, holds_rows in spans}
    accepted: list[tuple[int, int]] = []
    rejected: list[tuple[int, int]] = []
    for line, breaks in con.execute("SELECT line, _breaks FROM whole WHERE _breaks > 0").fetchall():
        last, holds_rows = known.get(line, (None, True))
        if last != line + breaks:
            raise InputError(
                f"{table}.csv: the two CSV readers disagree near line {line}. "
                "Nothing was published."
            )
        (rejected if holds_rows else accepted).append((line, breaks))

    for rule, records in (("row.multiline", accepted), ("row.swallowed", rejected)):
        lines = [(table, line + i, rule) for line, breaks in records for i in range(breaks + 1)]
        insert_rows(con, "audit", lines)
    loaded.continuation[table] = sum(breaks for _, breaks in accepted)

    columns = [quote(c) for c in (*REQUIRED_COLUMNS[table], EXTRA)]
    con.execute("CREATE OR REPLACE TABLE dropped_lines (line BIGINT)")
    insert_rows(con, "dropped_lines", [(line,) for line, _ in rejected])
    if table == "patients" and rejected:
        texts = con.execute(
            f"SELECT concat_ws(',', {', '.join(columns)}) FROM whole "
            "WHERE line IN (SELECT line FROM dropped_lines)"
        ).fetchall()
        loaded.rejected_patient_lines += [text for (text,) in texts]
    if accepted:
        joined = ", ".join(
            f"nullif(trim(regexp_replace({c}, '\\r\\n|\\r|\\n', ' ', 'g')), '') AS {c}"
            for c in columns
        )
        con.execute(f"CREATE OR REPLACE TABLE whole AS SELECT line, {joined}, _breaks FROM whole")
    con.execute(
        f"CREATE TABLE raw_{table} AS SELECT * EXCLUDE (_breaks) FROM whole "
        "WHERE line NOT IN (SELECT line FROM dropped_lines) ORDER BY line"
    )
    con.execute("DROP TABLE dropped_lines")


def load(con: duckdb.DuckDBPyConnection, data_dir: Path, scratch: Path) -> Loaded:
    """Create raw_<table> (line number + columns as written, trimmed, blank = NULL)."""
    loaded = Loaded()
    for table in REQUIRED_COLUMNS:
        _load_table(con, table, data_dir, scratch, loaded)
    return loaded
