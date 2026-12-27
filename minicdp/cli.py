"""Command line: run, ask, serve, verify."""

from __future__ import annotations

import argparse
import sys
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from minicdp.ingest import InputError
from minicdp.pipeline import DATABASE, LeakError, build
from minicdp.query import HISTORY, REFUSAL, CohortQuery, Ledger, connect, count_patients
from minicdp.verify import independent_count

ROOT = Path(__file__).resolve().parent.parent
RESEARCH_QUESTION = ROOT / "queries" / "research_question.json"


def _load_query(path: Path) -> CohortQuery:
    return CohortQuery.model_validate_json(path.read_text())


def _ask(out_dir: Path, query: CohortQuery) -> int | None:
    with connect(out_dir / DATABASE) as con:
        return count_patients(con, query, Ledger(con, out_dir / HISTORY))


def _check(out_dir: Path, data_dir: Path, query: CohortQuery) -> int:
    """Exit code: 0 match, 1 mismatch, 3 refused."""
    released = _ask(out_dir, query)
    if released is None:
        print(REFUSAL)
        return 3
    independent = independent_count(data_dir, query)
    agree = released == independent
    print(f"  pipeline answer:    {released}")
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
    return _check(args.out, args.data, _load_query(args.query))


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

    verify = command("verify", "re-derive a query's answer from the raw files and compare")
    verify.add_argument("query", type=Path, nargs="?", default=RESEARCH_QUESTION)
    verify.add_argument("--data", type=Path, required=True)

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
        if args.command == "verify":
            return _check(args.out, args.data, _load_query(args.query))
        patients = _ask(args.out, _load_query(args.query))
        print(REFUSAL if patients is None else f"{patients} patients")
        return 3 if patients is None else 0
    except (InputError, LeakError, FileNotFoundError, ValueError, ValidationError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
