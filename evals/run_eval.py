"""Which local model should read the questions? Measure it.

    python evals/run_eval.py qwen3:4b-instruct-2507-q4_K_M
    python evals/run_eval.py --questions evals/holdout.json qwen3:4b-instruct-2507-q4_K_M

"wrong" is the number that matters: an answer to a different question than the one asked.
A "safe miss" only asks the user to reword.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from collections import Counter
from pathlib import Path

from minicdp.language import Catalogue, NotUnderstood, interpret
from minicdp.ollama import BadReply, ModelUnavailable, ask_ollama
from minicdp.query import CohortQuery, connect

QUESTIONS = Path(__file__).with_name("questions.json")


def normal(query: CohortQuery) -> str:
    """Order of criteria does not matter."""
    data = query.model_dump()
    return json.dumps({k: sorted(map(json.dumps, v)) for k, v in data.items()}, sort_keys=True)


def score(model: str, catalogue: Catalogue, cases: list[dict], verbose: bool) -> None:
    os.environ["MINICDP_MODEL"] = model
    ask_ollama("How many patients have asthma?")  # load the model before timing
    results, seconds = Counter(), []
    for case in cases:
        expected = None if case["expect"] is None else CohortQuery.model_validate(case["expect"])
        started = time.monotonic()
        try:
            got = interpret(case["q"], catalogue).query
            problem = None
        except NotUnderstood as error:
            got, problem = None, str(error)
        seconds.append(time.monotonic() - started)
        if expected is None:
            outcome = "refused, correctly" if got is None else "WRONG"
        elif got is None:
            outcome = "safe miss"
        else:
            outcome = "right" if normal(got) == normal(expected) else "WRONG"
        results[outcome] += 1
        if verbose and outcome in ("WRONG", "safe miss"):
            print(f"    {outcome}: {case['q'][:70]}\n      {problem or got.model_dump()}")
    answerable = sum(case["expect"] is not None for case in cases)
    print(
        f"{model:22} right {results['right']:>2}/{answerable}   refused correctly "
        f"{results['refused, correctly']:>2}/{len(cases) - answerable}   safe misses "
        f"{results['safe miss']}   WRONG {results['WRONG']}   "
        f"median {sorted(seconds)[len(seconds) // 2]:.1f}s"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("models", nargs="+")
    parser.add_argument("--database", type=Path, default=Path("out/clinical.duckdb"))
    parser.add_argument("--questions", type=Path, default=QUESTIONS)
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()
    cases = json.loads(args.questions.read_text(encoding="utf-8"))
    with connect(args.database) as con:
        catalogue = Catalogue.load(con)
    for model in args.models:
        try:
            score(model, catalogue, cases, args.verbose)
        except (ModelUnavailable, BadReply) as error:
            print(f"{model:22} unavailable: {error}")


if __name__ == "__main__":
    main()
