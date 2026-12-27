"""Reading the files: every line is loaded, logged or stops the run."""

import random
from collections import Counter

import duckdb
import pytest
from conftest import AS_OF, HBA1C, QUESTION, answer, standard

from minicdp import ingest
from minicdp.ingest import InputError
from minicdp.verify import independent_count


def _edit_bytes(folder, table, change):
    """Write the folder, then hand-edit one file as bytes."""
    data = folder.write()
    path = data / f"{table}.csv"
    path.write_bytes(change(path.read_bytes()))
    folder.write = lambda: data
    return folder


def _edit_text(folder, table, change):
    """Write the folder, then hand-edit one file as text."""
    data = folder.write()
    path = data / f"{table}.csv"
    path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8")
    folder.write = lambda: data
    return folder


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


def test_mixed_line_endings_are_read(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    patient = folder.rows["patients"][50]["Id"]
    extra = f"2012-01-01,{patient},,{HBA1C},x,6,%,numeric\n".encode()
    folder = _edit_bytes(folder, "observations", lambda content: content + extra)  # \r\n then \n
    built = make_build(folder)
    assert built.report["tables"]["observations"] == {"read": 56, "kept": 56, "dropped": 0}


def test_empty_line_is_noted_and_numbers_stay_right(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    row = folder.lab(folder.rows["patients"][0]["Id"], "")
    folder = _edit_bytes(folder, "observations", lambda c: c.replace(b"\r\n", b"\r\n\r\n", 1))
    built = make_build(folder)
    assert built.rules_on("observations.csv", 2) == {"row.empty_line"}
    assert row["VALUE"] == ""
    assert built.rules_on("observations.csv", len(folder.rows["observations"]) + 2) == {
        "obs.blank_value"
    }


def test_swallowed_lines_stop_the_run(make_build, tmp_path):
    """An unbalanced quote eats the lines after it; that must never pass silently."""
    folder = standard(tmp_path / "data")
    folder = _edit_bytes(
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


def test_a_very_long_field_does_not_crash_the_run(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.lab(folder.rows["patients"][0]["Id"], "x" * 200_000, code="7777-7", kind="text",
               unit="")  # fmt: skip
    built = make_build(folder)
    assert independent_count(built.data, QUESTION, AS_OF) == 25


@pytest.mark.parametrize(
    ("table", "column", "value"),
    [
        ("patients", "ADDRESS", "1 Imaginary Street\nFlat 2, Block C"),
        ("observations", "DESCRIPTION", "Hemoglobin\nA1c"),
        ("medications", "DESCRIPTION", "24 HR Metformin hydrochloride 500 MG\nOral Tablet"),
        ("conditions", "DESCRIPTION", "Diabetes\n\nmellitus"),  # last column, with a blank line
    ],
)
def test_a_validly_quoted_line_break_is_read_as_one_row(make_build, tmp_path, table, column, value):
    folder = standard(tmp_path / "data")
    folder.rows[table][0][column] = value
    built = make_build(folder)
    extra = value.count("\n")

    assert answer(built) == independent_count(built.data, QUESTION, AS_OF) == 25
    assert [n for f, n, rule in built.audit() if rule == "row.multiline"] == list(
        range(2, 3 + extra)
    )  # every line it covers is in the audit
    totals = built.report["tables"][table]
    assert (totals["read"], totals["dropped"]) == (len(folder.rows[table]), 0)


def test_line_numbers_survive_fields_that_span_lines(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    patient = folder.rows["patients"][0]["Id"]
    folder.lab(patient, "two\n\nlines and a blank", code="4444-4", kind="text", unit="")
    folder.lab(patient, "")
    built = make_build(folder)
    line = (folder.path / "observations.csv").read_text(encoding="utf-8").splitlines()
    assert built.rules_on("observations.csv", len(line)) == {"obs.blank_value"}


def test_a_line_break_that_looks_like_rows_is_rejected_and_reported(make_build, tmp_path):
    """The remaining limit: a continuation line with as many commas as a row."""
    folder = standard(tmp_path / "data")
    folder.rows["patients"][0]["ADDRESS"] = "1 Imaginary Street\n" + "a," * 20
    built = make_build(folder)
    counts = {(r["source"], r["rule"]): r["rows"] for r in built.report["rules"]}

    assert counts["patients", "row.swallowed"] == 2
    assert counts["observations", "row.unknown_patient"] == 1  # their records go too
    assert answer(built) == independent_count(built.data, QUESTION, AS_OF) == 24


def test_two_stray_quotes_cannot_swallow_rows_unnoticed(make_build, tmp_path):
    """The reader joins every row between them into one well-formed looking record."""
    folder = standard(tmp_path / "data")
    lines = folder.write().joinpath("observations.csv").read_text(encoding="utf-8").splitlines()
    lines[3] = lines[3].replace("Hemoglobin A1c", '"Hemoglobin A1c')
    lines[22] = lines[22].replace("Hemoglobin A1c", 'Hemoglobin A1c"')
    folder = _edit_text(folder, "observations", lambda _: "\n".join(lines) + "\n")

    built = make_build(folder)

    assert [n for _, n, rule in built.audit() if rule == "row.swallowed"] == list(range(4, 24))
    assert built.report["tables"]["observations"] == {"read": 55, "kept": 35, "dropped": 20}


def test_adjacent_stray_quotes_around_rows_with_blank_dates_are_caught(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    for row in folder.rows["observations"][2:5]:
        row["DATE"] = ""
    lines = folder.write().joinpath("observations.csv").read_text(encoding="utf-8").splitlines()
    lines[3] = lines[3].replace("Hemoglobin A1c", '"Hemoglobin A1c')
    lines[4] = lines[4].replace("Hemoglobin A1c", 'Hemoglobin A1c"')
    built = make_build(_edit_text(folder, "observations", lambda _: "\n".join(lines) + "\n"))

    assert [n for _, n, rule in built.audit() if rule == "row.swallowed"] == [4, 5]


def test_random_stray_quotes_never_make_a_row_vanish(tmp_path):
    """300 randomly damaged files: every full line is loaded or logged, or the load stops."""
    data = standard(tmp_path / "data").write()
    path = data / "observations.csv"
    lines = path.read_bytes().split(b"\r\n")
    commas = lines[0].count(b",")
    random_ = random.Random(2026)
    outcomes = Counter()
    for trial in range(300):
        damaged = list(lines)
        for _ in range(random_.choice((1, 2, 2, 3))):
            row = random_.randrange(1, len(damaged) - 1)
            fields = damaged[row].split(b",")
            field = random_.randrange(len(fields))
            fields[field] = random_.choice((b'"' + fields[field], fields[field] + b'"'))
            damaged[row] = b",".join(fields)
        path.write_bytes(b"\r\n".join(damaged))
        con = duckdb.connect()
        con.execute("CREATE TABLE audit (source VARCHAR, line BIGINT, rule VARCHAR)")
        try:
            ingest.load(con, data, tmp_path)
        except InputError:
            outcomes["stopped"] += 1
            continue
        loaded = {n for (n,) in con.execute("SELECT line FROM raw_observations").fetchall()}
        audit = set(
            con.execute("SELECT line, rule FROM audit WHERE source = 'observations'").fetchall()
        )
        rejected = {n for n, rule in audit if rule != "row.multiline"}
        for number, text in enumerate(damaged[1:-1], start=2):
            if number not in loaded and number not in rejected:
                assert text.count(b",") < commas, f"trial {trial}: line {number} vanished"
                assert (number, "row.multiline") in audit, f"trial {trial}: line {number} unlogged"
        outcomes["loaded"] += 1
    assert outcomes["loaded"] and outcomes["stopped"]
