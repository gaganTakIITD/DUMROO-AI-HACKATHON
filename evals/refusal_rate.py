"""How often does the disclosure guard refuse large queries? Measured on a built dataset.

    python evals/refusal_rate.py [out/clinical.duckdb]

Asks the research question, then the 15 largest diagnosis and drug groups in a random order,
20 times over, and prints how often the query at each position was answered.
"""

from __future__ import annotations

import random
import sys
import tempfile
from pathlib import Path

from minicdp.query import CohortQuery, Ledger, connect, count_patients, counts_by

RESEARCH = Path(__file__).parents[1] / "queries" / "research_question.json"
ORDERS = 20


def main(database: Path) -> None:
    research = CohortQuery.model_validate_json(RESEARCH.read_text(encoding="utf-8"))
    with connect(database) as con:
        groups = [
            (row["patients_at_least"], {"diagnoses": [row["code"]]})
            for row in counts_by(con, "diagnoses")
        ] + [
            (row["patients_at_least"], {"drugs": [{"name": row["code"]}]})
            for row in counts_by(con, "drugs")
        ]
        largest = [query for _, query in sorted(groups, key=lambda g: -g[0])[:15]]
        answered = [0] * len(largest)
        for seed in range(ORDERS):
            with tempfile.TemporaryDirectory() as scratch:
                ledger = Ledger(con, Path(scratch) / "history")
                count_patients(con, research, ledger)
                for position, query in enumerate(random.Random(seed).sample(largest, len(largest))):
                    reply = count_patients(con, CohortQuery.model_validate(query), ledger)
                    answered[position] += reply is not None
    for position, count in enumerate(answered, start=2):
        print(f"query {position:>2}: answered in {count / ORDERS:.0%} of orders")


if __name__ == "__main__":
    main(Path(sys.argv[1] if len(sys.argv) > 1 else "out/clinical.duckdb"))
