# Mini Clinical Data Platform

Turns four raw patient CSVs into one private, queryable dataset. Dumroo Hackathon 2026, Problem 3.

## Run it

Needs Python 3.10+.

```sh
./run.sh /path/to/coherent-clinical-data-csv
```

The first run creates `.venv` and installs three libraries (DuckDB, FastAPI, Uvicorn). It then
builds the dataset, answers the research question, and re-derives the answer from the raw files
with separate code. About 30 seconds on 1.9 million rows. Any folder with the same layout works.

On Windows: `python -m venv .venv`, `.venv\Scripts\pip install -e .`, then
`.venv\Scripts\minicdp run --data DIR`.

**Answer on the supplied data: 66 patients.**

| Output in `out/` | What it is |
|---|---|
| `clinical.duckdb` | The de-identified dataset |
| `audit_log.csv` | Every row rejected, removed, repaired or flagged: file, line, rule, reason |
| `report.md`, `report.json` | Rows affected by each rule, blank fields per column |
| `drug_names.csv` | Every drug description and the generic name given to it, for human review |
| `query_history.txt` | Patient groups already released (see [privacy](docs/PRIVACY.md)) |

`.secrets/pseudonym.key` is created on first run. It drives the made-up IDs and date shifts: keep
it to get the same IDs next time, and never give it to researchers (or set `MINICDP_KEY`).

## Ask questions

```sh
.venv/bin/minicdp ask queries/research_question.json
.venv/bin/minicdp serve      # HTTP API, interactive docs at http://127.0.0.1:8000/docs
```

A query is a list of criteria that must all hold:

```json
{
  "diagnoses": ["44054006"],
  "drugs":  [{ "name": "metformin", "min_age_at_first": 18 }],
  "labs":   [{ "code": "4548-4", "op": ">", "value": 5.7, "after_first": "metformin" }]
}
```

| Route | Returns |
|---|---|
| `POST /count` | `{"patients": n}`, or 403 with one fixed refusal message |
| `GET /counts/diagnoses`, `/drugs`, `/labs` | A catalogue, counts rounded down to a multiple of 10 |

Nothing returns a row, and there is no free-form SQL.

## Break it

```sh
.venv/bin/python demo/break_it.py --data DIR     # 13 bad inputs and 6 hostile queries
.venv/bin/pip install -e '.[dev]' && .venv/bin/pytest
./demo/demo.sh DIR                               # the whole demo, including the HTTP API
```

## Rules, and how many rows each affected (supplied data)

3,539 patients, 35,874 conditions and 371,210 medications are all kept. Observations: 1,480,409
read, 1,479,160 kept.

| Decision | Why | Rows |
|---|---|---:|
| Remove exact repeats | Same value in every column is the same record | 1,249 |
| Total protein `68.6 g/dL` → `6.86` | These are g/L values labelled g/dL | 12,773 |
| Globulin `2.7 g/L` → `2.7 g/dL` | These are g/dL values labelled g/L; converting by label gives 0.27 | 12,773 |
| `[iU]/L`, `mL/min`, `K/uL`, `ng/dl` respelled | Same size unit, so one spelling per test | 14,699 |
| Stop before start: blank the stop, keep the row | The start date is still good | 70 |
| Keep records up to a year after death | Death certificates and yearly summaries arrive late | 2,222 |
| Keep same patient + drug + start rows | They differ in stop or cost, so are not repeats | 17,003 |
| Keep conflicting results from one instant | Cannot tell which is right; "at least one" still works | 5,838 |
| Remove text answers shared by fewer than 10 patients | Rare free text identifies people. All 2,144 ECG waveforms are unique, so biometric | 2,233 |
| Remove names (of tests or diagnoses) used for fewer than 10 patients | The code stays, so nothing is lost for counting | 358 |
| Keep two patients who share an SSN separate | Different names and birth dates (7 pairs) | 14 |
| Blank `STOP`, `ENCOUNTER`, `DEATHDATE` | Meaningful (ongoing, no visit, alive), so kept | — |

Also enforced, with nothing to catch in the supplied data: blank or impossible dates, dates
before birth, in the future or more than a year after death, unknown or blank patient, blank or
non-numeric results, unknown units, impossible values, bad codes, malformed or empty lines,
missing columns. All rules live in [`minicdp/config.py`](minicdp/config.py).

Dates are stored as `YYYY-MM-DD`, using the calendar date as written. Drugs are stored as generic
ingredient names. Each lab test has one unit.

## Code map

| File | Job |
|---|---|
| `config.py` | Every rule, unit, range and threshold |
| `ingest.py` | CSV → staging; every line is accounted for |
| `clean.py` | Validation and normalization (one SQL step per file) |
| `drugs.py` | Description → generic ingredients |
| `privacy.py` | Keyed IDs, date shift, identifier screening |
| `pipeline.py` | Orchestration, leak check, publishing, report |
| `query.py` | Query model, counting, disclosure control |
| `api.py`, `cli.py` | Front ends |
| `verify.py` | Independent re-derivation of an answer |

Design, limits and AI log: [docs/DESIGN.md](docs/DESIGN.md).

Data: Coherent Data Set, MITRE, CC BY 4.0. No patient data is in this repository.
