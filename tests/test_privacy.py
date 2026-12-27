"""Nothing identifying comes out, and shifting dates changes no answer."""

from datetime import date

import pytest
from conftest import HBA1C, standard

from minicdp.query import CohortQuery, count_patients
from minicdp.verify import independent_count

QUESTION = CohortQuery.model_validate_json(
    (__import__("pathlib").Path(__file__).parents[1] / "queries/research_question.json").read_text(
        encoding="utf-8"
    )
)


def _all_text(built) -> str:
    """Every value in the database and every other output file, as one string."""
    parts = [
        p.read_text(encoding="utf-8")
        for p in built.out.iterdir()
        if p.suffix in {".csv", ".json", ".md"}
    ]
    with built.connect() as con:
        for (table,) in con.execute("SHOW TABLES").fetchall():
            parts += [str(row) for row in con.execute(f"SELECT * FROM {table}").fetchall()]
    return "\n".join(parts)


def test_no_identifier_reaches_any_output(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    patient = folder.rows["patients"][0]
    # Identifiers planted in every free-text field, shared by enough patients to be "common".
    for row in folder.rows["patients"][:12]:
        note = f"Seen Firstname1 Lastname1 {patient['SSN']} at 1 Imaginary Street"
        folder.lab(row["Id"], note, code="1111-1", kind="text", unit="", name=note)
        folder.drug(row["Id"], text=f"{patient['LAST']} 5 MG Oral Tablet", code="12345")

    built = make_build(folder)
    output = _all_text(built)

    for row in folder.rows["patients"]:
        for field in ("Id", "SSN", "DRIVERS", "PASSPORT", "LAST", "ADDRESS"):
            assert row[field] not in output, field
    for row in folder.rows["medications"] + folder.rows["observations"]:
        assert row["ENCOUNTER"] not in output
    assert "Firstname1" not in output
    assert any(rule == "text.identifier" for _, _, rule in built.audit())


def test_a_surname_that_is_also_a_category_is_not_a_leak(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.rows["patients"][0]["LAST"] = "White"
    built = make_build(folder)
    assert built.report["tables"]["patients"]["kept"] == 55


def test_rare_free_text_is_removed(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    patient = folder.rows["patients"][0]["Id"]
    folder.lab(patient, "lives next to the red barn", code="2222-2", kind="text", unit="")
    built = make_build(folder)
    assert "red barn" not in _all_text(built)


def test_shift_is_one_offset_per_patient_across_files(make_build, tmp_path):
    built = make_build(standard(tmp_path / "data"))
    with built.connect() as con:
        offsets = con.execute(
            """
            SELECT DISTINCT c.start_date - DATE '2008-01-01' AS diagnosis,
                   m.start_date - DATE '2010-01-01' AS drug,
                   o.obs_date - DATE '2011-03-01' AS lab
            FROM condition c JOIN medication m USING (patient_key)
            JOIN observation o USING (patient_key)
            """
        ).fetchall()
    assert all(a == b == c and -365 <= a <= -1 for a, b, c in offsets)
    assert len({a for a, _, _ in offsets}) > 1  # patients do not all move together


@pytest.mark.parametrize("key", ["1" * 64, "2" * 64, "3" * 64])
def test_answer_does_not_depend_on_the_shift(make_build, tmp_path, monkeypatch, key):
    folder = standard(tmp_path / "data")
    built = make_build(folder)
    monkeypatch.setenv("MINICDP_KEY", key)
    from minicdp.pipeline import build

    build(built.data, built.out, tmp_path / "k", date(2026, 12, 27))
    with built.connect() as con:
        assert count_patients(con, QUESTION, built.ledger(con)) == 25
    assert independent_count(built.data, QUESTION) == 25


def test_ids_are_stable_for_a_key_and_differ_between_keys(make_build, tmp_path, monkeypatch):
    def keys(built):
        with built.connect() as con:
            return con.execute("SELECT patient_key FROM patient ORDER BY 1").fetchall()

    folder = standard(tmp_path / "data")
    first, again = make_build(folder, "a"), make_build(folder, "b")
    monkeypatch.setenv("MINICDP_KEY", "b" * 64)
    from minicdp.pipeline import build

    build(first.data, tmp_path / "c", tmp_path / "k", date(2026, 12, 27))
    other = type(first)(first.data, tmp_path / "c", {})
    assert keys(first) == keys(again) != keys(other)


def test_age_is_taken_from_true_dates(make_build, tmp_path):
    """18th birthdays across leap years, which shifted dates alone would get wrong."""
    folder = standard(tmp_path / "data")
    cases = [("2000-03-01", "2018-03-01", 18), ("2000-03-02", "2018-03-01", 17),
             ("2000-02-29", "2018-02-28", 17), ("2000-02-29", "2018-03-01", 18),
             ("1915-01-01", "2015-01-01", 90)]  # fmt: skip
    for number, (born, started, _) in enumerate(cases, start=100):
        folder.drug(folder.patient(number, born=born), start=f"{started}T00:00:00Z",
                    text=f"Testdrug{number} 1 MG Oral Tablet", code=str(number))  # fmt: skip
    built = make_build(folder)
    with built.connect() as con:
        ages = dict(con.execute("SELECT code, age_at_start FROM medication").fetchall())
    assert [ages[str(n)] for n in range(100, 105)] == [age for *_, age in cases]


def test_same_day_test_does_not_count_as_after(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    for row in folder.rows["patients"][25:40]:  # diabetic, on metformin, HbA1c 5.5 later
        folder.lab(row["Id"], "9.0", code=HBA1C, when="2010-01-01T23:59:59Z")
    built = make_build(folder)
    with built.connect() as con:
        assert count_patients(con, QUESTION, built.ledger(con)) == 25
