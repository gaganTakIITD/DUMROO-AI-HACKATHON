#!/usr/bin/env python3
"""One command: set up a virtualenv (first run only), build from DATA_DIR, answer the
research question and double-check it against the raw files.

    python run.py /path/to/coherent-clinical-data-csv [extra `minicdp run` options]

Works on Linux, macOS and Windows and needs only the standard library to start.
"""

import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main(argv: list[str]) -> int:
    if not argv:
        print("usage: python run.py DATA_DIR [extra 'minicdp run' options]", file=sys.stderr)
        return 2
    data = Path(argv[0]).resolve()  # before we change folder
    windows = os.name == "nt"
    bin_dir = ROOT / ".venv" / ("Scripts" if windows else "bin")
    program = bin_dir / ("minicdp.exe" if windows else "minicdp")
    if not program.exists():
        print("First run: installing into .venv ...", flush=True)
        venv.create(ROOT / ".venv", with_pip=True)
        install = [bin_dir / "python", "-m", "pip", "install", "--disable-pip-version-check"]
        done = subprocess.run([*install, "--editable", ROOT], capture_output=True, text=True)
        if done.returncode:
            print(done.stdout + done.stderr, file=sys.stderr)
            return done.returncode
    return subprocess.run([program, "run", "--data", data, *argv[1:]], cwd=ROOT).returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
