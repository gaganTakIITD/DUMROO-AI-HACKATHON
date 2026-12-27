"""Defects found in the pre-submission audit, and guards around the fixes."""

import json
import random
from collections import Counter

import duckdb
import pytest
from conftest import AS_OF, T2D, standard
from fastapi.testclient import TestClient

from minicdp import clean, config, ingest
from minicdp.api import create_app
from minicdp.cli import main
from minicdp.ingest import InputError
from minicdp.language import Catalogue, NotUnderstood, interpret
from minicdp.pipeline import DATABASE, AccountingError
from minicdp.query import CohortQuery, count_patients, counts_by
from minicdp.verify import independent_count

QUESTION = CohortQuery(
    diagnoses=[T2D],
    drugs=[{"name": "metformin", "min_age_at_first": 18}],
    labs=[{"code": "4548-4", "op": ">", "value": 5.7, "after_first": "metformin"}],
)


def test_a_correct_refusal_is_not_a_failed_run(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MINICDP_KEY", "a" * 64)
    folder = standard(tmp_path / "data")
    for row in folder.rows["medications"][5:]:  # only 5 patients left on metformin
        row["DESCRIPTION"] = "Aspirin 81 MG Oral Tablet"
    data = folder.write()

    code = main(["run", "--data", str(data), "--out", str(tmp_path / "out"),
                 "--as-of", AS_OF.isoformat()])  # fmt: skip

    assert code == 0
    assert "Refused" in capsys.readouterr().out


def test_a_short_key_is_refused(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("MINICDP_KEY", "guessme")
    data = standard(tmp_path / "data").write()

    assert main(["run", "--data", str(data), "--out", str(tmp_path / "out")]) == 2
    assert "at least 32 characters" in capsys.readouterr().err
    assert not (tmp_path / "out" / "clinical.duckdb").exists()


def test_report_lists_every_rule_even_with_nothing_to_catch(make_build, tmp_path):
    built = make_build(standard(tmp_path / "data"))
    listed = {(r["source"], r["rule"]): r["rows"] for r in built.report["rules"]}

    assert {rule for _, rule in listed} == set(config.RULES)
    assert listed["observations", "row.unknown_patient"] == 0
    assert listed["observations", "row.bad_date"] == 0
    markdown = (built.out / "report.md").read_text(encoding="utf-8")
    assert "| row.unknown_patient | reject | - | 0 | 0 | 0 |" in markdown


def test_every_audited_rule_has_a_place_in_the_report(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.lab(folder.rows["patients"][0]["Id"], "")
    built = make_build(folder)
    saved = json.loads((built.out / "report.json").read_text(encoding="utf-8"))

    listed = {(r["source"] + ".csv", r["rule"]) for r in saved["rules"]}
    assert {(file, rule) for file, _, rule in built.audit()} <= listed


def test_a_row_lost_during_cleaning_stops_the_run(make_build, tmp_path, monkeypatch):
    original = clean.clean_conditions

    def loses_a_row(con, as_of):
        original(con, as_of)
        con.execute("DELETE FROM clean_conditions WHERE line = 2")

    monkeypatch.setattr(clean, "clean_conditions", loses_a_row)

    with pytest.raises(AccountingError, match="conditions.csv"):
        make_build(standard(tmp_path / "data"))
    assert not (tmp_path / "out" / "clinical.duckdb").exists()


def _edit(folder, table, change):
    """Write the folder, then hand-edit one file as text."""
    data = folder.write()
    path = data / f"{table}.csv"
    path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8")
    folder.write = lambda: data
    return folder


def test_two_stray_quotes_cannot_swallow_rows_unnoticed(make_build, tmp_path):
    """The reader joins every row between them into one well-formed looking record."""
    folder = standard(tmp_path / "data")
    lines = folder.write().joinpath("observations.csv").read_text(encoding="utf-8").splitlines()
    lines[3] = lines[3].replace("Hemoglobin A1c", '"Hemoglobin A1c')
    lines[22] = lines[22].replace("Hemoglobin A1c", 'Hemoglobin A1c"')
    folder = _edit(folder, "observations", lambda _: "\n".join(lines) + "\n")

    built = make_build(folder)

    assert [n for _, n, rule in built.audit() if rule == "row.swallowed"] == list(range(4, 24))
    assert built.report["tables"]["observations"] == {"read": 55, "kept": 35, "dropped": 20}


@pytest.mark.parametrize(
    ("description", "name"),
    [("Mirena 52 MG Intrauterine System", "levonorgestrel"),
     ("Vitamin B 12 5 MG/ML Injectable Solution", "vitamin b12"),
     ("insulin human  isophane 70 UNT/ML Injectable Suspension", "insulin human isophane")],
)  # fmt: skip
def test_the_independent_check_matches_brands_and_spacing(make_build, tmp_path, description, name):
    folder = standard(tmp_path / "data")
    for row in folder.rows["medications"]:
        row["DESCRIPTION"] = description
    built = make_build(folder)
    query = CohortQuery(drugs=[{"name": name}])

    with built.connect() as con:
        assert count_patients(con, query, built.ledger(con)) == 40
    assert independent_count(built.data, query, AS_OF) == 40


def test_the_independent_check_never_prints_a_small_count(
    make_build, tmp_path, monkeypatch, capsys
):
    built = make_build(standard(tmp_path / "data"))
    query = tmp_path / "q.json"
    query.write_text('{"drugs": [{"name": "metformin"}]}', encoding="utf-8")
    monkeypatch.setattr("minicdp.cli.independent_count", lambda *a: 4)

    code = main(["verify", str(query), "--data", str(built.data), "--out", str(built.out)])

    printed = capsys.readouterr().out
    assert code == 1 and "under 10" in printed and " 4 " not in printed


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


def test_report_counts_the_rows_each_rewrite_touched(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    old = folder.patient(300, born="1915-01-01")
    folder.lab(old, "5.0", when="2014-01-01T00:00:00Z")
    built = make_build(folder)
    rows = {(n["source"], n["what"][:12]): n["rows"] for n in built.report["normalisation"]}

    assert rows["observations", "timestamp re"] == 56
    assert rows["medications", "drug descrip"] == 40
    assert rows["observations", "date after a"] == 1


@pytest.mark.parametrize(
    "question",
    [
        "How many patients were diagnosed with diabetes after starting metformin?",
        "How many patients had diabetes more than once?",
        "How many patients had metformin as their first drug?",
    ],
)
def test_plain_english_does_not_drop_order_or_repetition(make_build, tmp_path, question):
    built = make_build(standard(tmp_path / "data"))
    with built.connect() as con:
        catalogue = Catalogue.load(con)
    reply = {"diagnoses": [], "drugs": [], "labs": [], "cannot_express": []}
    reply["diagnoses" if "diabetes" in question else "drugs"] = (
        ["diabetes"] if "diabetes" in question else [{"name": "metformin", "min_age_at_first": 0}]
    )
    if "after starting" in question:
        reply["drugs"] = [{"name": "metformin", "min_age_at_first": 0}]

    with pytest.raises(NotUnderstood):
        interpret(question, catalogue, lambda _: reply)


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


def test_a_very_long_field_does_not_crash_the_run(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    folder.lab(folder.rows["patients"][0]["Id"], "x" * 200_000, code="7777-7", kind="text",
               unit="")  # fmt: skip
    built = make_build(folder)
    assert independent_count(built.data, QUESTION, AS_OF) == 25


@pytest.mark.parametrize(
    "body",
    [
        '{"labs":[{"code":"4548-4","op":">","value":NaN}]}',
        '{"labs":[{"code":"4548-4","op":">","value":1e999}]}',
        '{"diagnoses":["\\ud800"]}',
        '{"drugs":[{"name":"\\ud800x"}]}',
    ],
)
def test_broken_values_get_a_422_not_a_500(make_build, tmp_path, body):
    built = make_build(standard(tmp_path / "data"))
    client = TestClient(create_app(built.out / DATABASE), raise_server_exceptions=False)

    reply = client.post("/count", content=body, headers={"content-type": "application/json"})

    assert reply.status_code == 422


def answer(built):
    with built.connect() as con:
        return count_patients(con, QUESTION, built.ledger(con))


def test_only_tests_that_can_be_compared_are_offered(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    for row in folder.rows["patients"][:12]:
        folder.lab(row["Id"], "Never smoker", code="72166-2", kind="text", unit="")
    built = make_build(folder)
    with built.connect() as con:
        assert [r["code"] for r in counts_by(con, "labs")] == ["4548-4"]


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


def test_a_line_break_that_looks_like_rows_is_rejected_and_reported(make_build, tmp_path):
    """The remaining limit: a continuation line with as many commas as a row."""
    folder = standard(tmp_path / "data")
    folder.rows["patients"][0]["ADDRESS"] = "1 Imaginary Street\n" + "a," * 20
    built = make_build(folder)
    counts = {(r["source"], r["rule"]): r["rows"] for r in built.report["rules"]}

    assert counts["patients", "row.swallowed"] == 2
    assert counts["observations", "row.unknown_patient"] == 1  # their records go too
    assert answer(built) == independent_count(built.data, QUESTION, AS_OF) == 24


def test_adjacent_stray_quotes_around_rows_with_blank_dates_are_caught(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    for row in folder.rows["observations"][2:5]:
        row["DATE"] = ""
    lines = folder.write().joinpath("observations.csv").read_text(encoding="utf-8").splitlines()
    lines[3] = lines[3].replace("Hemoglobin A1c", '"Hemoglobin A1c')
    lines[4] = lines[4].replace("Hemoglobin A1c", 'Hemoglobin A1c"')
    built = make_build(_edit(folder, "observations", lambda _: "\n".join(lines) + "\n"))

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
