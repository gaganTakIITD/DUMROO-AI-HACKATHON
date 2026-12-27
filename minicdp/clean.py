"""Validate and normalize the staged rows.

Every row is given at most one rejecting rule (the first that matches). Rejected and
removed rows go to the audit table; the rest are written to clean_<table>.
Dates are still the true dates here; shifting happens later, in privacy.py.
"""

from __future__ import annotations

from datetime import date, timedelta

import duckdb

from minicdp import config
from minicdp.db import insert_rows, quote
from minicdp.drugs import generic_ingredients
from minicdp.ingest import EXTRA

# A date or timestamp, taking the calendar date exactly as written (no time zone maths).
_MACROS = r"""
CREATE MACRO real_date(x) AS CASE
    WHEN regexp_full_match(
        x, '\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?')
    THEN try_cast(left(x, 10) AS DATE) END;
"""

# A unit is one short token such as "mg/dL" or "10*3/uL", never a sentence or a number.
_IS_UNIT = r"regexp_full_match(unit, '\S{1,30}') AND regexp_matches(unit, '[A-Za-z%#]')"

_CODE_SHAPE = {
    "conditions": r"\d{3,18}",  # SNOMED CT
    "medications": r"\d{2,18}",  # RxNorm
    "observations": r"\d{1,7}-\d|\d{6,18}|[A-Z]{3,8}",  # LOINC, SNOMED, QALY/DALY/QOLS
}


def _audit(con: duckdb.DuckDBPyConnection, source: str, table: str, rule: str, where: str) -> None:
    con.execute(f"INSERT INTO audit SELECT '{source}', line, '{rule}' FROM {table} WHERE {where}")


def _every_column(table: str) -> str:
    """All columns as written, to recognise an exact repeat of a row."""
    return ", ".join(quote(c) for c in (*config.REQUIRED_COLUMNS[table], EXTRA))


def clean_patients(con: duckdb.DuckDBPyConnection, as_of: date) -> None:
    con.execute(_MACROS)
    every_column = _every_column("patients")
    con.execute(
        f"""
        CREATE TABLE p_checked AS
        WITH numbered AS (
            SELECT *, row_number() OVER (PARTITION BY {every_column} ORDER BY line) AS copy_no
            FROM raw_patients),
        distinct_ids AS (
            SELECT Id, count(*) AS versions FROM numbered WHERE copy_no = 1 GROUP BY Id)
        SELECT n.*, real_date(BIRTHDATE) AS birth, real_date(DEATHDATE) AS death,
            CASE
                WHEN n.Id IS NULL THEN 'patient.blank_id'
                WHEN copy_no > 1 THEN 'patient.duplicate_row'
                WHEN versions > 1 THEN 'patient.conflicting_id'
                WHEN real_date(BIRTHDATE) IS NULL OR real_date(BIRTHDATE) > $as_of
                     OR year($as_of::DATE) - year(real_date(BIRTHDATE)) > 130
                    THEN 'patient.bad_birthdate'
            END AS rule
        FROM numbered n LEFT JOIN distinct_ids d ON d.Id = n.Id
        """,
        {"as_of": as_of},
    )
    con.execute(
        "INSERT INTO audit SELECT 'patients', line, rule FROM p_checked WHERE rule IS NOT NULL"
    )
    _audit(
        con, "patients", "p_checked", "patient.bad_deathdate",
        "rule IS NULL AND DEATHDATE IS NOT NULL "
        f"AND (death IS NULL OR death < birth OR death > DATE '{as_of}')",
    )  # fmt: skip
    _audit(
        con, "patients", "p_checked", "patient.shared_ssn",
        """rule IS NULL AND SSN IN (SELECT SSN FROM p_checked WHERE rule IS NULL
                                    GROUP BY SSN HAVING count(*) > 1)""",
    )  # fmt: skip

    # Demographics are matched ignoring case, spaces and common synonyms.
    selected, unrecognised = [], []
    for column, allowed in config.ALLOWED_DEMOGRAPHICS.items():
        spelled = f"lower(regexp_replace({column}, '[ _-]', '', 'g'))"
        options = {v.lower(): v for v in allowed} | config.DEMOGRAPHIC_SYNONYMS.get(column, {})
        cases = " ".join(f"WHEN '{key}' THEN '{value}'" for key, value in options.items())
        selected.append(f"CASE {spelled} {cases} ELSE 'unknown' END AS {column.lower()}")
        keys = ", ".join(repr(key) for key in options)
        unrecognised.append(f"{spelled} NOT IN ({keys})")
    _audit(
        con, "patients", "p_checked", "patient.unknown_value",
        f"rule IS NULL AND ({' OR '.join(unrecognised)})",
    )  # fmt: skip
    con.execute(
        f"""
        CREATE TABLE clean_patients AS
        SELECT Id AS patient_id, birth,
               CASE WHEN death BETWEEN birth AND DATE '{as_of}' THEN death END AS death,
               {", ".join(selected)}
        FROM p_checked WHERE rule IS NULL ORDER BY line
        """
    )


