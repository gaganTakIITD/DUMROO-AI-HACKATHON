"""Command line: run, ask, question, serve, verify."""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

import duckdb
from pydantic import ValidationError

from minicdp.config import MIN_COHORT
from minicdp.ingest import InputError
from minicdp.language import Catalogue, ModelUnavailable, NotUnderstood, interpret
from minicdp.pipeline import DATABASE, AccountingError, LeakError, build
from minicdp.query import (
    HISTORY,
    REFUSAL,
    CohortQuery,
    Ledger,
    connect,
    count_patients,
    matching_patients,
)
from minicdp.verify import independent_count

ROOT = Path(__file__).resolve().parent.parent
RESEARCH_QUESTION = ROOT / "queries" / "research_question.json"


def _load_query(path: Path) -> CohortQuery:
    return CohortQuery.model_validate_json(path.read_text(encoding="utf-8"))


def _ask(out_dir: Path, query: CohortQuery) -> int | None:
    with connect(out_dir / DATABASE) as con:
        return count_patients(con, query, Ledger(con, out_dir / HISTORY))


def _check(out_dir: Path, data_dir: Path, query: CohortQuery, as_of: date | None) -> int:
    """For the data owner (who holds the raw files). Exit code: 0 match, 1 mismatch, 3 refused.

    Never shows a count under MIN_COHORT. A larger count that researchers would be refused,
    because of what it could be combined with, is shown here and labelled as such.
    """
    count = _ask(out_dir, query)
    if count is None:
        with connect(out_dir / DATABASE) as con:
            count = len(matching_patients(con, query))
        print(REFUSAL)
        if count < MIN_COHORT:
            return 3
        print("  That applies to researchers. You hold the raw data, so for checking only:")
    independent = independent_count(data_dir, query, as_of)
    agree = count == independent
    print(f"  pipeline answer:    {count}")
    if independent < MIN_COHORT:  # a small count is never shown, whoever computed it
        print(f"  independent answer: under {MIN_COHORT}  (raw CSVs, separate code)")
        print("  MISMATCH: check audit_log.csv before using either number")
        return 1
    print(f"  independent answer: {independent}  (raw CSVs, separate code)")
    print("  MATCH" if agree else "  MISMATCH: check audit_log.csv before using either number")
    return 0 if agree else 1


def _run(args: argparse.Namespace) -> int:
    report = build(args.data, args.out, args.key_file, args.as_of)
    print(f"\nBuilt {args.out / DATABASE}")
    for name, t in report["tables"].items():
        print(f"  {name:13} read {t['read']:>10,}  kept {t['kept']:>10,}  dropped {t['dropped']:,}")
    print(f"Rules and counts: {args.out / 'report.md'}   Every row: {args.out / 'audit_log.csv'}")
    print("\nResearch question (queries/research_question.json):")
    result = _check(args.out, args.data, _load_query(args.query), args.as_of)
    # Refusing a small count is correct behaviour, not a failed run.
    return 0 if result == 3 else result


def _question(args: argparse.Namespace) -> int:
    """Ask in plain English. Exit code: 0 answered, 2 not understood, 3 refused."""
    with connect(args.out / DATABASE) as con:
        try:
            found = interpret(args.text, Catalogue.load(con))
        except (NotUnderstood, ModelUnavailable) as error:
            print(f"I can't answer that. {error}", file=sys.stderr)
            return 2
    print("Understood as patients who:")
    for line in found.understood_as:
        print(f"  - {line}")
    patients = _ask(args.out, found.query)
    print(REFUSAL if patients is None else f"{patients} patients")
    return 3 if patients is None else 0


def _serve(args: argparse.Namespace) -> int:
    import uvicorn

    from minicdp.api import create_app

    uvicorn.run(create_app(args.out / DATABASE), host=args.host, port=args.port)
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="minicdp", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def command(name: str, help_text: str) -> argparse.ArgumentParser:
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument("--out", type=Path, default=Path("out"), help="output folder")
        return sub

    run = command("run", "build the dataset from a data folder and answer the question")
    run.add_argument("--data", type=Path, required=True, help="folder with the four CSV files")
    run.add_argument("--key-file", type=Path, default=Path(".secrets/pseudonym.key"))
    run.add_argument("--as-of", type=date.fromisoformat, help="later dates are rejected")
    run.add_argument("--query", type=Path, default=RESEARCH_QUESTION)

    ask = command("ask", "count patients for a query file")
    ask.add_argument("query", type=Path)

    question = command("question", "ask in plain English (needs Ollama)")
    question.add_argument("text")

    verify = command("verify", "re-derive a query's answer from the raw files and compare")
    verify.add_argument("query", type=Path, nargs="?", default=RESEARCH_QUESTION)
    verify.add_argument("--data", type=Path, required=True)
    verify.add_argument("--as-of", type=date.fromisoformat)

    serve = command("serve", "start the HTTP query API")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "run":
            return _run(args)
        if args.command == "serve":
            return _serve(args)
        if args.command == "question":
            return _question(args)
        if args.command == "verify":
            return _check(args.out, args.data, _load_query(args.query), args.as_of)
        patients = _ask(args.out, _load_query(args.query))
        print(REFUSAL if patients is None else f"{patients} patients")
        return 3 if patients is None else 0
    except (
        InputError,
        LeakError,
        AccountingError,
        FileNotFoundError,
        ValueError,
        ValidationError,
    ) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    except duckdb.Error as error:
        # Database errors can quote the offending value, which may identify someone.
        if os.environ.get("MINICDP_DEBUG"):
            raise
        print(f"error: {type(error).__name__} while processing the data (details withheld "
              "as they may quote patient data; set MINICDP_DEBUG=1 to see them)",
              file=sys.stderr)  # fmt: skip
        return 2
