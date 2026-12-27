"""Cleaning rules: each bad row is caught for the right reason and nothing else is."""

import pytest
from conftest import AS_OF, HBA1C, QUESTION, T2D, answer, standard

from minicdp.query import count_patients
from minicdp.verify import independent_count


def test_clean_input_is_untouched(make_build, tmp_path):
    built = make_build(standard(tmp_path / "data"))
    assert all(t["dropped"] == 0 for t in built.report["tables"].values())


@pytest.mark.parametrize(
    ("changes", "rule"),
    [
        ({"VALUE": "7.0", "UNITS": "mg/dL"}, "obs.unknown_unit"),
        ({"VALUE": "48"}, "obs.implausible"),
        ({"VALUE": ""}, "obs.blank_value"),
        ({"VALUE": "high"}, "obs.not_numeric"),
        ({"VALUE": "NaN"}, "obs.not_numeric"),
        ({"DATE": "2019-02-30T10:00:00Z"}, "row.bad_date"),
        ({"DATE": "yesterday"}, "row.bad_date"),
        ({"DATE": "1960-01-01T10:00:00Z"}, "row.before_birth"),
        ({"DATE": "2099-01-01T10:00:00Z"}, "row.future_date"),
        ({"PATIENT": "nobody"}, "row.unknown_patient"),
        ({"PATIENT": ""}, "row.blank_patient"),
        ({"CODE": "999-00-0001"}, "row.bad_code"),
    ],
)
def test_bad_lab_row_is_rejected_with_its_line(make_build, tmp_path, changes, rule):
    folder = standard(tmp_path / "data")
    row = folder.lab(folder.rows["patients"][0]["Id"], "6.0")
    row.update(changes)
    line = len(folder.rows["observations"]) + 1

    built = make_build(folder)

    assert built.rules_on("observations.csv", line) == {rule}
    assert built.report["tables"]["observations"]["dropped"] == 1


def test_exact_repeat_is_removed_once(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.rows["observations"].append(dict(folder.rows["observations"][0]))
    built = make_build(folder)
    last = len(folder.rows["observations"]) + 1
    assert built.audit() == [("observations.csv", last, "row.duplicate")]


@pytest.mark.parametrize(
    ("code", "value", "unit", "expected", "rule"),
    [
        (HBA1C, "48", "mmol/mol", 6.5431, "obs.unit_converted"),
        ("2885-2", "68.6", "g/dL", 6.86, "obs.unit_mislabelled"),
        ("10834-0", "2.7", "g/L", 2.7, "obs.unit_mislabelled"),
        ("10834-0", "27", "g/L", 2.7, "obs.unit_converted"),
        ("10834-0", "5.5", "g/L", 5.5, "obs.unit_mislabelled"),  # not 0.55
        ("1742-6", "30", "[iU]/L", 30.0, "obs.unit_renamed"),
    ],
)
def test_units(make_build, tmp_path, code, value, unit, expected, rule):
    folder = standard(tmp_path / "data")
    patient = folder.rows["patients"][0]["Id"]
    # For tests without a rule of their own the usual unit in the data wins.
    for _ in range(2):
        folder.lab(patient, "20", code="1742-6", unit="U/L", when="2012-01-01T00:00:00Z")
    folder.lab(patient, value, code=code, unit=unit, when="2013-01-01T00:00:00Z")
    line = len(folder.rows["observations"]) + 1

    built = make_build(folder)

    assert rule in built.rules_on("observations.csv", line)
    with built.connect() as con:
        stored = con.execute(
            "SELECT value_num FROM observation WHERE code = ? ORDER BY value_num", [code]
        ).fetchall()
        units = con.execute(
            "SELECT count(DISTINCT unit) FROM observation WHERE code = ?", [code]
        ).fetchone()
    assert any(value_num == pytest.approx(expected, abs=1e-3) for (value_num,) in stored)
    assert units == (1,)


def test_stop_before_start_keeps_the_start(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.drug(folder.rows["patients"][50]["Id"], stop="2009-01-01T00:00:00Z")
    line = len(folder.rows["medications"]) + 1
    built = make_build(folder)
    assert built.rules_on("medications.csv", line) == {"stop.before_start"}
    assert built.report["tables"]["medications"]["dropped"] == 0


def test_a_date_only_stop_on_the_start_day_is_fine(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.drug(folder.rows["patients"][50]["Id"], stop="2010-01-01")
    assert not any(rule == "stop.before_start" for _, _, rule in make_build(folder).audit())


def test_impossible_future_dates_are_blanked_and_logged(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.rows["patients"][50]["DEATHDATE"] = "2099-01-01"
    folder.drug(folder.rows["patients"][51]["Id"], stop="2150-01-01T00:00:00Z")
    built = make_build(folder)
    rules = {rule for _, _, rule in built.audit()}

    assert {"patient.bad_deathdate", "stop.invalid"} <= rules
    with built.connect() as con:
        assert con.execute("SELECT count(*) FILTER (deceased) FROM patient").fetchone() == (0,)
        assert con.execute(
            "SELECT count(*) FROM medication WHERE stop_date IS NOT NULL"
        ).fetchone() == (0,)


def test_conflicting_patient_rows_are_all_quarantined(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.rows["patients"].append({**folder.rows["patients"][0], "BIRTHDATE": "2001-01-01"})
    built = make_build(folder)
    assert built.report["tables"]["patients"]["dropped"] == 2
    assert any(rule == "row.rejected_patient" for _, _, rule in built.audit())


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


def test_a_metformin_row_with_a_blank_name_or_code_still_counts(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    rows = folder.rows["medications"]
    for row in rows[:10]:
        row["DESCRIPTION"] = ""  # filled from the other rows with this code
    for row in rows[10:20]:
        row["CODE"] = ""  # the name is enough
    rows.append({**rows[20], "CODE": "", "DESCRIPTION": ""})  # nothing to go on
    built = make_build(folder)

    with built.connect() as con:
        assert count_patients(con, QUESTION, built.ledger(con)) == 25
    assert independent_count(built.data, QUESTION, AS_OF) == 25
    counts = {r["rule"]: r["rows"] for r in built.report["rules"] if r["source"] == "medications"}
    assert (counts["med.name_from_code"], counts["med.blank_code"], counts["row.bad_code"]) == (
        10, 10, 1,
    )  # fmt: skip


@pytest.mark.parametrize("name", ["Metformin HCl 500 MG", "Metformin ER 500 MG", "metformin XR"])
def test_metformin_is_found_under_its_abbreviations(make_build, tmp_path, name):
    folder = standard(tmp_path / "data")
    for row in folder.rows["medications"]:
        row["DESCRIPTION"] = name
    assert answer(make_build(folder)) == 25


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
