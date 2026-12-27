"""A tiny, entirely made-up data folder in the same layout as the real one."""

from __future__ import annotations

import csv
import uuid
from datetime import date
from pathlib import Path

import pytest

from minicdp.config import REQUIRED_COLUMNS
from minicdp.pipeline import DATABASE, build
from minicdp.query import CohortQuery, Ledger, connect, count_patients

AS_OF = date(2026, 12, 27)
KEY = "a" * 64
T2D, HBA1C, METFORMIN = "44054006", "4548-4", "24 HR Metformin 500 MG Extended Release Oral Tablet"
RESEARCH_QUESTION = Path(__file__).parents[1] / "queries" / "research_question.json"
QUESTION = CohortQuery.model_validate_json(RESEARCH_QUESTION.read_text(encoding="utf-8"))


class Folder:
    """Collects rows, then writes the four CSV files."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.rows: dict[str, list[dict[str, str]]] = {name: [] for name in REQUIRED_COLUMNS}

    def add(self, table: str, **values: str) -> dict[str, str]:
        row = {column: "" for column in REQUIRED_COLUMNS[table]}
        row.update(values)
        self.rows[table].append(row)
        return row

    def patient(self, number: int, born: str = "1970-06-15", **values: str) -> str:
        identity = str(uuid.UUID(int=number))
        fields = dict(
            Id=identity, BIRTHDATE=born, SSN=f"999-00-{number:04d}", DRIVERS=f"S99{number:06d}",
            PASSPORT=f"X{number:07d}X", FIRST=f"Firstname{number}", LAST=f"Lastname{number}",
            ADDRESS=f"{number} Imaginary Street", GENDER="F", RACE="white",
            ETHNICITY="nonhispanic",
        )  # fmt: skip
        self.add("patients", **{**fields, **values})
        return identity

    def diagnosis(self, patient: str, code: str = T2D, start: str = "2008-01-01") -> None:
        name = "Diabetes" if code == T2D else "Something else"
        self.add("conditions", START=start, PATIENT=patient, ENCOUNTER=str(uuid.uuid4()),
                 CODE=code, DESCRIPTION=name)  # fmt: skip

    def drug(self, patient: str, start: str = "2010-01-01T09:00:00Z", text: str = METFORMIN,
             code: str = "860975", stop: str = "") -> dict[str, str]:  # fmt: skip
        return self.add("medications", START=start, STOP=stop, PATIENT=patient,
                        ENCOUNTER=str(uuid.uuid4()), CODE=code, DESCRIPTION=text)  # fmt: skip

    def lab(self, patient: str, value: str, when: str = "2011-03-01T09:00:00Z",
            code: str = HBA1C, unit: str = "%", kind: str = "numeric",
            name: str = "Hemoglobin A1c") -> dict[str, str]:  # fmt: skip
        return self.add("observations", DATE=when, PATIENT=patient, ENCOUNTER=str(uuid.uuid4()),
                        CODE=code, DESCRIPTION=name, VALUE=value, UNITS=unit,
                        TYPE=kind)  # fmt: skip

    def write(self) -> Path:
        self.path.mkdir(parents=True, exist_ok=True)
        for table, rows in self.rows.items():
            with (self.path / f"{table}.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, REQUIRED_COLUMNS[table])
                writer.writeheader()
                writer.writerows(rows)
        return self.path


def standard(path: Path) -> Folder:
    """25 patients who match the research question, 15 who miss it on HbA1c, 15 others."""
    folder = Folder(path)
    for number in range(1, 56):
        patient = folder.patient(number)
        if number <= 40:
            folder.diagnosis(patient)
            folder.drug(patient)
            folder.lab(patient, "6.5" if number <= 25 else "5.5")
        else:
            folder.lab(patient, "5.0")
    return folder


class Built:
    def __init__(self, data: Path, out: Path, report: dict) -> None:
        self.data, self.out, self.report = data, out, report

    def connect(self):
        return connect(self.out / DATABASE)

    def ledger(self, con) -> Ledger:
        return Ledger(con, self.out / "test_history.txt")

    def audit(self) -> list[tuple[str, int, str]]:
        with (self.out / "audit_log.csv").open(newline="", encoding="utf-8") as handle:
            return [(r["file"], int(r["line"]), r["rule"]) for r in csv.DictReader(handle)]

    def rules_on(self, file: str, line: int) -> set[str]:
        return {rule for f, n, rule in self.audit() if f == file and n == line}


def answer(built):
    """The research question, as a researcher would be answered."""
    with built.connect() as con:
        return count_patients(con, QUESTION, built.ledger(con))


@pytest.fixture
def make_build(tmp_path, monkeypatch):
    """build(folder) -> Built, with a fixed key and date."""
    monkeypatch.setenv("MINICDP_KEY", KEY)

    def run(folder: Folder, name: str = "out") -> Built:
        data = folder.write()
        out = tmp_path / name
        report = build(data, out, tmp_path / "unused.key", AS_OF)
        return Built(data, out, report)

    return run
