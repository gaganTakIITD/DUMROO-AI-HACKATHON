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
from minicdp.privacy import (
    PSEUDONYM,
    Identifiers,
    Pseudonymizer,
    collect_identifiers,
    load_key,
)
from minicdp.query import HISTORY

DATABASE = "clinical.duckdb"

# Text columns that survive into the dataset: (table, column, rule for rare values if any,
# whether a lone plain name such as "White" counts as an identifier there).
_TEXT_COLUMNS = (
    ("observations", "value_text", "obs.text_suppressed", True),
    ("observations", "test_name", "text.name_suppressed", True),
    ("observations", "unit", None, True),  # shape already checked; units stay with values
    ("conditions", "description", "text.name_suppressed", True),
)
_FREE_TEXT = {column for _, column, _, plain in _TEXT_COLUMNS if plain}
_EVENT_TABLES = ("conditions", "medications", "observations")


class LeakError(Exception):
    """An identifier reached an output. Nothing is published."""


class AccountingError(Exception):
    """A row is neither in the dataset nor in the audit log. Nothing is published."""


def _age(event: str, birth: str) -> str:
    """Completed years on the event date, from true dates, capped at AGE_CAP.

    Stored before dates are shifted: shifting moves leap days around, so an age
    recomputed from shifted dates could be a year out on a birthday.
    """
    before_birthday = f"(month({event}), day({event})) < (month({birth}), day({birth}))"
    return f"least(year({event}) - year({birth}) - ({before_birthday})::INTEGER, {config.AGE_CAP})"


def _strings(con: duckdb.DuckDBPyConnection, sql: str) -> list[str]:
    return [value for (value,) in con.execute(sql).fetchall() if value is not None]


def _flag(con: duckdb.DuckDBPyConnection, values: list[str]) -> str:
    """Put values in the `flagged` table and return a subquery over them."""
    con.execute("CREATE OR REPLACE TABLE flagged (value VARCHAR)")
    ingest.insert_rows(con, "flagged", [(v,) for v in values])
    return "(SELECT value FROM flagged)"


