# Mini Clinical Data Platform

Dumroo Hackathon 2026 · Problem 3 · Healthcare

Turns four raw CSV files of synthetic patient records into one pseudonymised dataset. It answers
patient counts, and refuses counts that would single out fewer than 10 patients.

> *How many patients aged 18 or over when they started metformin, with type 2 diabetes, had at least
> one HbA1c above 5.7% after their first metformin date?*
>
> **Answer on the supplied data: 66**

[Design, limits and AI log](docs/DESIGN.pdf) (one page) · [Privacy](docs/PRIVACY.md)

## Set up and run

You need Python 3.10 or newer, Git, and the data folder. The first run creates `.venv` inside the project
and installs DuckDB, FastAPI and Uvicorn, so it needs internet access that once.

| Platform | Status |
|---|---|
| Ubuntu 22.04 and 24.04 | One-command build tested in fresh containers; tests not run there |
| Other Linux | Build and tests run on Debian-based `python` images with Python 3.10 and 3.15 |
| macOS | **Not tested.** The three libraries publish macOS packages for Intel and Apple silicon |
| Windows | Native Windows **not tested**. In WSL, use the Ubuntu steps |

**Ubuntu** (the same steps in WSL):

```sh
sudo apt update
sudo apt install -y git python3 python3-venv      # python3-venv is required
git clone https://github.com/gaganTakIITD/DUMROO-AI-HACKATHON.git
cd DUMROO-AI-HACKATHON
./run.sh "/path/to/coherent-clinical-data-csv"
```

**Other Linux:** install Git and Python 3.10 or newer, with its `venv` module, using your package manager.
Then clone and run as above.

