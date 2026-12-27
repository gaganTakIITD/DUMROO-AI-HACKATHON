"""Double programming: answer the same query a second way and compare.

Clinical trials have a second programmer re-derive results from the written specification.
This module is that second programmer. It reads the raw CSVs with the standard library and
shares no processing code with the pipeline: only the query format, the units and ranges in
config.py, and the brand-name list.
It matches drugs by text, never shifts a date and never de-identifies. Agreement means
normalizing and de-identifying did not move the answer. Disagreement says to look at
audit_log.csv before trusting either number.
"""

from __future__ import annotations

import csv
import operator
import re
from collections.abc import Iterator
from datetime import date, timedelta
from pathlib import Path

from minicdp import config
from minicdp.drugs import BRANDS  # a list of brand names is specification, like the ranges
from minicdp.query import CohortQuery

csv.field_size_limit(100_000_000)

_OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}


def _rows(data_dir: Path, name: str) -> Iterator[dict[str, str]]:
    """Readable rows with the right number of fields.

    The same written rule as the pipeline, in separate code: a quoted field may span lines
    only if no continuation line could be a row of its own.
    """
    consumed: list[str] = []

    def remember(handle):
        for line in handle:
            consumed.append(line)
            yield line

    path = data_dir / f"{name}.csv"
    with path.open(newline="", encoding="utf-8-sig", errors="replace") as handle:
        reader = csv.reader(remember(handle))
        header = next(reader, [])
        consumed.clear()
        for values in reader:
            holds_rows = any(line.count(",") >= len(header) - 1 for line in consumed[1:])
            consumed.clear()
            if len(values) != len(header) or holds_rows or any("\ufffd" in v for v in values):
                continue
            pairs = zip(header, values, strict=True)
            yield {key: " ".join(value.splitlines()).strip() for key, value in pairs}


def _day(text: str) -> date | None:
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _years(born: date, on: date) -> int:
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def _takes(description: str, name: str) -> bool:
    """Does this drug description mean this ingredient? Matched on text and brand names."""
    text = " ".join(re.sub(r"\bb[ -]?12\b", "b12", description.lower()).split())
    return name in text or any(
        name in ingredients and re.search(rf"(?<![a-z]){re.escape(brand)}(?![a-z])", text)
        for brand, ingredients in BRANDS.items()
    )


def _patients(data_dir: Path, as_of: date) -> dict[str, tuple[date, date | None]]:
    """id -> (birth, death), leaving out patients whose rows cannot be trusted."""
    versions: dict[str, set[tuple]] = {}
    for row in _rows(data_dir, "patients"):
        versions.setdefault(row["Id"], set()).add(tuple(row.items()))
    found = {}
    for patient, rows in versions.items():
        row = dict(next(iter(rows)))
        born, died = _day(row["BIRTHDATE"]), _day(row["DEATHDATE"])
        if patient and len(rows) == 1 and born and born <= as_of and as_of.year - born.year <= 130:
            found[patient] = (born, died if died and born <= died <= as_of else None)
    return found


def _value(row: dict[str, str]) -> float | None:
    """The result in the test's unit, or None if the specification rejects it."""
    try:
        number = float(row["VALUE"])
    except ValueError:
        return None
    test = config.LABS.get(row["CODE"])
    if test is None:
        return number
    unit = config.UNIT_ALIASES.get(row["UNITS"], row["UNITS"])
    if unit == test.unit:
        value = number
    elif unit in test.convert:
        value = number * test.convert[unit][0] + test.convert[unit][1]
    else:
        return None
    if test.low <= value <= test.high:
        return value
    if test.mislabel_factor and test.low <= number * test.mislabel_factor <= test.high:
        return number * test.mislabel_factor
    return None


def independent_count(data_dir: Path, query: CohortQuery, as_of: date | None = None) -> int:
    as_of = as_of or date.today()
    patients = _patients(data_dir, as_of)

    def events(name: str, date_column: str) -> Iterator[tuple[str, date, dict[str, str]]]:
        for row in _rows(data_dir, name):
            patient, day = row["PATIENT"], _day(row[date_column])
            if patient not in patients or day is None:
                continue
            born, died = patients[patient]
            late = died and day > died + timedelta(days=config.MAX_DAYS_AFTER_DEATH)
            if born <= day <= as_of and not late:
                yield patient, day, row

    cohort = set(patients)
    for code in query.diagnoses:
        cohort &= {p for p, _, row in events("conditions", "START") if row["CODE"] == code}

    wanted = {d.name for d in query.drugs} | {x.after_first for x in query.labs if x.after_first}
    first: dict[str, dict[str, date]] = {name: {} for name in wanted}
    if wanted:
        # A blank name is taken from other rows with the same code (same written rule).
        by_code = {
            r["CODE"]: r["DESCRIPTION"]
            for r in _rows(data_dir, "medications")
            if r["CODE"] and r["DESCRIPTION"]
        }
        for patient, start, row in events("medications", "START"):
            description = row["DESCRIPTION"] or by_code.get(row["CODE"], "")
            for name in wanted:
                if _takes(description, name):
                    first[name][patient] = min(start, first[name].get(patient, start))
    for drug in query.drugs:
        cohort &= {
            p
            for p, start in first[drug.name].items()
            if _years(patients[p][0], start) >= drug.min_age_at_first
        }

    matched: list[set[str]] = [set() for _ in query.labs]
    if query.labs:
        for patient, taken, row in events("observations", "DATE"):
            for index, lab in enumerate(query.labs):
                if row["CODE"] != lab.code:
                    continue
                value = _value(row)
                if value is None or not _OPS[lab.op](value, lab.value):
                    continue
                if lab.after_first:
                    began = first[lab.after_first].get(patient)
                    if began is None or taken <= began:
                        continue
                matched[index].add(patient)
    for members in matched:
        cohort &= members
    return len(cohort)
