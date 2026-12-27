"""Build the de-identified tables, search them for identifiers, and publish them."""

from __future__ import annotations

from pathlib import Path

import duckdb

from minicdp import config
from minicdp.db import insert_rows, literal, strings
from minicdp.privacy import PSEUDONYM, Identifiers, Pseudonymizer
from minicdp.screen import FREE_TEXT

_RELEASED = ("patient", "condition", "medication", "observation", "drug_ingredient")


class LeakError(Exception):
    """An identifier reached an output. Nothing is published."""


def _age(event: str, birth: str) -> str:
    """Completed years on the event date, from true dates, capped at AGE_CAP.

    Stored before dates are shifted: shifting moves leap days around, so an age
    recomputed from shifted dates could be a year out on a birthday.
    """
    before_birthday = f"(month({event}), day({event})) < (month({birth}), day({birth}))"
    return f"least(year({event}) - year({birth}) - ({before_birthday})::INTEGER, {config.AGE_CAP})"


def _squeeze_late_dates(con: duckdb.DuckDBPyConnection) -> None:
    """A record spanning 100 years says "over 90" however ages are capped.

    So a patient's days after their 90th birthday are renumbered one day apart from that
    birthday. Order and same-day relations are unchanged, so no "later day" answer moves.
    """
    days = " UNION ".join(
        f"SELECT patient_id, {column} AS day, birth FROM clean_{table}"
        for table, column in (
            ("conditions", "start_date"), ("conditions", "stop_date"),
            ("medications", "start_date"), ("medications", "stop_date"),
            ("observations", "obs_date"),
        )
    )  # fmt: skip
    con.execute(
        f"""
        CREATE TABLE late AS
        SELECT patient_id, day,
               (birth + INTERVAL {config.AGE_CAP} YEAR)::DATE
               + (dense_rank() OVER (PARTITION BY patient_id ORDER BY day))::INTEGER AS shown
        FROM ({days}) WHERE day >= (birth + INTERVAL {config.AGE_CAP} YEAR)::DATE
        """
    )


def deidentify(con: duckdb.DuckDBPyConnection, names: Pseudonymizer) -> None:
    """Build the release_* tables: made-up ids, shifted dates, ages instead of birth dates."""
    # Worked out in Python and inserted in bulk, so no raw id is ever written to disk.
    con.execute("CREATE TABLE person_key (patient_id VARCHAR, patient_key VARCHAR, days INTEGER)")
    con.execute("CREATE TABLE encounter (encounter_id VARCHAR, encounter_key VARCHAR)")
    patients = con.execute("SELECT patient_id FROM clean_patients").fetchall()
    insert_rows(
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
    insert_rows(con, "encounter", [(e, names.encounter(e)) for (e,) in encounters])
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
    _squeeze_late_dates(con)
    joins = "JOIN person p USING (patient_id) LEFT JOIN encounter e USING (encounter_id)"
    for table, name, columns in (
        ("conditions", "condition", "code, description"),
        ("medications", "medication", "code, generic_name"),
    ):
        con.execute(
            f"""
            CREATE TABLE release_{name} AS
            SELECT patient_key, encounter_key, {columns},
                   coalesce(a.shown, start_date) + days AS start_date,
                   coalesce(b.shown, stop_date) + days AS stop_date,
                   {_age("start_date", "birth")} AS age_at_start
            FROM clean_{table} c {joins}
            LEFT JOIN late a ON a.patient_id = c.patient_id AND a.day = c.start_date
            LEFT JOIN late b ON b.patient_id = c.patient_id AND b.day = c.stop_date
            ORDER BY patient_key, start_date, code
            """
        )
    con.execute(
        f"""
        CREATE TABLE release_observation AS
        SELECT patient_key, encounter_key, code, test_name,
               coalesce(a.shown, obs_date) + days AS obs_date,
               {_age("obs_date", "birth")} AS age_at_obs, value_num, value_text, unit
        FROM clean_observations c {joins}
        LEFT JOIN late a ON a.patient_id = c.patient_id AND a.day = c.obs_date
        ORDER BY code, patient_key, obs_date
        """
    )
    con.execute("CREATE TABLE release_drug_ingredient AS SELECT * FROM drug_ingredient")


def check_leaks(
    con: duckdb.DuckDBPyConnection, identifiers: Identifiers, drug_rows: list[tuple]
) -> None:
    """The last gate: search everything about to be written for identifiers.

    Made-up ids are checked by shape. Demographics can only hold values from a fixed list.
    """
    for table in _RELEASED:
        columns = strings(
            con,
            "SELECT column_name FROM information_schema.columns "
            f"WHERE table_name = 'release_{table}' AND data_type = 'VARCHAR'",
        )
        for column in columns:
            if column in ("sex", "race", "ethnicity"):
                continue
            source = f"FROM release_{table} WHERE {column} IS NOT NULL"
            if column == "code":  # as in screen_codes: only rare codes can be identifiers
                values = strings(
                    con,
                    f"SELECT code {source} GROUP BY code "
                    f"HAVING count(DISTINCT patient_key) < {config.MIN_COHORT}",
                )
            else:
                values = strings(con, f"SELECT DISTINCT {column} {source}")
                if column == "unit":
                    values = [v for v in values if v not in config.KNOWN_UNITS]
            if column.endswith("_key"):
                bad = sum(not PSEUDONYM.fullmatch(v) for v in values)
            else:
                bad = sum(identifiers.found_in(v, column in FREE_TEXT) for v in values)
            if bad:
                raise LeakError(f"{bad} value(s) in {table}.{column} contain an identifier")
    if any(identifiers.found_in(v, plain_names=False) for row in drug_rows for v in row[1:] if v):
        raise LeakError("drug_names.csv would contain an identifier")


def publish(con: duckdb.DuckDBPyConnection, path: Path) -> None:
    """Write the de-identified tables, and nothing else, to a new database file."""
    path.unlink(missing_ok=True)
    con.execute(f"ATTACH {literal(path)} AS published")
    for table in _RELEASED:
        con.execute(f"CREATE TABLE published.{table} AS SELECT * FROM release_{table}")
    # Earliest exposure per patient and ingredient; ages only rise with time, so
    # min(age_at_start) is the age on that first day. A table, not a view: views made
    # through ATTACH do not resolve on every DuckDB version.
    con.execute(
        """
        CREATE TABLE published.first_exposure AS
        SELECT patient_key, ingredient, min(start_date) AS first_date,
               min(age_at_start) AS age_at_first
        FROM release_medication JOIN release_drug_ingredient USING (generic_name)
        GROUP BY patient_key, ingredient
        """
    )
    con.execute("DETACH published")