def _screen_codes(con: duckdb.DuckDBPyConnection, identifiers: Identifiers) -> None:
    """Drop rows whose code is really an identifier (e.g. an SSN typed into CODE).

    A code used by many patients is vocabulary, whatever it happens to look like.
    """
    for table in _EVENT_TABLES:
        rare = _strings(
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
    ingest.insert_rows(con, "flagged_number", [(v,) for v in hits])
    condition = "value_num IN (SELECT value FROM flagged_number)"
    con.execute(
        "INSERT INTO audit SELECT 'observations', line, 'row.identifier_in_code' "
        f"FROM clean_observations WHERE {condition}"
    )
    con.execute(f"DELETE FROM clean_observations WHERE {condition}")


def _screen_text(con: duckdb.DuckDBPyConnection, identifiers: Identifiers) -> None:
    """Blank text that holds an identifier, is long, or is too rare to be a category."""
    for table, column, rare_rule, plain_names in _TEXT_COLUMNS:
        values = _strings(
            con,
            f"SELECT DISTINCT {column} FROM clean_{table} "
            f"WHERE length({column}) <= {config.MAX_TEXT_LENGTH}",
        )
        hits = [
            v
            for v in values
            if not (column == "unit" and v in config.KNOWN_UNITS)
            and identifiers.found_in(v, plain_names)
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


def _screen_drugs(con: duckdb.DuckDBPyConnection, identifiers: Identifiers) -> None:
    """Keep only ingredients that enough patients take and that are not identifiers.

    This is done per ingredient, not per description, so every query that could be answered
    (10 or more patients) still finds all of its patients.
    """
    common = set(
        _strings(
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
    ingest.insert_rows(con, "renamed", renamed)
    con.execute(
        "INSERT INTO audit SELECT 'medications', line, rule "
        "FROM clean_medications JOIN renamed ON generic_name = old"
    )
    con.execute("UPDATE clean_medications SET generic_name = new FROM renamed "
                "WHERE generic_name = old")  # fmt: skip
    con.execute("DELETE FROM drug_ingredient")
    ingest.insert_rows(con, "drug_ingredient", sorted(kept))


def _drug_review(con: duckdb.DuckDBPyConnection, identifiers: Identifiers) -> list[tuple]:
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


_RELEASED = ("patient", "condition", "medication", "observation", "drug_ingredient")


def _check_leaks(
    con: duckdb.DuckDBPyConnection, identifiers: Identifiers, drug_rows: list[tuple]
) -> None:
    """The last gate: search everything about to be written for identifiers.

    Made-up ids are checked by shape. Demographics can only hold values from a fixed list.
    """
    for table in _RELEASED:
        columns = _strings(
            con,
            "SELECT column_name FROM information_schema.columns "
            f"WHERE table_name = 'release_{table}' AND data_type = 'VARCHAR'",
        )
        for column in columns:
            if column in ("sex", "race", "ethnicity"):
                continue
            source = f"FROM release_{table} WHERE {column} IS NOT NULL"
            if column == "code":  # as in _screen_codes: only rare codes can be identifiers
                values = _strings(
                    con,
                    f"SELECT code {source} GROUP BY code "
                    f"HAVING count(DISTINCT patient_key) < {config.MIN_COHORT}",
                )
            else:
                values = _strings(con, f"SELECT DISTINCT {column} {source}")
                if column == "unit":
                    values = [v for v in values if v not in config.KNOWN_UNITS]
            if column.endswith("_key"):
                bad = sum(not PSEUDONYM.fullmatch(v) for v in values)
            else:
                bad = sum(identifiers.found_in(v, column in _FREE_TEXT) for v in values)
            if bad:
                raise LeakError(f"{bad} value(s) in {table}.{column} contain an identifier")
    if any(identifiers.found_in(v, plain_names=False) for row in drug_rows for v in row[1:] if v):
        raise LeakError("drug_names.csv would contain an identifier")


def _publish(con: duckdb.DuckDBPyConnection, path: Path) -> None:
    path.unlink(missing_ok=True)
    con.execute("ATTACH '" + str(path).replace("'", "''") + "' AS published")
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


def _normalisation(con: duckdb.DuckDBPyConnection) -> list[dict]:
    """How many rows each rewrite touched. Nothing is dropped, so they are not audit rows."""

    def row(sql: str) -> tuple:
        found = con.execute(sql).fetchone()
        assert found is not None
        return found

    done = []
    for source, columns in (
        ("conditions", ("START", "STOP")),
        ("medications", ("START", "STOP")),
        ("observations", ("DATE",)),
    ):
        timed = " OR ".join(f"length({c}) > 10" for c in columns)
        (n,) = row(f"SELECT count(*) FROM raw_{source} WHERE {timed}")
        done.append((source, "timestamp reduced to a calendar date (YYYY-MM-DD)", n))

    (mapped, names) = row(
        "SELECT count(generic_name), count(DISTINCT generic_name) FROM clean_medications"
    )
    (descriptions,) = row("SELECT count(DISTINCT description) FROM drug_usage")
    what = f"drug description replaced by a generic name ({descriptions} into {names})"
    done.append(("medications", what, mapped))

    for source, columns in (
        ("conditions", ("start_date", "stop_date")),
        ("medications", ("start_date", "stop_date")),
        ("observations", ("obs_date",)),
    ):
        moved = " OR ".join(
            f"(patient_id, {c}) IN (SELECT (patient_id, day) FROM late)" for c in columns
        )
        (n, people) = row(
            f"SELECT count(*), count(DISTINCT patient_id) FROM clean_{source} WHERE {moved}"
        )
        what = f"date after a 90th birthday renumbered, not only shifted ({people} patients)"
        done.append((source, what, n))
    return [{"source": s, "what": w, "rows": n} for s, w, n in done]


def _report(con: duckdb.DuckDBPyConnection, loaded: ingest.Loaded, as_of: date) -> dict:
    def count(sql: str) -> int:
        row = con.execute(sql).fetchone()
        assert row is not None
        return row[0]

    tables = {}
    for source in config.FILES:
        dropped = count(
            f"""SELECT count(DISTINCT line) FROM audit WHERE source = '{source}' AND rule IN
                (SELECT rule FROM rules WHERE action IN ('reject', 'remove'))"""
        )
        kept = count(f"SELECT count(*) FROM clean_{source}")
        # Counted from the file itself, not from kept + dropped, so a lost row shows up.
        # A row whose quoted field spans lines is one row.
        read = loaded.data_lines[source] - loaded.continuation[source]
        if read != kept + dropped:
            raise AccountingError(
                f"{source}.csv: {read} rows read, but {kept} kept and {dropped} logged as "
                "dropped. Nothing was published."
            )
        tables[source] = {"read": read, "kept": kept, "dropped": dropped}
    affected = {
        (source, rule): n
        for source, rule, n in con.execute(
            "SELECT source, rule, count(*) FROM audit GROUP BY source, rule"
        ).fetchall()
    }
    rules = [
        {"source": source, "rule": rule, "action": action,
         "rows": affected.get((source, rule), 0), "why": why}
        for rule, (action, why) in config.RULES.items()
        for source in config.files_for(rule)
    ]  # fmt: skip
    return {
        "as_of": as_of.isoformat(),
        "tables": tables,
        "rules": rules,
        "normalisation": _normalisation(con),
        "blank_fields": loaded.blank_fields,
    }


def _report_markdown(report: dict) -> str:
    lines = [f"# Pipeline report (as of {report['as_of']})", "", "## Rows", ""]
    lines += ["| file | read | kept | dropped |", "|---|---:|---:|---:|"]
    for name, t in report["tables"].items():
        lines.append(f"| {name}.csv | {t['read']:,} | {t['kept']:,} | {t['dropped']:,} |")

    # One line per rule, one column per file; "-" where a rule does not apply to a file.
    by_rule: dict[str, dict[str, int]] = {}
    for r in report["rules"]:
        by_rule.setdefault(r["rule"], {})[r["source"]] = r["rows"]
    lines += ["", "## Rows affected by each rule (0 = checked, nothing found)", ""]
    lines += ["| rule | action | " + " | ".join(config.FILES) + " | why |"]
    lines += ["|---|---|" + "---:|" * len(config.FILES) + "---|"]
    for rule, counts in by_rule.items():
        action, why = config.RULES[rule]
        cells = " | ".join(f"{counts[f]:,}" if f in counts else "-" for f in config.FILES)
        lines.append(f"| {rule} | {action} | {cells} | {why} |")

    lines += ["", "## Rows rewritten by normalisation", ""]
    lines += ["| file | change | rows |", "|---|---|---:|"]
    for n in report["normalisation"]:
        lines.append(f"| {n['source']}.csv | {n['what']} | {n['rows']:,} |")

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
            loaded = ingest.load(con, data_dir, Path(scratch))
            clean.clean_patients(con, as_of)
            clean.clean_conditions(con, as_of)
            clean.clean_medications(con, as_of)
            clean.clean_observations(con, as_of)

            identifiers = collect_identifiers(con, loaded.rejected_patient_lines)
            _screen_codes(con, identifiers)
            _screen_text(con, identifiers)
            _screen_drugs(con, identifiers)
            _deidentify(con, names)

            report = _report(con, loaded, as_of)
            markdown = _report_markdown(report)
            drug_rows = _drug_review(con, identifiers)
            _check_leaks(con, identifiers, drug_rows)

            staging = out_dir / (DATABASE + ".building")
            _publish(con, staging)
            staging.replace(out_dir / DATABASE)
            # A new build is a new release of the dataset: its query history starts empty.
            (out_dir / HISTORY).unlink(missing_ok=True)
            with (out_dir / "drug_names.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["code", "source_description", "generic_name"])
                writer.writerows(drug_rows)
            con.execute(
                "COPY (SELECT a.source || '.csv' AS file, a.line, a.rule, r.action, r.why "
                "FROM audit a JOIN rules r USING (rule) ORDER BY 1, 2, 3) TO '"
                + str(out_dir / "audit_log.csv").replace("'", "''")
                + "' (HEADER)"
            )
            (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            (out_dir / "report.md").write_text(markdown, encoding="utf-8")
        finally:
            con.close()
    return report
