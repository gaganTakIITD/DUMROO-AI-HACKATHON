"""Break the pipeline on purpose and show how it responds to each attack.

    python demo/break_it.py --data /path/to/coherent-clinical-data-csv

Works on any folder with the same layout. The folder is copied to a temporary directory,
bad rows are appended to the copy, and both versions are built. Nothing identifying is
printed, and the copy is deleted afterwards.
"""

from __future__ import annotations

import argparse
import csv
import shutil
import sys
import tempfile
from collections import Counter
from pathlib import Path

from pydantic import ValidationError

from minicdp.cli import RESEARCH_QUESTION
from minicdp.pipeline import DATABASE, build
from minicdp.query import CohortQuery, Ledger, connect, count_patients
from minicdp.verify import independent_count

FILES = ("patients", "conditions", "medications", "observations")


def rows(data: Path, name: str):
    with (data / f"{name}.csv").open(newline="", encoding="utf-8-sig") as handle:
        yield from csv.DictReader(handle)


class Attacker:
    """Appends rows to a copy of the data and remembers which line each one landed on."""

    def __init__(self, data: Path) -> None:
        self.data = data
        self.cases: list[tuple[str, str, int, str]] = []  # title, file, line, expected rule
        self._next_line = {}
        self._header = {}
        for name in FILES:
            path = data / f"{name}.csv"
            content = path.read_bytes()
            if not content.endswith(b"\n"):
                path.write_bytes(content + b"\n")
                content += b"\n"
            self._next_line[name] = content.count(b"\n") + 1
            with path.open(newline="", encoding="utf-8-sig") as handle:
                self._header[name] = next(csv.reader(handle))

    def add(self, title: str, name: str, row: dict[str, str] | list[str], expected: str) -> None:
        with (self.data / f"{name}.csv").open("a", newline="", encoding="utf-8") as handle:
            if isinstance(row, dict):
                csv.DictWriter(handle, self._header[name], extrasaction="ignore").writerow(row)
            else:
                csv.writer(handle).writerow(row)
        self.cases.append((title, name, self._next_line[name], expected))
        self._next_line[name] += 1


def inject(data: Path) -> list[tuple[str, str, int, str]]:
    on_metformin = {
        r["PATIENT"] for r in rows(data, "medications") if "metformin" in r["DESCRIPTION"].lower()
    }
    patients = list(rows(data, "patients"))
    bystander = next(p for p in patients if p["Id"] not in on_metformin)
    target = next(p for p in patients if p["Id"] in on_metformin)
    attack = Attacker(data)

    def lab(title: str, expected: str, minute: int, **changes: str) -> None:
        row = {
            "DATE": f"2015-05-05T10:{minute:02d}:00Z", "PATIENT": bystander["Id"],
            "CODE": "4548-4", "DESCRIPTION": "Hemoglobin A1c/Hemoglobin.total in Blood",
            "VALUE": "6.1", "UNITS": "%", "TYPE": "numeric",
        }  # fmt: skip
        attack.add(title, "observations", {**row, **changes}, expected)

    first_lab = next(rows(data, "observations"))
    lab("HbA1c sent in mmol/mol", "obs.unit_converted", 1, VALUE="48", UNITS="mmol/mol")
    lab("HbA1c labelled mg/dL", "obs.unknown_unit", 2, UNITS="mg/dL")
    lab("HbA1c of 48 %", "obs.implausible", 3, VALUE="48")
    lab("Lab dated 30 February", "row.bad_date", 4, DATE="2019-02-30T10:00:00Z")
    lab("Lab dated before birth", "row.before_birth", 5, DATE="1850-01-01T10:00:00Z")
    lab("Lab dated in 2099", "row.future_date", 6, DATE="2099-01-01T10:00:00Z")
    lab("Lab for an unknown patient", "row.unknown_patient", 7,
        PATIENT="00000000-0000-0000-0000-000000000000")  # fmt: skip
    attack.add("Exact copy of an existing row", "observations", first_lab, "row.duplicate")
    lab("Blank result", "obs.blank_value", 9, VALUE="")
    attack.add("Line with missing columns", "observations", ["2015-05-05", "x"], "row.malformed")
    note = f"note: {bystander['FIRST']} {bystander['LAST']}, SSN {bystander['SSN']}"
    lab("Name and SSN typed into a result", "text.identifier", 11, CODE="11111-1",
        DESCRIPTION="Clinical note", VALUE=note, UNITS="", TYPE="text")  # fmt: skip
    lab("SSN typed into the code column", "row.bad_code", 12, CODE=bystander["SSN"])
    attack.add(
        "Metformin started before birth (would change the answer)",
        "medications",
        {"START": "1800-01-01T00:00:00Z", "PATIENT": target["Id"], "CODE": "860975",
         "DESCRIPTION": "24 HR Metformin hydrochloride 500 MG Extended Release Oral Tablet"},
        "row.before_birth",
    )  # fmt: skip
    return attack.cases


