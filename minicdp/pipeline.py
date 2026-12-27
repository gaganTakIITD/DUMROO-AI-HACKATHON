"""Raw CSV folder -> de-identified database, audit log and report.

Raw data is held in memory and never written to the output folder. (The one temporary copy,
for a file with mixed line endings, sits in a private folder that is deleted.) The database is
built from de-identified tables only, and is put in place only if the leak check passes.
"""

from __future__ import annotations

import csv
import json
import tempfile
from datetime import date
from pathlib import Path

import duckdb

from minicdp import clean, config, ingest
from minicdp.db import insert_rows, literal
from minicdp.privacy import Pseudonymizer, collect_identifiers, load_key
from minicdp.query import HISTORY
from minicdp.release import LeakError, check_leaks, deidentify, publish
from minicdp.report import AccountingError, markdown, summarise
from minicdp.screen import drug_review, screen_codes, screen_drugs, screen_text

__all__ = ["DATABASE", "AccountingError", "LeakError", "build"]

DATABASE = "clinical.duckdb"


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
            insert_rows(con, "rules", [(r, *v) for r, v in config.RULES.items()])
            loaded = ingest.load(con, data_dir, Path(scratch))
            clean.clean_patients(con, as_of)
            clean.clean_conditions(con, as_of)
            clean.clean_medications(con, as_of)
            clean.clean_observations(con, as_of)

            identifiers = collect_identifiers(con, loaded.rejected_patient_lines)
            screen_codes(con, identifiers)
            screen_text(con, identifiers)
            screen_drugs(con, identifiers)
            deidentify(con, names)

            report = summarise(con, loaded, as_of)
            text = markdown(report)
            drug_rows = drug_review(con, identifiers)
            check_leaks(con, identifiers, drug_rows)

            staging = out_dir / (DATABASE + ".building")
            publish(con, staging)
            staging.replace(out_dir / DATABASE)
            # A new build is a new release of the dataset: its query history starts empty.
            (out_dir / HISTORY).unlink(missing_ok=True)
            with (out_dir / "drug_names.csv").open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle)
                writer.writerow(["code", "source_description", "generic_name"])
                writer.writerows(drug_rows)
            con.execute(
                "COPY (SELECT a.source || '.csv' AS file, a.line, a.rule, r.action, r.why "
                "FROM audit a JOIN rules r USING (rule) ORDER BY 1, 2, 3) "
                f"TO {literal(out_dir / 'audit_log.csv')} (HEADER)"
            )
            (out_dir / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
            (out_dir / "report.md").write_text(text, encoding="utf-8")
        finally:
            con.close()
    return report
