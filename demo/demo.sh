#!/usr/bin/env sh
# The whole demo: build, answer the research question, use the API, attack it.
#   ./demo/demo.sh /path/to/coherent-clinical-data-csv
set -eu
[ $# -eq 1 ] || { echo "usage: ./demo/demo.sh DATA_DIR" >&2; exit 2; }
data=$(cd "$1" && pwd)
cd "$(dirname "$0")/.."

echo "\$ ./run.sh DATA_DIR"
./run.sh "$data"

echo
echo "\$ minicdp serve   # then ask over HTTP"
.venv/bin/minicdp serve --port 8765 >/dev/null 2>&1 &
server=$!
trap 'kill "$server" 2>/dev/null || true' EXIT
for _ in 1 2 3 4 5 6 7 8 9 10; do
  curl -s -o /dev/null http://127.0.0.1:8765/openapi.json && break
  sleep 1
done
post() {
  echo "POST /count  $1"
  curl -s -X POST http://127.0.0.1:8765/count -H 'content-type: application/json' -d "$1"
  echo
}
post '{"diagnoses":["44054006"],"drugs":[{"name":"metformin","min_age_at_first":18}],"labs":[{"code":"4548-4","op":">","value":5.7,"after_first":"metformin"}]}'
echo "# The same without 'after_first' would expose a handful of patients by subtraction:"
post '{"diagnoses":["44054006"],"drugs":[{"name":"metformin","min_age_at_first":18}],"labs":[{"code":"4548-4","op":">","value":5.7}]}'

echo
echo "\$ python demo/break_it.py --data DATA_DIR"
.venv/bin/python demo/break_it.py --data "$data"
