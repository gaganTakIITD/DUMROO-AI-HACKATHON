"""Regressions for every defect an adversarial review found. Each one failed before its fix."""

import pytest
from conftest import AS_OF, HBA1C, T2D, standard

from minicdp.cli import main
from minicdp.ingest import InputError
from minicdp.query import CohortQuery, count_patients
from minicdp.verify import independent_count

QUESTION = CohortQuery(
    diagnoses=[T2D],
    drugs=[{"name": "metformin", "min_age_at_first": 18}],
    labs=[{"code": HBA1C, "op": ">", "value": 5.7, "after_first": "metformin"}],
)


def answer(built):
    with built.connect() as con:
        return count_patients(con, QUESTION, built.ledger(con))


def everything(built) -> str:
    parts = [
        p.read_text(encoding="utf-8")
        for p in built.out.iterdir()
        if p.suffix in {".csv", ".json", ".md"}
    ]
    with built.connect() as con:
        for (table,) in con.execute("SHOW TABLES").fetchall():
            parts += [str(row) for row in con.execute(f"SELECT * FROM {table}").fetchall()]
    return "\n".join(parts).casefold()


def note_from_many(folder, text, **kwargs):
    """The same free text on 12 patients, so rarity alone would not remove it."""
    for row in folder.rows["patients"][10:22]:
        folder.lab(row["Id"], text, code="1111-1", kind="text", unit="", **kwargs)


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
    assert text.casefold() not in everything(make_build(folder))


