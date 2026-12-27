"""The independent check, and how the command line reports results."""

import pytest
from conftest import AS_OF, HBA1C, QUESTION, answer, standard

from minicdp.cli import main
from minicdp.query import CohortQuery, count_patients
from minicdp.verify import independent_count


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
