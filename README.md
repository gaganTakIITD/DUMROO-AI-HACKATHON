# Mini Clinical Data Platform

Turns four raw CSVs of synthetic patient records into one private, queryable dataset. Dumroo Hackathon 2026, Problem 3.

By Gagan, built with Claude Code; see the [AI log](docs/DESIGN.md#ai-log).

## Run it

Needs Python 3.10+.

```sh
./run.sh /path/to/coherent-clinical-data-csv        # Linux, macOS, WSL
python run.py /path/to/coherent-clinical-data-csv   # any system, including Windows
```

The first run creates `.venv` and installs three libraries (DuckDB, FastAPI, Uvicorn). It then
builds the dataset, answers the research question, and re-derives the answer from the raw files
with separate code. About 25 seconds on 1.9 million rows. Any folder with the same layout works.

Exit code 0 means the run succeeded (a refused small count is a success), 1 that the two
implementations disagree, 2 that the input could not be used. On Windows the commands below are
under `.venv\Scripts\` instead of `.venv/bin/`.

If Windows Smart App Control blocks a library ("An Application Control policy has blocked this
file"), use Python 3.13 with older releases of the two compiled ones:

```powershell
winget install -e --id Python.Python.3.13      # then open a new PowerShell window
py -3.13 -m venv .venv313
.venv313\Scripts\pip install -e . "duckdb==1.4.3" "pydantic==2.12.5"
.venv313\Scripts\minicdp run --data DIR
```

If it is still blocked, run it in WSL (Linux inside Windows) with `./run.sh`.

**Answer on the supplied data: 66 patients.**

| Output in `out/` | What it is |
|---|---|
| `clinical.duckdb` | The de-identified dataset |
| `audit_log.csv` | Every row rejected, removed, repaired or flagged: file, line, rule, reason |
| `report.md`, `report.json` | Rows affected by each rule (0 = checked, nothing found), rows rewritten, blank fields |
| `drug_names.csv` | Drug descriptions and the generic names given to them, for human review |
| `query_history.txt` | Patient groups already released (see [privacy](docs/PRIVACY.md)) |

`.secrets/pseudonym.key` is created on first run. It drives the made-up IDs and date shifts: keep
it to get the same IDs next time, and never give it to researchers. Or set `MINICDP_KEY` (32 or more
characters).

## Ask in plain English (optional)

A local model in [Ollama](https://ollama.com/download) turns a sentence into a query. JSON queries
work without it.

```sh
ollama pull qwen3:4b-instruct-2507-q4_K_M          # 2.5 GB, once
.venv/bin/minicdp serve                            # http://127.0.0.1:8000
.venv/bin/minicdp question "How many stroke patients are taking clopidogrel?"
```

The page also builds JSON queries from dropdowns filled from the loaded data.

The model only proposes; [`language.py`](minicdp/language.py) decides:

- Ollama is not sent loaded patient rows, codes or result counts. Anything typed in the question does
  go to the configured host, with fixed instructions and a JSON schema.
- Names are looked up in the dataset's catalogue.
- Every word must be accounted for. "female", "not", "children" or "from Boston" get a refusal,
  never a silently broader answer.
- The reading is shown back, and the count obeys the same refusal rules.

**Limits:** counts only, over diagnoses, drugs, lab thresholds and age at first dose, joined by
"and". No "or", "not", sex, race, time windows, averages or text results. The model can misread, so
check the reading it shows. Tested only on Linux with 4 CPU cores.

`MINICDP_MODEL` picks another model and `OLLAMA_HOST` another address. Questions are sent there, so
keep it local.

**Model choice** (`evals/run_eval.py` on the 56 questions in `evals/`):

| Model | Answered correctly | Refused when it should | Wrong answers | Median wait |
|---|---:|---:|---:|---:|
| `qwen3:4b-instruct` (default) | 30 of 32 | 24 of 24 | 0 | 7–13 s |
| `gemma4:e2b` | 30 of 32 | 24 of 24 | 0 | 4–7 s |

Waits are per question file, on 4 CPU cores with tests also running. The checks were tightened after
seeing many of these questions, so expect more "please reword" replies on new phrasing.

## Ask with JSON

```sh
.venv/bin/minicdp ask queries/research_question.json
.venv/bin/minicdp serve      # HTTP API, interactive docs at http://127.0.0.1:8000/docs
```

`minicdp verify query.json --data DIR` answers any new question and double-checks it. It is for
the data owner, who already holds the raw files: it shows a count of 10 or more even when a
researcher would be refused it, and says so. Counts under 10 are never shown.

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
| `GET /counts/diagnoses`, `/drugs`, `/labs` | A catalogue, counts rounded down to a multiple of 10. Only numeric tests are listed: text results cannot be queried by value |

Nothing returns a row, and there is no free-form SQL.

## Break it

```sh
.venv/bin/python demo/break_it.py --data DIR     # 13 bad rows, 5 hostile queries, 3 control checks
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
| Remove names of tests, diagnoses and drug ingredients used for fewer than 10 patients | The code stays; no count of 10 or more changes | 773 |
| Keep two patients who share an SSN separate | Different names and birth dates (7 pairs) | 14 |
| Blank `STOP`, `ENCOUNTER`, `DEATHDATE` | Meaningful (ongoing, no visit, alive), so kept | — |
| Timestamps → calendar date as written | One date format | 1,851,619 |
| Drug descriptions → generic names | 164 descriptions into 97 names | 370,795 |
| Renumber days after a 90th birthday | A 100-year record span would show the age. These dates move by more than the patient's one offset, so the date-shifting bonus is only partly met | 269,004 (525 patients) |

Also enforced, with nothing to catch in the supplied data: blank, impossible, pre-birth, future or
long-after-death dates; impossible death or stop dates; unknown or blank patient; blank, non-numeric
or impossible results; unknown units; bad codes; identifiers typed into a code or value; malformed
and empty lines; missing or repeated columns. A medication row with no name takes it from rows with
the same code; one with no code is kept if its name says which drug it is. Units, ranges and
thresholds are in [`minicdp/config.py`](minicdp/config.py).

**Quoted fields that span lines** are judged by a heuristic, because two stray quotes look like a
genuine line break. If a continuation line has as many commas as a whole row, every line of the
record is rejected (`row.swallowed`). Otherwise it is read as one row and every line is flagged
(`row.multiline`). It can be wrong both ways:

- A damaged, short line swallowed by quotes is accepted into a text field; the flag is the only trace.
- A genuine value that is that comma-rich, or that breaks in the first column, is rejected.

Stray quotes in different columns stop the run. A rejected patient row takes that patient's records
with it. `verify` uses the same rule, so `MATCH` cannot reveal these mistakes: check the
`row.multiline` entries on a new folder. The supplied files have no quoted fields.

Dates are stored as `YYYY-MM-DD`, using the calendar date as written. Drugs are stored as generic
ingredient names. Each lab test has one unit.

## Code map

| File | Job |
|---|---|
| `language.py`, `ask.html` | Plain English → query, and the question page |
| `config.py` | Every rule, unit, range and threshold |
| `ingest.py` | CSV → staging; every line is accounted for |
| `clean.py` | Validation and normalization (one SQL step per file) |
| `drugs.py` | Description → generic ingredients |
| `privacy.py` | Keyed IDs, date shift, identifier screening |
| `pipeline.py` | Orchestration, leak check, publishing, report |
| `query.py` | Query model, counting, disclosure control |
| `api.py`, `cli.py` | Front ends |
| `verify.py` | Independent re-derivation of an answer |
| `run.py` (project root) | The one command: install, build, answer, check |

Design, limits and AI log, on one page: [docs/DESIGN.md](docs/DESIGN.md) ([PDF](docs/DESIGN.pdf)).
Demo video (2 min): [demo/demo.mp4](demo/demo.mp4).

Data: Coherent Data Set, MITRE, CC BY 4.0. No patient data is in this repository.
