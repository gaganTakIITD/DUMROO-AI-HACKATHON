#!/usr/bin/env sh
# Shortcut for run.py (see there):  ./run.sh /path/to/coherent-clinical-data-csv
exec python3 "$(dirname "$0")/run.py" "$@"
