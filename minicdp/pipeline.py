"""Raw CSV folder -> de-identified database, audit log and report.

Raw data is held in memory and never written to the output folder. (The one temporary
copy, for a file with mixed line endings, sits in a private folder that is deleted.) The
database is created from de-identified tables alone, and is put in place only if the
leak check passes.
"""

from __future__ import annotations

import csv
import json
import tempfile
from datetime import date
from pathlib import Path

import duckdb

from minicdp import clean, config, ingest
from minicdp.privacy import PSEUDONYM, Identifiers, Pseudonymizer, load_key
from minicdp.query import HISTORY

DATABASE = "clinical.duckdb"

# Free-text columns that survive into the dataset: (staging table, column, rule, rarity check).
# Rare text is where identifying notes hide, so it must be shared by MIN_COHORT patients.
_TEXT_COLUMNS = (
    ("clean_observations", "value_text", "obs.text_suppressed", True),
    ("clean_observations", "test_name", "text.name_suppressed", True),
    ("clean_conditions", "description", "text.name_suppressed", True),
    ("clean_medications", "generic_name", "text.name_suppressed", False),
)
_SOURCE = {
    "clean_observations": "observations",
    "clean_conditions": "conditions",
    "clean_medications": "medications",
}


class LeakError(Exception):
    """An identifier reached an output. Nothing is published."""


def _age(event: str, birth: str) -> str:
    """Completed years on the event date, from true dates, capped at AGE_CAP.

    Stored before dates are shifted: shifting moves leap days around, so an age
    recomputed from shifted dates could be a year out on a birthday.
    """
    before_birthday = f"(month({event}), day({event})) < (month({birth}), day({birth}))"
    return f"least(year({event}) - year({birth}) - ({before_birthday})::INTEGER, {config.AGE_CAP})"


def _screen_text(con: duckdb.DuckDBPyConnection, identifiers: Identifiers) -> None:
    con.execute("CREATE TABLE flagged (value VARCHAR)")
    for table, column, rule, must_be_common in _TEXT_COLUMNS:
        con.execute("DELETE FROM flagged")
        values = con.execute(
            f"SELECT DISTINCT {column} FROM {table} WHERE {column} IS NOT NULL"
        ).fetchall()
        hits = [(v,) for (v,) in values if identifiers.found_in(v)]
        ingest.insert_rows(con, "flagged", hits)
        checks = [("text.identifier", f"{column} IN (SELECT value FROM flagged)")]
        if must_be_common:
            checks.append(
                (rule, f"""(code, {column}) IN (
                     SELECT (code, {column}) FROM {table} WHERE {column} IS NOT NULL
                     GROUP BY code, {column}
                     HAVING count(DISTINCT patient_id) < {config.MIN_COHORT})""")
            )  # fmt: skip
        for rule_id, condition in checks:
            con.execute(
                f"INSERT INTO audit SELECT '{_SOURCE[table]}', line, '{rule_id}' "
                f"FROM {table} WHERE {condition}"
            )
            con.execute(f"UPDATE {table} SET {column} = NULL WHERE {condition}")
    con.execute(
        "DELETE FROM drug_ingredient WHERE generic_name NOT IN "
        "(SELECT generic_name FROM clean_medications WHERE generic_name IS NOT NULL)"
    )


