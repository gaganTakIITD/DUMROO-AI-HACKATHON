"""The report accounts for every rule and every row."""

import json

import pytest
from conftest import standard

from minicdp import clean, config
from minicdp.pipeline import AccountingError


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


def test_report_counts_the_rows_each_rewrite_touched(make_build, tmp_path):
    folder = standard(tmp_path / "data")
    old = folder.patient(300, born="1915-01-01")
    folder.lab(old, "5.0", when="2014-01-01T00:00:00Z")
    built = make_build(folder)
    rows = {(n["source"], n["what"][:12]): n["rows"] for n in built.report["normalisation"]}

    assert rows["observations", "timestamp re"] == 56
    assert rows["medications", "drug descrip"] == 40
    assert rows["observations", "date after a"] == 1


def test_a_row_lost_during_cleaning_stops_the_run(make_build, tmp_path, monkeypatch):
    original = clean.clean_conditions

    def loses_a_row(con, as_of):
        original(con, as_of)
        con.execute("DELETE FROM clean_conditions WHERE line = 2")

    monkeypatch.setattr(clean, "clean_conditions", loses_a_row)

    with pytest.raises(AccountingError, match="conditions.csv"):
        make_build(standard(tmp_path / "data"))
    assert not (tmp_path / "out" / "clinical.duckdb").exists()