**macOS** (not tested). Check `python3 --version`; if it is older than 3.10, install a newer one, for
example with [Homebrew](https://brew.sh):

```sh
brew install git python@3.12
git clone https://github.com/gaganTakIITD/DUMROO-AI-HACKATHON.git
cd DUMROO-AI-HACKATHON
python3.12 run.py "/path/to/coherent-clinical-data-csv"
```

**Windows** (not tested), in PowerShell with Python 3.10 or newer:

```powershell
python run.py "C:\path\to\coherent-clinical-data-csv"
```

### Your data folder

Pass the folder as the argument; quote it if the path has spaces. It must hold `patients.csv`,
`conditions.csv`, `medications.csv` and `observations.csv` with these columns (more are allowed):

| File | Columns |
|---|---|
| `patients.csv` | `Id, BIRTHDATE, DEATHDATE, SSN, DRIVERS, PASSPORT, FIRST, LAST, MAIDEN, ADDRESS, GENDER, RACE, ETHNICITY` |
| `conditions.csv`, `medications.csv` | `START, STOP, PATIENT, ENCOUNTER, CODE, DESCRIPTION` |
| `observations.csv` | `DATE, PATIENT, ENCOUNTER, CODE, DESCRIPTION, VALUE, UNITS, TYPE` |

Output goes to `out/` in the project; `--out FOLDER` after the data folder changes it. The command builds the
dataset, answers the research question, and re-derives the answer from the raw files with separate code.

Exit code: 0 success (a refused small count is a success), 1 the two answers disagree, 2 unusable
input. On Windows, read `.venv/bin/` below as `.venv\Scripts\`.

<details>
<summary>If Windows Smart App Control blocks a library</summary>

Use Python 3.13 with older releases of the two compiled libraries, or run it in WSL with `./run.sh`.

```powershell
winget install -e --id Python.Python.3.13      # then open a new PowerShell window
py -3.13 -m venv .venv313
.venv313\Scripts\pip install -e . "duckdb==1.4.3" "pydantic==2.12.5"
.venv313\Scripts\minicdp run --data DATA_DIR
```

</details>

## The brief, item by item

| Asked for | What this does | See |
|---|---|---|
| Ingestion | All four files into DuckDB. Every rejected, removed, repaired or flagged line is logged with its reason, and the run stops if a line is unaccounted for | `out/audit_log.csv` |
| Normalisation | `YYYY-MM-DD` dates, generic drug names, one unit per lab test; repeats, blanks and unknown patients handled, with a row count per rule | [Cleaning rules](#cleaning-rules) |
| Privacy | Patient and encounter IDs become keyed stand-ins; names, addresses and government numbers are removed; ages replace birth dates; text is screened for known identifiers | [Privacy](docs/PRIVACY.md) |
| Query API | Counts by diagnosis, drug or lab value; nothing under 10; combining answers is guarded | [Ask a question](#ask-a-question) |
| Bad inputs | 13 bad rows and 5 hostile queries, each with the pipeline's response | `demo/break_it.py` |
| Bonus: date shifting | One shift per patient across all four files. **Partly met:** days after a 90th birthday are also renumbered | [Design](docs/DESIGN.md) |
| Bonus: own feature | Double programming, an idea from clinical trials: a second implementation must reach the same number. Also plain-English questions through a local model | `minicdp verify` |

## Output

| File in `out/` | Contents |
|---|---|
| `clinical.duckdb` | The pseudonymised dataset |
| `audit_log.csv` | File, line, rule and reason for every affected row |
| `report.md`, `report.json` | Rows per rule (0 = checked, nothing found), rows rewritten, blank fields |
| `drug_names.csv` | Each drug description and the generic name given to it |
| `query_history.txt` | Patient groups already released |

`.secrets/pseudonym.key` is created on the first run and drives the stand-in IDs and date shifts.
Keep it to get the same IDs again, and never give it to researchers. `MINICDP_KEY` (32 or more
characters) can be used instead.

## Ask a question

```sh
.venv/bin/minicdp ask queries/research_question.json
.venv/bin/minicdp serve      # web page at http://127.0.0.1:8000, API docs at /docs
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
| `POST /ask` | The same for a plain-English question, with how it was read |
| `GET /counts/diagnoses`, `/drugs`, `/labs` | A catalogue, rounded down to a multiple of 10. Numeric tests only |

No route returns a row, and there is no free-form SQL.

`.venv/bin/minicdp verify query.json --data DATA_DIR` double-checks any query against the raw files.
It is for the data owner: it shows a count of 10 or more even when a researcher would be refused it,
and says so. Counts under 10 are never shown. An answer it shows that a researcher could also have had
is recorded in the history.

### Plain English (optional)

Needs [Ollama](https://ollama.com/download). JSON queries work without it.

```sh
ollama pull qwen3:4b-instruct-2507-q4_K_M     # 2.5 GB, once
.venv/bin/minicdp question "How many patients are taking clopidogrel?"
```

The model only proposes a query. The code looks names up in the dataset and refuses questions with
words or numbers it cannot account for, so "female", "not", "by age 50" or "all their readings" get a
refusal. It can still misread, so the answer comes with how it was read.

The model is sent the typed question, fixed instructions and a reply schema; loaded patient rows and
result counts are not separately sent. It runs on this machine by default. `OLLAMA_HOST` changes the
host, which then receives the typed question, and `MINICDP_MODEL` changes the model.

Tested with `evals/run_eval.py` on the 56 questions in `evals/`: 30 of the 32 answerable ones
answered correctly (the other two asked for a rewording), all 24 others refused, no wrong answers.
About 5 s a question on 4 CPU cores. The questions and expected readings were written during
development and the checks were tightened after seeing many of them, so new phrasing will be asked to
reword more often.

## Cleaning rules

On the supplied data all 3,539 patients, 35,874 conditions and 371,210 medications are kept, and
1,479,160 of 1,480,409 observations.

| Decision | Why | Rows |
|---|---|---:|
| Remove exact repeats | Same value in every column is the same record | 1,249 |
| Total protein `68.6 g/dL` → `6.86` | g/L values labelled g/dL | 12,773 |
| Globulin `2.7 g/L` → `2.7 g/dL` | g/dL values labelled g/L; converting by label gives 0.27 | 12,773 |
| Respell `[iU]/L`, `mL/min`, `K/uL`, `ng/dl` | Same size unit, so one spelling per test | 14,699 |
| Blank a stop that is before its start | The start date is still good | 70 |
| Keep records up to a year after death | Certificates and yearly summaries arrive late | 2,222 |
| Keep same patient, drug and start | They differ in stop or cost, so are not repeats | 17,003 |
| Keep conflicting results from one instant | Cannot tell which is right; "at least one" still works | 5,838 |
| Remove text answers shared by under 10 patients | Rare text can identify people; ECG waveforms are unique | 2,233 |
| Remove rare test, diagnosis and ingredient names | The code stays; no count of 10 or more changes | 773 |
| Keep two patients who share an SSN separate | Different names and birth dates (7 pairs) | 14 |
| Keep blank `STOP`, `ENCOUNTER`, `DEATHDATE` | They mean ongoing, no visit, alive | |
| Reduce timestamps to the date as written | One date format | 1,851,619 |
| Replace drug descriptions with generic names | 164 descriptions become 97 names | 370,795 |
| Renumber days after a 90th birthday | A 100-year record span would reveal the age | 269,004 |

Also checked, with nothing to catch in the supplied data: blank, impossible, pre-birth, future or
long-after-death dates; unknown or blank patient; blank, non-numeric or impossible results; unknown
units; bad codes; identifiers from `patients.csv` typed into a code or value; malformed and empty lines; missing or
repeated columns. A medication with no name takes it from rows with the same code, and one with no
code is kept if its name says which drug it is. Units and ranges are in
[`minicdp/config.py`](minicdp/config.py).

**Quoted fields that span lines.** Two stray quotes look like a real line break, so this is decided
by a heuristic. If a continuation line has as many commas as a whole row, the record is rejected
(`row.swallowed`); otherwise it is read as one row and flagged (`row.multiline`). It can be wrong
both ways: a short damaged line swallowed by quotes is accepted, and a real value with that many
commas, or a break in the first column, is rejected. Stray quotes in different columns stop the run.
`verify` follows the same rule, so check the `row.multiline` entries on a new folder. The supplied
files have no quoted fields.

## Tests

```sh
.venv/bin/pip install -e '.[dev]' && .venv/bin/pytest     # 154 tests on made-up data
.venv/bin/python demo/break_it.py --data DATA_DIR
./demo/demo.sh DATA_DIR                                   # build, HTTP API, attacks
.venv/bin/python evals/refusal_rate.py                    # how often large queries are refused
```

## Layout

| Module in `minicdp/` | Job |
|---|---|
| `config.py` | Every rule, unit, range and threshold |
| `db.py` | Small DuckDB helpers |
| `ingest.py` | CSV files to staging, every line accounted for |
| `clean.py`, `drugs.py` | Validation, normalisation, generic drug names |
| `privacy.py` | Keyed IDs, date shift, identifier matching |
| `screen.py` | Removes identifiers and rare text |
| `release.py` | De-identified tables, leak check, publishing |
| `report.py`, `pipeline.py` | Row accounting; the order of the steps |
| `query.py` | Counts and disclosure control |
| `language.py`, `ollama.py` | Plain English: the checks, and the local model |
| `verify.py` | The second implementation |
| `api.py`, `cli.py`, `ask.html` | Web and command-line front ends |

---

Data: Coherent Data Set, MITRE, CC BY 4.0. No patient data is in this repository.

Author: Gagan
