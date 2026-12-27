"""Account for every row of every file and describe what each rule did."""

from __future__ import annotations

from datetime import date

import duckdb

from minicdp import config
from minicdp.db import one
from minicdp.ingest import Loaded


class AccountingError(Exception):
    """A row is neither in the dataset nor in the audit log. Nothing is published."""


def _normalisation(con: duckdb.DuckDBPyConnection) -> list[dict]:
    """How many rows each rewrite touched. Nothing is dropped, so they are not audit rows."""
    done = []
    for source, columns in (
        ("conditions", ("START", "STOP")),
        ("medications", ("START", "STOP")),
        ("observations", ("DATE",)),
    ):
        timed = " OR ".join(f"length({c}) > 10" for c in columns)
        (n,) = one(con, f"SELECT count(*) FROM raw_{source} WHERE {timed}")
        done.append((source, "timestamp reduced to a calendar date (YYYY-MM-DD)", n))

    (mapped, names) = one(
        con, "SELECT count(generic_name), count(DISTINCT generic_name) FROM clean_medications"
    )
    (descriptions,) = one(con, "SELECT count(DISTINCT description) FROM drug_usage")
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
        (n, people) = one(
            con, f"SELECT count(*), count(DISTINCT patient_id) FROM clean_{source} WHERE {moved}"
        )
        what = f"date after a 90th birthday renumbered, not only shifted ({people} patients)"
        done.append((source, what, n))
    return [{"source": s, "what": w, "rows": n} for s, w, n in done]


def summarise(con: duckdb.DuckDBPyConnection, loaded: Loaded, as_of: date) -> dict:
    """Rows read, kept and dropped per file, and rows touched by every rule."""
    tables = {}
    for source in config.FILES:
        (dropped,) = one(
            con,
            f"""SELECT count(DISTINCT line) FROM audit WHERE source = '{source}' AND rule IN
                (SELECT rule FROM rules WHERE action IN ('reject', 'remove'))""",
        )
        (kept,) = one(con, f"SELECT count(*) FROM clean_{source}")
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


def markdown(report: dict) -> str:
    """The report as a page a person can read."""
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
