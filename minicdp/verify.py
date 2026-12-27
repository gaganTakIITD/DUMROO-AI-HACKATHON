"""Double programming: answer the same query a second way and compare.

Clinical trials have a second programmer re-derive results independently. This module
is that second programmer. It reads the raw CSVs with the standard library and shares no
cleaning code with the pipeline: no units are converted and drugs are matched by text.
Agreement means shifting, normalizing and de-identifying did not move the answer.
Disagreement says to look at audit_log.csv before trusting either number.
"""

from __future__ import annotations

import csv
import operator
from collections.abc import Iterator
from datetime import date
from pathlib import Path

from minicdp.query import CohortQuery

_OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le}


def _rows(data_dir: Path, name: str) -> Iterator[dict[str, str]]:
    with (data_dir / f"{name}.csv").open(newline="", encoding="utf-8-sig") as handle:
        yield from csv.DictReader(handle)


def _day(text: str | None) -> date | None:
    try:
        return date.fromisoformat((text or "")[:10])
    except ValueError:
        return None


def _years(born: date, on: date) -> int:
    return on.year - born.year - ((on.month, on.day) < (born.month, born.day))


def independent_count(data_dir: Path, query: CohortQuery) -> int:
    births = {}
    for row in _rows(data_dir, "patients"):
        if born := _day(row["BIRTHDATE"]):
            births[row["Id"]] = born
    cohort = set(births)

    for code in query.diagnoses:
        cohort &= {r["PATIENT"] for r in _rows(data_dir, "conditions") if r["CODE"] == code}

    wanted = {d.name for d in query.drugs} | {x.after_first for x in query.labs if x.after_first}
    first: dict[str, dict[str, date]] = {name: {} for name in wanted}
    if wanted:
        for row in _rows(data_dir, "medications"):
            patient, start = row["PATIENT"], _day(row["START"])
            if patient not in births or start is None or start < births[patient]:
                continue
            for name in wanted:
                if name in row["DESCRIPTION"].lower():
                    first[name][patient] = min(start, first[name].get(patient, start))
    for drug in query.drugs:
        cohort &= {
            p
            for p, start in first[drug.name].items()
            if _years(births[p], start) >= drug.min_age_at_first
        }

    matched: list[set[str]] = [set() for _ in query.labs]
    if query.labs:
        for row in _rows(data_dir, "observations"):
            for index, lab in enumerate(query.labs):
                if row["CODE"] != lab.code:
                    continue
                patient, taken = row["PATIENT"], _day(row["DATE"])
                try:
                    value = float(row["VALUE"])
                except ValueError:
                    continue
                if taken is None or not _OPS[lab.op](value, lab.value):
                    continue
                if lab.after_first:
                    start = first[lab.after_first].get(patient)
                    if start is None or taken <= start:
                        continue
                matched[index].add(patient)
    for patients in matched:
        cohort &= patients
    return len(cohort)
