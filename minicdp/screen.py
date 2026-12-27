"""Keep identifiers, and text too rare to be a category, out of the staged rows."""

from __future__ import annotations

import duckdb

from minicdp import config
from minicdp.db import insert_rows, strings
from minicdp.privacy import Identifiers

# (table, column, rule that removes rare values). A lone name such as "White" counts as an
# identifier in these columns.
TEXT_COLUMNS = (
    ("observations", "value_text", "obs.text_suppressed"),
    ("observations", "test_name", "text.name_suppressed"),
    ("observations", "unit", None),  # its shape is already checked; it stays with its value
    ("conditions", "description", "text.name_suppressed"),
)
FREE_TEXT = frozenset(column for _, column, _ in TEXT_COLUMNS)
_EVENT_TABLES = ("conditions", "medications", "observations")


def _flag(con: duckdb.DuckDBPyConnection, values: list[str]) -> str:
    """Put values in the `flagged` table and return a subquery over them."""
    con.execute("CREATE OR REPLACE TABLE flagged (value VARCHAR)")
    insert_rows(con, "flagged", [(v,) for v in values])
    return "(SELECT value FROM flagged)"


def screen_codes(con: duckdb.DuckDBPyConnection, identifiers: Identifiers) -> None:
    """Drop rows whose code is really an identifier (e.g. an SSN typed into CODE).

    A code used by many patients is vocabulary, whatever it happens to look like.
    """
    for table in _EVENT_TABLES:
        rare = strings(
            con,
            f"SELECT code FROM clean_{table} GROUP BY code "
            f"HAVING count(DISTINCT patient_id) < {config.MIN_COHORT}",
        )
        hits = [c for c in rare if identifiers.found_in(c, plain_names=False)]
        condition = f"code IN {_flag(con, hits)}"
        con.execute(
            f"INSERT INTO audit SELECT '{table}', line, 'row.identifier_in_code' "
            f"FROM clean_{table} WHERE {condition}"
        )
        con.execute(f"DELETE FROM clean_{table} WHERE {condition}")

    # An identifier typed as a number, e.g. an SSN without dashes in a value column.
    large = con.execute(
        "SELECT DISTINCT value_num FROM clean_observations "
        "WHERE value_num >= 100000 AND value_num = floor(value_num)"
    ).fetchall()
    hits = [v for (v,) in large if identifiers.found_in(str(int(v)), plain_names=False)]
    con.execute("CREATE OR REPLACE TABLE flagged_number (value DOUBLE)")
    insert_rows(con, "flagged_number", [(v,) for v in hits])
    condition = "value_num IN (SELECT value FROM flagged_number)"
    con.execute(
        "INSERT INTO audit SELECT 'observations', line, 'row.identifier_in_code' "
        f"FROM clean_observations WHERE {condition}"
    )
    con.execute(f"DELETE FROM clean_observations WHERE {condition}")


def screen_text(con: duckdb.DuckDBPyConnection, identifiers: Identifiers) -> None:
    """Blank text that holds an identifier, is long, or is too rare to be a category."""
    for table, column, rare_rule in TEXT_COLUMNS:
        values = strings(
            con,
            f"SELECT DISTINCT {column} FROM clean_{table} "
            f"WHERE length({column}) <= {config.MAX_TEXT_LENGTH}",
        )
        hits = [
            v
            for v in values
            if not (column == "unit" and v in config.KNOWN_UNITS) and identifiers.found_in(v)
        ]
        rare = f"""length({column}) > {config.MAX_TEXT_LENGTH} OR (code, {column}) IN (
            SELECT (code, {column}) FROM clean_{table} WHERE {column} IS NOT NULL
            GROUP BY code, {column}
            HAVING count(DISTINCT patient_id) < {config.MIN_COHORT})"""
        checks = [("text.identifier", f"{column} IN {_flag(con, hits)}")]
        if rare_rule:
            checks.append((rare_rule, f"{column} IS NOT NULL AND ({rare})"))
        for rule, condition in checks:
            con.execute(
                f"INSERT INTO audit SELECT '{table}', line, '{rule}' "
                f"FROM clean_{table} WHERE {condition}"
            )
            con.execute(f"UPDATE clean_{table} SET {column} = NULL WHERE {condition}")


def screen_drugs(con: duckdb.DuckDBPyConnection, identifiers: Identifiers) -> None:
    """Keep only ingredients that enough patients take and that are not identifiers.

    This is done per ingredient, not per description, so every query that could be answered
    (10 or more patients) still finds all of its patients.
    """
    common = set(
        strings(
            con,
            f"""SELECT ingredient FROM clean_medications
                JOIN drug_ingredient USING (generic_name) GROUP BY ingredient
                HAVING count(DISTINCT patient_id) >= {config.MIN_COHORT}""",
        )
    )
    parts: dict[str, list[str]] = {}
    for generic, ingredient in con.execute(
        "SELECT generic_name, ingredient FROM drug_ingredient ORDER BY 1, 2"
    ).fetchall():
        parts.setdefault(generic, []).append(ingredient)

    renamed: list[tuple[str, str | None, str]] = []
    kept: set[tuple[str | None, str]] = set()
    for generic, ingredients in parts.items():
        unsafe = [i for i in ingredients if identifiers.found_in(i, plain_names=False)]
        keep = [i for i in ingredients if i in common and i not in unsafe]
        new_name = " / ".join(keep) or None
        kept.update((new_name, i) for i in keep)
        if new_name != generic:
            rule = "text.identifier" if unsafe else "text.name_suppressed"
            renamed.append((generic, new_name, rule))

    con.execute("CREATE TABLE renamed (old VARCHAR, new VARCHAR, rule VARCHAR)")
    insert_rows(con, "renamed", renamed)
    con.execute(
        "INSERT INTO audit SELECT 'medications', line, rule "
        "FROM clean_medications JOIN renamed ON generic_name = old"
    )
    con.execute("UPDATE clean_medications SET generic_name = new FROM renamed "
                "WHERE generic_name = old")  # fmt: skip
    con.execute("DELETE FROM drug_ingredient")
    insert_rows(con, "drug_ingredient", sorted(kept))


def drug_review(con: duckdb.DuckDBPyConnection, identifiers: Identifiers) -> list[tuple]:
    """(code, description, generic name) for a person to check.

    A description used by fewer than MIN_COHORT patients is free text we cannot vouch for,
    so only its code is listed.
    """
    rows = con.execute(
        f"""
        SELECT u.code,
               CASE WHEN u.patients >= {config.MIN_COHORT} THEN u.description END,
               CASE WHEN u.patients >= {config.MIN_COHORT} THEN n.generic_name END
        FROM drug_usage u LEFT JOIN drug_names n USING (description) ORDER BY 3, 2, 1
        """
    ).fetchall()
    safe = []
    for code, description, generic in rows:
        if description and identifiers.found_in(description, plain_names=False):
            description = generic = None
        safe.append((code, description, generic))
    return safe