def test_identifier_typed_as_a_code_rejects_the_row_not_the_build(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.diagnosis(folder.rows["patients"][50]["Id"], code="999000001")  # an SSN, no dashes
    built = make_build(folder)
    assert "999000001" not in everything(built)
    assert any(rule == "row.identifier_in_code" for _, _, rule in built.audit())


@pytest.mark.parametrize("unit", ["call Zed Quill", "617-555-0142"])
def test_free_text_in_units_is_rejected(make_build, tmp_path, unit):
    folder = standard(tmp_path / "data")
    folder.lab(folder.rows["patients"][50]["Id"], "4", code="3333-3", unit=unit)
    built = make_build(folder)
    assert unit.casefold() not in everything(built)
    assert any(rule == "obs.unknown_unit" for _, _, rule in built.audit())


def test_free_text_in_a_drug_description_is_not_published(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.drug(
        folder.rows["patients"][50]["Id"],
        text="Call spouse Zed Quill 617-555-0142 DOB 1960-01-01",
        code="55555",
    )
    assert "zed" not in everything(make_build(folder))


def test_junk_values_neither_stop_the_build_nor_erase_data(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    for row in folder.rows["patients"][:12]:
        folder.lab(row["Id"], "Never smoker", code="72166-2", kind="text", unit="")
    folder.lab(folder.rows["patients"][0]["Id"], "6")["ENCOUNTER"] = "never"
    folder.lab(T2D, "6")  # a diagnosis code in the PATIENT column
    folder.rows["patients"][50]["LAST"] = "Metformin"

    built = make_build(folder)

    assert answer(built) == 25
    with built.connect() as con:
        kept = con.execute(
            "SELECT count(*) FROM observation WHERE value_text = 'Never smoker'"
        ).fetchone()
    assert kept == (12,)


def test_names_on_an_unreadable_patient_line_are_still_screened(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    note_from_many(folder, "spoke to Zyxwvut today")
    data = folder.write()
    with (data / "patients.csv").open("a", encoding="utf-8") as handle:
        handle.write("abc,1970-01-01,,999-11-2222,Zyxwvut\n")  # too few columns
    folder.write = lambda: data
    assert "zyxwvut" not in everything(make_build(folder))


def test_extra_columns_cannot_clash_with_internal_names(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.rows["patients"].append(dict(folder.rows["patients"][0]))
    data = folder.write()
    for path in data.glob("*.csv"):
        lines = path.read_text(encoding="utf-8").splitlines()
        lines = [lines[0] + ",line,n,rule,birth,copy_no,CODE_"] + [
            row + ",1,2,999-00-0007,x,y,z" for row in lines[1:]
        ]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    folder.write = lambda: data

    built = make_build(folder)

    assert answer(built) == 25
    assert built.report["tables"]["patients"] == {"read": 56, "kept": 55, "dropped": 1}


def test_a_repeated_column_is_reported_cleanly(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    data = folder.write()
    path = data / "conditions.csv"
    path.write_text(
        path.read_text(encoding="utf-8").replace("DESCRIPTION", "DESCRIPTION,CODE", 1),
        encoding="utf-8",
    )
    folder.write = lambda: data
    with pytest.raises(InputError, match="more than once"):
        make_build(folder)


def test_independent_check_copes_with_bad_rows(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    patient = folder.rows["patients"][30]["Id"]  # HbA1c 5.5, so a bad "48" would flip them
    folder.lab(patient, "48")
    data = folder.write()
    with (data / "observations.csv").open("ab") as handle:
        handle.write(b"2012-01-01,trunc\r\n")
        handle.write(f"2012-01-01,{patient},,{HBA1C},Jos".encode() + b"\xe9,9,%,numeric\r\n")
    with (data / "medications.csv").open("ab") as handle:
        handle.write(b"2012-01-01\r\n")
    folder.write = lambda: data

    built = make_build(folder)

    assert answer(built) == independent_count(data, QUESTION, AS_OF) == 25


@pytest.mark.parametrize("name", ["Metformin HCl 500 MG", "Metformin ER 500 MG", "metformin XR"])
def test_metformin_is_found_under_its_abbreviations(make_build, tmp_path, name):
    folder = standard(tmp_path / "data")
    for row in folder.rows["medications"]:
        row["DESCRIPTION"] = name
    assert answer(make_build(folder)) == 25


def test_demographic_spellings_are_normalised_and_oddities_logged(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.rows["patients"][0].update(GENDER="Female", RACE="White", ETHNICITY="Not Hispanic")
    folder.rows["patients"][1].update(RACE="martian")
    built = make_build(folder)
    with built.connect() as con:
        values = con.execute(
            "SELECT count(*) FILTER (sex = 'F'), count(*) FILTER (race = 'unknown'), "
            "count(*) FILTER (ethnicity = 'nonhispanic') FROM patient"
        ).fetchone()
    assert values == (55, 1, 55)
    assert built.rules_on("patients.csv", 3) == {"patient.unknown_value"}


def test_a_date_only_stop_on_the_start_day_is_fine(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.drug(folder.rows["patients"][50]["Id"], stop="2010-01-01")
    assert not any(rule == "stop.before_start" for _, _, rule in make_build(folder).audit())


def test_line_numbers_survive_fields_that_span_lines(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    patient = folder.rows["patients"][0]["Id"]
    folder.lab(patient, "two\n\nlines and a blank", code="4444-4", kind="text", unit="")
    folder.lab(patient, "")
    built = make_build(folder)
    line = (folder.path / "observations.csv").read_text(encoding="utf-8").splitlines()
    assert built.rules_on("observations.csv", len(line)) == {"obs.blank_value"}


def test_four_queries_cannot_be_combined_to_isolate_three_people(make_build, tmp_path):
    """A - A&X - A&Y + A&X&Y = 3, although every pair differs by 10 or more."""
    folder = standard(tmp_path / "data")
    ids = [row["Id"] for row in folder.rows["patients"]]
    for index, patient in enumerate(ids[:43]):
        folder.diagnosis(patient, code="100")
        if index < 25:  # X: 0-24
            folder.diagnosis(patient, code="200")
        if index < 10 or 25 <= index < 40:  # Y: 0-9 and 25-39; 40-42 have neither
            folder.diagnosis(patient, code="300")
    built = make_build(folder)

    with built.connect() as con:
        ledger = built.ledger(con)
        results = [
            count_patients(con, CohortQuery(diagnoses=codes), ledger)
            for codes in (["100"], ["100", "200"], ["100", "300"], ["100", "200", "300"])
        ]

    assert results[:2] == [43, 25]
    assert None in results[2:]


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
    assert max(span) / 365.25 < 90  # was 109 years
    assert len(set(span)) == 4  # order is kept


def test_owner_still_sees_a_large_count_that_researchers_are_refused(make_build, tmp_path, capsys):
    """29 of 30 match: the API refuses (it would expose the other one), `verify` explains."""
    folder = standard(tmp_path / "data")
    for table, rows in folder.rows.items():
        keep = {r["Id"] for r in folder.rows["patients"][:25]} | {folder.rows["patients"][25]["Id"]}
        folder.rows[table] = [r for r in rows if r.get("PATIENT", r.get("Id")) in keep]
    built = make_build(folder)
    query = tmp_path / "question.json"
    query.write_text(QUESTION.model_dump_json(), encoding="utf-8")

    assert answer(built) is None
    code = main(["verify", str(query), "--data", str(built.data), "--out", str(built.out),
                 "--as-of", AS_OF.isoformat()])  # fmt: skip

    printed = capsys.readouterr().out
    assert code == 0
    assert "Refused" in printed and "pipeline answer:    25" in printed and "MATCH" in printed