def _check_events(
    con: duckdb.DuckDBPyConnection, table: str, date_column: str, as_of: date
) -> None:
    """Build checked_<table>: rows that passed the rules shared by all three event files."""
    every_column = _every_column(table)
    # A drug is identified by its name, so a medication row may do without a code.
    blank_code = "n.CODE IS NULL"
    if table == "medications":
        blank_code = "n.CODE IS NULL AND n.DESCRIPTION IS NULL"
    con.execute(
        f"""
        CREATE TABLE judged AS
        WITH numbered AS (
            SELECT *, row_number() OVER (PARTITION BY {every_column} ORDER BY line) AS copy_no
            FROM raw_{table})
        SELECT n.*, real_date(n.{date_column}) AS event_date, p.birth, p.death,
            CASE
                WHEN copy_no > 1 THEN 'row.duplicate'
                WHEN n.PATIENT IS NULL THEN 'row.blank_patient'
                WHEN p.patient_id IS NULL AND n.PATIENT IN (SELECT Id FROM raw_patients)
                    THEN 'row.rejected_patient'
                WHEN p.patient_id IS NULL THEN 'row.unknown_patient'
                WHEN ({blank_code}) OR NOT regexp_full_match(n.CODE, '{_CODE_SHAPE[table]}')
                    THEN 'row.bad_code'
                WHEN real_date(n.{date_column}) IS NULL THEN 'row.bad_date'
                WHEN real_date(n.{date_column}) < p.birth THEN 'row.before_birth'
                WHEN real_date(n.{date_column}) > $as_of THEN 'row.future_date'
                WHEN real_date(n.{date_column}) > p.death + {config.MAX_DAYS_AFTER_DEATH}
                    THEN 'row.long_after_death'
            END AS rule
        FROM numbered n LEFT JOIN clean_patients p ON p.patient_id = n.PATIENT
        """,
        {"as_of": as_of},
    )
    con.execute(
        f"INSERT INTO audit SELECT '{table}', line, rule FROM judged WHERE rule IS NOT NULL"
    )
    con.execute(f"CREATE TABLE checked_{table} AS SELECT * FROM judged WHERE rule IS NULL")
    con.execute("DROP TABLE judged")
    _audit(con, table, f"checked_{table}", "row.after_death", "event_date > death")


def _clean_stop(con: duckdb.DuckDBPyConnection, table: str, as_of: date) -> str:
    """Audit bad stop dates and return the SQL expression for a usable stop date."""
    latest = f"DATE '{as_of + timedelta(days=365)}'"  # planned end dates may be ahead
    unusable = f"(real_date(STOP) IS NULL OR real_date(STOP) > {latest})"
    _audit(con, table, f"checked_{table}", "stop.invalid", f"STOP IS NOT NULL AND {unusable}")
    _audit(con, table, f"checked_{table}", "stop.before_start",
           "real_date(STOP) < event_date")  # fmt: skip
    return f"CASE WHEN real_date(STOP) BETWEEN event_date AND {latest} THEN real_date(STOP) END"


def clean_conditions(con: duckdb.DuckDBPyConnection, as_of: date) -> None:
    _check_events(con, "conditions", "START", as_of)
    stop = _clean_stop(con, "conditions", as_of)
    con.execute(
        f"""
        CREATE TABLE clean_conditions AS
        SELECT line, PATIENT AS patient_id, ENCOUNTER AS encounter_id, CODE AS code,
               DESCRIPTION AS description, event_date AS start_date, {stop} AS stop_date, birth
        FROM checked_conditions ORDER BY line
        """
    )