def _deidentify(con: duckdb.DuckDBPyConnection, names: Pseudonymizer) -> None:
    """Build the release_* tables: made-up ids, shifted dates, ages instead of birth dates."""
    # Worked out in Python and inserted in bulk, so no raw id is ever written to disk.
    con.execute("CREATE TABLE person_key (patient_id VARCHAR, patient_key VARCHAR, days INTEGER)")
    con.execute("CREATE TABLE encounter (encounter_id VARCHAR, encounter_key VARCHAR)")
    patients = con.execute("SELECT patient_id FROM clean_patients").fetchall()
    ingest.insert_rows(
        con, "person_key", [(p, names.patient(p), names.shift_days(p)) for (p,) in patients]
    )
    encounters = con.execute(
        """
        SELECT encounter_id FROM (
            SELECT encounter_id FROM clean_conditions
            UNION SELECT encounter_id FROM clean_medications
            UNION SELECT encounter_id FROM clean_observations)
        WHERE encounter_id IS NOT NULL
        """
    ).fetchall()
    ingest.insert_rows(con, "encounter", [(e, names.encounter(e)) for (e,) in encounters])
    con.execute(
        """
        CREATE VIEW person AS
        SELECT patient_id, patient_key, days, gender, race, ethnicity, death
        FROM clean_patients JOIN person_key USING (patient_id)
        """
    )
    con.execute(
        """
        CREATE TABLE release_patient AS
        SELECT patient_key, gender AS sex, race, ethnicity, death IS NOT NULL AS deceased
        FROM person ORDER BY patient_key
        """
    )
    joins = "JOIN person p USING (patient_id) LEFT JOIN encounter e USING (encounter_id)"
    con.execute(
        f"""
        CREATE TABLE release_condition AS
        SELECT patient_key, encounter_key, code, description,
               start_date + days AS start_date, stop_date + days AS stop_date,
               {_age("start_date", "birth")} AS age_at_start
        FROM clean_conditions {joins} ORDER BY patient_key, start_date, code
        """
    )
    con.execute(
        f"""
        CREATE TABLE release_medication AS
        SELECT patient_key, encounter_key, code, generic_name,
               start_date + days AS start_date, stop_date + days AS stop_date,
               {_age("start_date", "birth")} AS age_at_start
        FROM clean_medications {joins} ORDER BY patient_key, start_date, code
        """
    )
    con.execute(
        f"""
        CREATE TABLE release_observation AS
        SELECT patient_key, encounter_key, code, test_name, obs_date + days AS obs_date,
               {_age("obs_date", "birth")} AS age_at_obs, value_num, value_text, unit
        FROM clean_observations {joins} ORDER BY code, patient_key, obs_date
        """
    )
    con.execute("CREATE TABLE release_drug_ingredient AS SELECT * FROM drug_ingredient")


_RELEASED = ("patient", "condition", "medication", "observation", "drug_ingredient")


def _released_texts(con: duckdb.DuckDBPyConnection) -> list[str]:
    """Every distinct string in the released tables. Made-up ids are checked by shape.

    Demographics are skipped: they can only hold values from a fixed list, and a patient
    called "White" or "Black" must not make that list look like a leak.
    """
    texts: list[str] = []
    for table in _RELEASED:
        columns = con.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name = ? AND data_type = 'VARCHAR'",
            [f"release_{table}"],
        ).fetchall()
        for (column,) in columns:
            if column.upper() in config.ALLOWED_DEMOGRAPHICS or column == "sex":
                continue
            values = [
                v
                for (v,) in con.execute(
                    f"SELECT DISTINCT {column} FROM release_{table} WHERE {column} IS NOT NULL"
                ).fetchall()
            ]
            if column.endswith("_key"):
                if not all(PSEUDONYM.fullmatch(v) for v in values):
                    raise LeakError(f"release_{table}.{column} holds something that is not a key")
            else:
                texts.extend(values)
    return texts


def _publish(con: duckdb.DuckDBPyConnection, path: Path) -> None:
    path.unlink(missing_ok=True)
    con.execute("ATTACH '" + str(path).replace("'", "''") + "' AS published")
    for table in _RELEASED:
        con.execute(f"CREATE TABLE published.{table} AS SELECT * FROM release_{table}")
    # Earliest exposure per patient and ingredient; ages only rise with time, so
    # min(age_at_start) is the age on that first day.
    con.execute(
        """
        CREATE VIEW published.first_exposure AS
        SELECT patient_key, ingredient, min(start_date) AS first_date,
               min(age_at_start) AS age_at_first
        FROM published.medication JOIN published.drug_ingredient USING (generic_name)
        GROUP BY patient_key, ingredient
        """
    )
    con.execute("DETACH published")


