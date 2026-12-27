"""Nothing identifying comes out, and shifting dates changes no answer."""

from datetime import date

import pytest
from conftest import QUESTION, standard

from minicdp.cli import main
from minicdp.query import count_patients
from minicdp.verify import independent_count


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


def note_from_many(folder, text, **kwargs):
    """The same free text on 12 patients, so rarity alone would not remove it."""
    for row in folder.rows["patients"][10:22]:
        folder.lab(row["Id"], text, code="1111-1", kind="text", unit="", **kwargs)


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


@pytest.mark.parametrize(
    "text",
    [
        "seen by mary ann today",
        "o'brien attended",
        "de la cruz, follow up",
        "MRN-999-00-0001",
        "SSN999000001",
        "999000001",
        "Firstname1_Lastname1",
        "Firstname1-Lastname1",
    ],
)
def test_identifiers_are_recognised_however_they_are_written(make_build, tmp_path, text):
    folder = standard(tmp_path / "data")
    folder.rows["patients"][1].update(FIRST="Mary Ann", LAST="O'Brien", MAIDEN="De La Cruz")
    note_from_many(folder, text)
    assert text.casefold() not in _all_text(make_build(folder)).casefold()


def test_identifier_typed_as_a_code_rejects_the_row_not_the_build(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.diagnosis(folder.rows["patients"][50]["Id"], code="999000001")  # an SSN, no dashes
    built = make_build(folder)
    assert "999000001" not in _all_text(built).casefold()
    assert any(rule == "row.identifier_in_code" for _, _, rule in built.audit())


def test_identifiers_typed_as_numbers_or_units_do_not_get_through(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.rows["patients"][0]["LAST"] = "Smithers"
    patient = folder.rows["patients"][50]["Id"]
    folder.lab(patient, "999000001", code="5555-5", unit="mg")  # an SSN without dashes
    folder.lab(patient, "3", code="6666-6", unit="Smithers")
    built = make_build(folder)

    with built.connect() as con:
        found = str(con.execute("SELECT code, value_num, unit FROM observation").fetchall())
    assert "999000001" not in found and "Smithers" not in found
    assert any(rule == "row.identifier_in_code" for _, _, rule in built.audit())


@pytest.mark.parametrize("unit", ["call Zed Quill", "617-555-0142"])
def test_free_text_in_units_is_rejected(make_build, tmp_path, unit):
    folder = standard(tmp_path / "data")
    folder.lab(folder.rows["patients"][50]["Id"], "4", code="3333-3", unit=unit)
    built = make_build(folder)
    assert unit.casefold() not in _all_text(built).casefold()
    assert any(rule == "obs.unknown_unit" for _, _, rule in built.audit())


def test_free_text_in_a_drug_description_is_not_published(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.drug(
        folder.rows["patients"][50]["Id"],
        text="Call spouse Zed Quill 617-555-0142 DOB 1960-01-01",
        code="55555",
    )
    assert "zed" not in _all_text(make_build(folder)).casefold()


def test_rare_free_text_is_removed(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    patient = folder.rows["patients"][0]["Id"]
    folder.lab(patient, "lives next to the red barn", code="2222-2", kind="text", unit="")
    built = make_build(folder)
    assert "red barn" not in _all_text(built)


def test_a_surname_that_is_also_a_category_is_not_a_leak(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.rows["patients"][0]["LAST"] = "White"
    built = make_build(folder)
    assert built.report["tables"]["patients"]["kept"] == 55


def test_names_on_an_unreadable_patient_line_are_still_screened(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    note_from_many(folder, "spoke to Zyxwvut today")
    data = folder.write()
    with (data / "patients.csv").open("a", encoding="utf-8") as handle:
        handle.write("abc,1970-01-01,,999-11-2222,Zyxwvut\n")  # too few columns
    folder.write = lambda: data
    assert "zyxwvut" not in _all_text(make_build(folder)).casefold()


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


def test_the_record_span_does_not_reveal_ages_over_90(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    patient = folder.patient(200, born="1910-01-01")
    folder.lab(patient, "5.0", when="1911-01-01T00:00:00Z")
    for year in (2005, 2010, 2020):  # ages 95, 100 and 110
        folder.lab(patient, "5.0", when=f"{year}-06-01T00:00:00Z")
    built = make_build(folder)
    with built.connect() as con:
        ages, span = zip(
            *con.execute(
                "SELECT age_at_obs, obs_date - min(obs_date) OVER (PARTITION BY patient_key) "
                "FROM observation WHERE patient_key IN (SELECT patient_key FROM observation "
                "GROUP BY 1 HAVING count(*) = 4) ORDER BY obs_date"
            ).fetchall(),
            strict=True,
        )
    assert ages == (1, 90, 90, 90)
    assert max(span) / 365.25 < 90
    assert len(set(span)) == 4  # order is kept


def test_a_short_key_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MINICDP_KEY", "guessme")
    data = standard(tmp_path / "data").write()

    assert main(["run", "--data", str(data), "--out", str(tmp_path / "out")]) == 2
    assert "at least 32 characters" in capsys.readouterr().err
    assert not (tmp_path / "out" / "clinical.duckdb").exists()
