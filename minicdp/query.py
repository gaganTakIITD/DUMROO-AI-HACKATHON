"""The only way into the dataset for researchers: patient counts, with disclosure control.

There is no free-form SQL and nothing returns a row. A query is a list of criteria that
must all hold; the answer is a number or one uniform refusal.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Annotated, Literal

import duckdb
from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from minicdp.config import MIN_COHORT

# Coarse age bands, so ages cannot be sliced year by year.
AgeBand = Literal[0, 18, 30, 40, 50, 60, 65, 70, 80]
MAX_CRITERIA = 6
HISTORY = "query_history.txt"

REFUSAL = (
    f"Refused: the answer could point to individuals. Groups under {MIN_COHORT} patients, and "
    f"groups that would isolate fewer than {MIN_COHORT} when combined with earlier answers, "
    "are not reported."
)


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


def _clean_text(value: str) -> str:
    """Refuse text that is not valid Unicode (a lone surrogate would crash the database)."""
    try:
        value.encode()
    except UnicodeEncodeError:
        raise ValueError("text must be valid Unicode") from None
    return value


class Drug(_Strict):
    name: str = Field(min_length=2, max_length=60, description="Generic ingredient, e.g. metformin")
    min_age_at_first: AgeBand = 0

    @field_validator("name")
    @classmethod
    def lower_case(cls, value: str) -> str:
        return _clean_text(value).strip().lower()


class LabResult(_Strict):
    code: str = Field(pattern=r"^[0-9A-Z-]{1,20}$", description="LOINC code, e.g. 4548-4")
    op: Literal[">", ">=", "<", "<="]
    value: float = Field(allow_inf_nan=False, description="In the test's unit; 1 decimal")
    after_first: str | None = Field(
        default=None, max_length=60, description="Only results on a later day than this drug began"
    )

    @field_validator("value")
    @classmethod
    def coarse(cls, value: float) -> float:
        if round(value, 1) != value:
            raise ValueError("lab thresholds may have at most 1 decimal place")
        return value

    @field_validator("after_first")
    @classmethod
    def lower_case(cls, value: str | None) -> str | None:
        return _clean_text(value).strip().lower() if value else None


class CohortQuery(_Strict):
    """Patients who match every criterion."""

    diagnoses: list[Annotated[str, Field(max_length=40), AfterValidator(_clean_text)]] = Field(
        default_factory=list, max_length=MAX_CRITERIA
    )
    drugs: list[Drug] = Field(default_factory=list, max_length=MAX_CRITERIA)
    labs: list[LabResult] = Field(default_factory=list, max_length=MAX_CRITERIA)


Predicate = tuple[str, tuple]  # one SQL condition on patient_key, and its parameters


def _diagnosis(code: str) -> Predicate:
    sql = "patient_key IN (SELECT patient_key FROM condition WHERE code = ?)"
    return sql, (code.strip(),)


def _drug(drug: Drug) -> Predicate:
    sql = (
        "patient_key IN (SELECT patient_key FROM first_exposure "
        "WHERE ingredient = ? AND age_at_first >= ?)"
    )
    return sql, (drug.name, drug.min_age_at_first)


def _lab(lab: LabResult) -> Predicate:
    # lab.op is one of four fixed strings (checked by the model), so it is safe to inline.
    if not lab.after_first:
        sql = f"""patient_key IN (
            SELECT patient_key FROM observation WHERE code = ? AND value_num {lab.op} ?)"""
        return sql, (lab.code, lab.value)
    sql = f"""patient_key IN (
        SELECT o.patient_key FROM observation o JOIN first_exposure f USING (patient_key)
        WHERE f.ingredient = ? AND o.obs_date > f.first_date
          AND o.code = ? AND o.value_num {lab.op} ?)"""
    return sql, (lab.after_first, lab.code, lab.value)


def matching_patients(con: duckdb.DuckDBPyConnection, query: CohortQuery) -> set[str]:
    """Pseudonymous keys of the matching patients. Internal: never returned to a caller."""
    items = [_diagnosis(code) for code in query.diagnoses]
    items += [_drug(drug) for drug in query.drugs]
    items += [_lab(lab) for lab in query.labs]
    where = " AND ".join(sql for sql, _ in items) or "true"
    params = [value for _, values in items for value in values]
    rows = con.execute(f"SELECT patient_key FROM patient WHERE {where}", params).fetchall()
    return {key for (key,) in rows}


class Ledger:
    """What has been released, so that answers cannot be combined to single anyone out.

    The released groups cut the population into cells: patients no released answer tells
    apart. Anything obtained by adding and subtracting answers is made of whole cells. So a
    new group is released only if every cell it creates still holds at least MIN_COHORT
    patients, however many queries came before. Repeating a released query changes nothing.
    """

    def __init__(self, con: duckdb.DuckDBPyConnection, path: Path) -> None:
        keys = [k for (k,) in con.execute("SELECT patient_key FROM patient ORDER BY 1").fetchall()]
        self._bit = {key: 1 << position for position, key in enumerate(keys)}
        self._path = path
        self._lock = threading.Lock()

    def _released(self) -> list[int]:
        if not self._path.exists():
            return []
        return [int(line, 16) for line in self._path.read_text(encoding="utf-8").split()]

    @staticmethod
    def _split(cells: list[int], group: int) -> list[int]:
        return [part for cell in cells for part in (cell & group, cell & ~group) if part]

    def release(self, members: set[str]) -> bool:
        """Record the group and return True, or return False if it must not be reported."""
        group = sum(self._bit[key] for key in members)
        with self._lock:
            released = self._released()
            cells = [(1 << len(self._bit)) - 1]  # everyone
            for earlier in released:
                cells = self._split(cells, earlier)
            if any(part.bit_count() < MIN_COHORT for part in self._split(cells, group)):
                return False
            if group not in released:
                with self._path.open("a", encoding="utf-8") as handle:
                    handle.write(f"{group:x}\n")
        return True


def count_patients(
    con: duckdb.DuckDBPyConnection, query: CohortQuery, ledger: Ledger
) -> int | None:
    """The number of matching patients, or None if releasing it would be unsafe."""
    members = matching_patients(con, query)
    if len(members) < MIN_COHORT or not ledger.release(members):
        return None
    return len(members)


_GROUPINGS = {
    "diagnoses": """SELECT code, max(description) AS name, count(DISTINCT patient_key) AS patients
                    FROM condition GROUP BY code""",
    "drugs": """SELECT ingredient AS code, ingredient AS name,
                       count(DISTINCT patient_key) AS patients
                FROM first_exposure GROUP BY ingredient""",
    "labs": """SELECT code, max(test_name) AS name, count(DISTINCT patient_key) AS patients
               FROM observation WHERE value_num IS NOT NULL GROUP BY code""",
}
Grouping = Literal["diagnoses", "drugs", "labs"]


def counts_by(con: duckdb.DuckDBPyConnection, grouping: Grouping) -> list[dict]:
    """A catalogue for discovery: patients per diagnosis, drug or lab test.

    Counts are rounded down to a multiple of MIN_COHORT (and smaller groups left out), so
    the list cannot be subtracted from exact answers. Ask /count for an exact number.
    """
    rows = con.execute(
        f"""SELECT code, name, patients // {MIN_COHORT} * {MIN_COHORT} AS at_least
            FROM ({_GROUPINGS[grouping]}) WHERE patients >= {MIN_COHORT}
            ORDER BY at_least DESC, code"""
    ).fetchall()
    return [{"code": code, "name": name, "patients_at_least": n} for code, name, n in rows]


def connect(database: Path) -> duckdb.DuckDBPyConnection:
    if not database.is_file():
        raise FileNotFoundError(f"{database} not found: run `minicdp run --data DIR` first")
    return duckdb.connect(str(database), read_only=True, config={"enable_external_access": False})