def _report(con: duckdb.DuckDBPyConnection, blanks: dict[str, dict[str, int]], as_of: date) -> dict:
    def count(sql: str) -> int:
        row = con.execute(sql).fetchone()
        assert row is not None
        return row[0]

    tables = {}
    for source in config.REQUIRED_COLUMNS:
        dropped = count(
            f"""SELECT count(DISTINCT line) FROM audit WHERE source = '{source}' AND rule IN
                (SELECT rule FROM rules WHERE action IN ('reject', 'remove'))"""
        )
        kept = count(f"SELECT count(*) FROM clean_{source}")
        tables[source] = {"read": kept + dropped, "kept": kept, "dropped": dropped}
    rules = [
        {"source": s, "rule": r, "action": config.RULES[r][0], "rows": n, "why": config.RULES[r][1]}
        for s, r, n in con.execute(
            "SELECT source, rule, count(*) FROM audit GROUP BY source, rule ORDER BY 1, 2"
        ).fetchall()
    ]
    return {"as_of": as_of.isoformat(), "tables": tables, "rules": rules, "blank_fields": blanks}


def _report_markdown(report: dict) -> str:
    lines = [f"# Pipeline report (as of {report['as_of']})", "", "## Rows", ""]
    lines += ["| file | read | kept | dropped |", "|---|---:|---:|---:|"]
    for name, t in report["tables"].items():
        lines.append(f"| {name}.csv | {t['read']:,} | {t['kept']:,} | {t['dropped']:,} |")
    lines += ["", "## Rows affected by each rule", ""]
    lines += ["| file | rule | action | rows | why |", "|---|---|---|---:|---|"]
    for r in report["rules"]:
        lines.append(
            f"| {r['source']} | {r['rule']} | {r['action']} | {r['rows']:,} | {r['why']} |"
        )
    lines += ["", "## Blank fields (kept unless a rule above says otherwise)", ""]
    lines += ["| file | column | blank |", "|---|---|---:|"]
    for name, columns in report["blank_fields"].items():
        lines += [f"| {name}.csv | {column} | {n:,} |" for column, n in columns.items()]
    return "\n".join(lines) + "\n"


def build(data_dir: Path, out_dir: Path, key_file: Path, as_of: date | None = None) -> dict:
    """Run the whole pipeline and return the report."""
    as_of = as_of or date.today()
    names = Pseudonymizer(load_key(key_file))
    out_dir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="minicdp-") as scratch:
        con = duckdb.connect(config={"temp_directory": scratch})
        try:
            con.execute("CREATE TABLE audit (source VARCHAR, line BIGINT, rule VARCHAR)")
            con.execute("CREATE TABLE rules (rule VARCHAR, action VARCHAR, why VARCHAR)")
            ingest.insert_rows(con, "rules", [(r, *v) for r, v in config.RULES.items()])
            headers = ingest.load(con, data_dir, Path(scratch))
            blanks = ingest.blank_counts(con, headers)
            clean.clean_patients(con, headers["patients"], as_of)
            clean.clean_conditions(con, headers["conditions"], as_of)
            clean.clean_medications(con, headers["medications"], as_of)
            clean.clean_observations(con, headers["observations"], as_of)

            identifiers = Identifiers(con)
            _screen_text(con, identifiers)
            _deidentify(con, names)

            report = _report(con, blanks, as_of)
            markdown = _report_markdown(report)
            drug_rows = con.execute(
                "SELECT description, generic_name FROM drug_names ORDER BY 2, 1"
            ).fetchall()
            drug_rows = [r for r in drug_rows if not identifiers.found_in(r[0])]

            # Last gate: look for identifiers in everything about to be written.
            texts = _released_texts(con)
            texts += [value for row in drug_rows for value in row if value]
            if leaked := identifiers.leaks(texts):
                raise LeakError(f"{leaked} output value(s) contain a patient identifier")

            staging = out_dir / (DATABASE + ".building")
            _publish(con, staging)
            staging.replace(out_dir / DATABASE)
            # A new build is a new release of the dataset: its query history starts empty.
            (out_dir / HISTORY).unlink(missing_ok=True)
            with (out_dir / "drug_names.csv").open("w", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["source_description", "generic_name"])
                writer.writerows(drug_rows)
            con.execute(
                "COPY (SELECT a.source || '.csv' AS file, a.line, a.rule, r.action, r.why "
                "FROM audit a JOIN rules r USING (rule) ORDER BY 1, 2, 3) TO '"
                + str(out_dir / "audit_log.csv").replace("'", "''")
                + "' (HEADER)"
            )
            (out_dir / "report.json").write_text(json.dumps(report, indent=2))
            (out_dir / "report.md").write_text(markdown)
        finally:
            con.close()
    return report
