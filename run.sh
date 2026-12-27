#!/usr/bin/env sh
# One command: set up a virtualenv (first run only), build from DATA_DIR,
# answer the research question and double-check it against the raw files.
#   ./run.sh /path/to/coherent-clinical-data-csv
set -eu
[ $# -ge 1 ] || { echo "usage: ./run.sh DATA_DIR [extra 'minicdp run' options]" >&2; exit 2; }
data=$(cd "$1" && pwd)
shift
cd "$(dirname "$0")"
if [ ! -x .venv/bin/minicdp ]; then
  echo "First run: installing into .venv ..."
  python3 -m venv .venv
  .venv/bin/pip install --disable-pip-version-check --editable . >.venv/install.log 2>&1 ||
    { cat .venv/install.log >&2; exit 1; }
fi
exec .venv/bin/minicdp run --data "$data" "$@"