def clean_medications(con: duckdb.DuckDBPyConnection, as_of: date) -> None:
    _check_events(con, "medications", "START", as_of)
    stop = _clean_stop(con, "medications", as_of)
    _audit(
        con, "medications", "checked_medications", "med.same_start",
        """(PATIENT, CODE, START) IN (SELECT (PATIENT, CODE, START) FROM checked_medications
                                      GROUP BY PATIENT, CODE, START HAVING count(*) > 1)""",
    )  # fmt: skip

    # A blank name is taken from other rows with the same code.
    named_codes = "SELECT CODE FROM checked_medications WHERE DESCRIPTION IS NOT NULL"
    _audit(con, "medications", "checked_medications", "med.name_from_code",
           f"DESCRIPTION IS NULL AND CODE IN ({named_codes})")  # fmt: skip
    con.execute(
        """
        UPDATE checked_medications SET DESCRIPTION = usual.name
        FROM (SELECT CODE AS code, mode(DESCRIPTION) AS name FROM checked_medications
              WHERE DESCRIPTION IS NOT NULL GROUP BY CODE) AS usual
        WHERE checked_medications.DESCRIPTION IS NULL AND checked_medications.CODE = usual.code
        """
    )
    _audit(con, "medications", "checked_medications", "med.blank_code", "CODE IS NULL")

    # Generic names are worked out once per distinct description.
    con.execute("CREATE TABLE drug_names (description VARCHAR, generic_name VARCHAR)")
    con.execute(
        """
        CREATE TABLE drug_usage AS
        SELECT CODE AS code, DESCRIPTION AS description,
               count(DISTINCT PATIENT) AS patients
        FROM checked_medications GROUP BY CODE, DESCRIPTION
        """
    )
    con.execute("CREATE TABLE drug_ingredient (generic_name VARCHAR, ingredient VARCHAR)")
    descriptions = con.execute(
        "SELECT DISTINCT DESCRIPTION FROM checked_medications WHERE DESCRIPTION IS NOT NULL"
    ).fetchall()
    ingredient_rows: set[tuple[str, str]] = set()
    name_rows = []
    for (description,) in descriptions:
        ingredients = generic_ingredients(description)
        generic = " / ".join(ingredients) or None
        name_rows.append((description, generic))
        ingredient_rows.update((generic, item) for item in ingredients if generic)
    insert_rows(con, "drug_names", name_rows)
    insert_rows(con, "drug_ingredient", sorted(ingredient_rows))

    con.execute(
        f"""
        CREATE TABLE clean_medications AS
        SELECT line, PATIENT AS patient_id, ENCOUNTER AS encounter_id, CODE AS code,
               n.generic_name, event_date AS start_date, {stop} AS stop_date, birth
        FROM checked_medications m LEFT JOIN drug_names n ON n.description = m.DESCRIPTION
        ORDER BY line
        """
    )
    _audit(con, "medications", "clean_medications", "med.unmapped_drug", "generic_name IS NULL")


def _load_lab_rules(con: duckdb.DuckDBPyConnection) -> None:
    """Turn config.LABS into tables: one row per test, and one per known unit of a test."""
    con.execute(
        "CREATE TABLE lab (code VARCHAR, unit VARCHAR, low DOUBLE, high DOUBLE, mislabel DOUBLE)"
    )
    con.execute(
        "CREATE TABLE conversion (code VARCHAR, from_unit VARCHAR, factor DOUBLE, shift DOUBLE)"
    )
    con.execute("CREATE TABLE alias (from_unit VARCHAR, to_unit VARCHAR)")
    insert_rows(
        con,
        "lab",
        [(c, x.unit, x.low, x.high, x.mislabel_factor) for c, x in config.LABS.items()],
    )
    insert_rows(
        con,
        "conversion",
        [(c, u, f, s) for c, x in config.LABS.items() for u, (f, s) in x.convert.items()],
    )
    insert_rows(con, "alias", list(config.UNIT_ALIASES.items()))