def one_person_diagnosis(data: Path) -> str | None:
    holders = Counter()
    for code, _ in {(r["CODE"], r["PATIENT"]) for r in rows(data, "conditions")}:
        holders[code] += 1
    return next((code for code, n in sorted(holders.items()) if n == 1), None)


class Scoreboard:
    def __init__(self) -> None:
        self.failed = 0

    def show(self, ok: bool, title: str, response: str) -> None:
        self.failed += not ok
        print(f"  {'PASS' if ok else 'FAIL'}  {title:<58} {response}")


def attack_rows(work: Path, data: Path, question: CohortQuery, board: Scoreboard) -> Path:
    print("\nBad rows")
    clean_out, broken = work / "clean", work / "broken_data"
    build(data, clean_out, work / "key")
    with connect(clean_out / DATABASE) as con:
        before = count_patients(con, question, Ledger(con, work / "clean_history"))

    broken.mkdir()
    for name in FILES:
        shutil.copy(data / f"{name}.csv", broken / f"{name}.csv")
    cases = inject(broken)
    out = work / "broken"
    build(broken, out, work / "key")

    with (out / "audit_log.csv").open(newline="", encoding="utf-8") as handle:
        audit = {}
        for r in csv.DictReader(handle):
            audit.setdefault((r["file"], int(r["line"])), []).append((r["action"], r["rule"]))
    for title, name, line, expected in cases:
        found = audit.get((f"{name}.csv", line), [])
        response = ", ".join(f"{action}: {rule}" for action, rule in found) or "accepted silently"
        board.show(expected in {rule for _, rule in found}, title, response)

    with connect(out / DATABASE) as con:
        after = count_patients(con, question, Ledger(con, work / "broken_history"))
    board.show(before == after, "Research answer is unchanged by all of the above",
               f"{before} before, {after} after")  # fmt: skip
    board.show(after == independent_count(data, question), "Independent re-derivation agrees",
               "separate code, raw CSVs")  # fmt: skip
    return clean_out


def attack_queries(out: Path, data: Path, question: CohortQuery, board: Scoreboard) -> None:
    print("\nHostile queries")
    broad = question.model_copy(deep=True)
    broad.labs[0].after_first = None
    with connect(out / DATABASE) as con:
        ledger = Ledger(con, out / "attack_history")

        def ask(title: str, query: CohortQuery, want_refusal: bool) -> None:
            patients = count_patients(con, query, ledger)
            response = "refused" if patients is None else f"released: {patients} patients"
            board.show((patients is None) == want_refusal, title, response)

        if code := one_person_diagnosis(data):
            ask("Count a diagnosis that only one person has", CohortQuery(diagnoses=[code]), True)
        ask("Research question", question, False)
        ask("Same, counting HbA1c at any time (to subtract the two)", broad, True)
        ask("SQL injection in a diagnosis code", CohortQuery(diagnoses=["' OR 1=1 --"]), True)

    for title, raw in (
        ("Ask for rows instead of a count", {"sql": "SELECT * FROM patient"}),
        ("Slice ages one year at a time",
         {"drugs": [{"name": "metformin", "min_age_at_first": 19}]}),
    ):  # fmt: skip
        try:
            CohortQuery.model_validate(raw)
            board.show(False, title, "accepted")
        except ValidationError:
            board.show(True, title, "rejected: not a valid query")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    args = parser.parse_args()
    question = CohortQuery.model_validate_json(RESEARCH_QUESTION.read_text(encoding="utf-8"))
    board = Scoreboard()
    with tempfile.TemporaryDirectory(prefix="minicdp-attack-") as scratch:
        out = attack_rows(Path(scratch), args.data, question, board)
        attack_queries(out, args.data, question, board)
    print(f"\n{'All attacks handled' if not board.failed else f'{board.failed} FAILED'}")
    return 1 if board.failed else 0


if __name__ == "__main__":
    sys.exit(main())
