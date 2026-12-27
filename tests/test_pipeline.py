"""Cleaning rules: each bad row is caught for the right reason and nothing else is."""

import pytest
from conftest import HBA1C, standard

from minicdp.ingest import InputError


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


def test_malformed_line_is_logged_and_line_numbers_stay_right(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    patient = folder.rows["patients"][0]["Id"]
    data = folder.write()
    path = data / "observations.csv"
    lines = path.read_text(encoding="utf-8").splitlines()
    lines.insert(1, "only,three,fields")  # becomes line 2
    lines.append(f"2099-01-01,{patient},,{HBA1C},x,6,%,numeric")  # last line
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    folder.write = lambda: data  # keep the hand-edited file

    built = make_build(folder)

    assert built.rules_on("observations.csv", 2) == {"row.malformed"}
    assert built.rules_on("observations.csv", len(lines)) == {"row.future_date"}


@pytest.mark.parametrize(
    ("code", "value", "unit", "expected", "rule"),
    [
        (HBA1C, "48", "mmol/mol", 6.5431, "obs.unit_converted"),
        ("2885-2", "68.6", "g/dL", 6.86, "obs.unit_mislabelled"),
        ("10834-0", "2.7", "g/L", 2.7, "obs.unit_mislabelled"),
        ("10834-0", "27", "g/L", 2.7, "obs.unit_converted"),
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


def test_conflicting_patient_rows_are_all_quarantined(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.rows["patients"].append({**folder.rows["patients"][0], "BIRTHDATE": "2001-01-01"})
    built = make_build(folder)
    assert built.report["tables"]["patients"]["dropped"] == 2
    assert any(rule == "row.rejected_patient" for _, _, rule in built.audit())


def _edit(folder, table, change):
    """Write the folder, then hand-edit one file as bytes."""
    data = folder.write()
    path = data / f"{table}.csv"
    path.write_bytes(change(path.read_bytes()))
    folder.write = lambda: data
    return folder


def test_mixed_line_endings_are_read(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    patient = folder.rows["patients"][50]["Id"]
    extra = f"2012-01-01,{patient},,{HBA1C},x,6,%,numeric\n".encode()
    folder = _edit(folder, "observations", lambda content: content + extra)  # \r\n then \n
    built = make_build(folder)
    assert built.report["tables"]["observations"] == {"read": 56, "kept": 56, "dropped": 0}


def test_empty_line_is_noted_and_numbers_stay_right(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    row = folder.lab(folder.rows["patients"][0]["Id"], "")
    folder = _edit(folder, "observations", lambda c: c.replace(b"\r\n", b"\r\n\r\n", 1))
    built = make_build(folder)
    assert built.rules_on("observations.csv", 2) == {"row.empty_line"}
    assert row["VALUE"] == ""
    assert built.rules_on("observations.csv", len(folder.rows["observations"]) + 2) == {
        "obs.blank_value"
    }


def test_swallowed_lines_stop_the_run(make_build, tmp_path):
    """An unbalanced quote eats the lines after it; that must never pass silently."""
    folder = standard(tmp_path / "data")
    folder = _edit(
        folder, "observations",
        lambda c: c + b'2012-01-01,"x,y\r\nswallowed\r\nswallowed too\r\n',
    )  # fmt: skip
    with pytest.raises(InputError, match="cannot be accounted for"):
        make_build(folder)


def test_missing_column_stops_the_run(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    data = folder.write()
    (data / "conditions.csv").write_text("START,PATIENT\n", encoding="utf-8")
    folder.write = lambda: data
    with pytest.raises(InputError, match="missing columns"):
        make_build(folder)