def clean_observations(con: duckdb.DuckDBPyConnection, as_of: date) -> None:
    _check_events(con, "observations", "DATE", as_of)
    _load_lab_rules(con)
    negatives = ", ".join(repr(c) for c in config.MAY_BE_NEGATIVE)

    # A test with a rule in config.LABS is numeric whatever the TYPE column says. Other
    # tests keep their own most common unit, so each still ends up with exactly one.
    con.execute(
        f"""
        CREATE TABLE measured AS
        WITH typed AS (
            SELECT o.*,
                   o.TYPE = 'numeric' OR o.CODE IN (SELECT code FROM lab) AS is_numeric,
                   CASE WHEN isfinite(try_cast(VALUE AS DOUBLE))
                        THEN try_cast(VALUE AS DOUBLE) END AS number,
                   coalesce(a.to_unit, nullif(UNITS, 'null')) AS unit
            FROM checked_observations o LEFT JOIN alias a ON a.from_unit = o.UNITS),
        usual AS (
            SELECT CODE, unit FROM (
                SELECT CODE, unit, count(*) AS n FROM typed
                WHERE is_numeric AND {_IS_UNIT} GROUP BY CODE, unit)
            QUALIFY row_number() OVER (PARTITION BY CODE ORDER BY n DESC, unit) = 1),
        targeted AS (
            SELECT t.*, l.low, l.high, l.mislabel, coalesce(l.unit, u.unit) AS target,
                   CASE WHEN t.unit IS NOT DISTINCT FROM coalesce(l.unit, u.unit) THEN 1.0
                        ELSE c.factor END AS factor,
                   CASE WHEN t.unit IS NOT DISTINCT FROM coalesce(l.unit, u.unit) THEN 0.0
                        ELSE c.shift END AS shift
            FROM typed t
            LEFT JOIN lab l ON l.code = t.CODE
            LEFT JOIN usual u ON u.CODE = t.CODE
            LEFT JOIN conversion c ON c.code = t.CODE AND c.from_unit = t.unit),
        converted AS (
            SELECT *, number * factor + shift AS by_label,
                   coalesce((number * factor + shift) BETWEEN low AND high,
                            number * factor + shift >= 0 OR CODE IN ({negatives})) AS label_fits,
                   coalesce(number * mislabel BETWEEN low AND high, false) AS rescale_fits
            FROM targeted)
        SELECT *,
            CASE
                WHEN VALUE IS NULL THEN 'obs.blank_value'
                WHEN NOT is_numeric THEN NULL
                WHEN number IS NULL THEN 'obs.not_numeric'
                WHEN factor IS NULL THEN 'obs.unknown_unit'
                WHEN NOT label_fits AND NOT rescale_fits THEN 'obs.implausible'
            END AS value_rule,
            CASE
                WHEN NOT is_numeric THEN NULL
                WHEN NOT label_fits THEN 'obs.unit_mislabelled'
                WHEN factor <> 1 OR shift <> 0 THEN 'obs.unit_converted'
                WHEN nullif(UNITS, 'null') IS DISTINCT FROM target THEN 'obs.unit_renamed'
            END AS unit_note
        FROM converted
        """
    )
    for column in ("value_rule", "unit_note"):
        condition = f"{column} IS NOT NULL"
        if column == "unit_note":
            condition += " AND value_rule IS NULL"
        con.execute(
            f"INSERT INTO audit SELECT 'observations', line, {column} "
            f"FROM measured WHERE {condition}"
        )

    con.execute(
        """
        CREATE TABLE clean_observations AS
        SELECT line, PATIENT AS patient_id, ENCOUNTER AS encounter_id, CODE AS code,
               DESCRIPTION AS test_name, event_date AS obs_date, DATE AS taken_at, birth,
               CASE WHEN is_numeric AND label_fits THEN round(by_label, 4)
                    WHEN is_numeric THEN round(number * mislabel, 4) END AS value_num,
               CASE WHEN NOT is_numeric THEN VALUE END AS value_text,
               CASE WHEN is_numeric THEN target END AS unit
        FROM measured WHERE value_rule IS NULL ORDER BY line
        """
    )
    _audit(
        con, "observations", "clean_observations", "obs.conflicting",
        """(patient_id, code, test_name, taken_at) IN (
               SELECT (patient_id, code, test_name, taken_at) FROM clean_observations
               GROUP BY patient_id, code, test_name, taken_at
               HAVING count(DISTINCT coalesce(value_text, value_num::VARCHAR)) > 1)""",
    )  # fmt: skip
    con.execute("DROP TABLE measured")
