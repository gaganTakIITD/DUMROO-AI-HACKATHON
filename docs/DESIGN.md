# Design, limits and AI log

## Design

```
4 CSVs → staging (memory) → clean + audit → screen text → new IDs, shifted dates → leak check → DuckDB
web page / terminal → JSON query, or plain English → local model → code checks → disclosure guard → count
```

- **Raw data never reaches the output folder**: the database is built from de-identified tables only.
- **Nothing disappears quietly**: each file's lines are all kept or logged with a reason, or the run stops.
- **One made-up patient ID replaces all identity fields.** Names, addresses and ID numbers are dropped
  rather than swapped for invented ones. DuckDB and plain SQL; units and ranges in one file; about 25 s.

## Beyond the brief

- **Double programming** (`minicdp verify`), borrowed from clinical trials: a second implementation
  reads the raw CSVs, shares only the written specification, and must get the same number.
- **Plain English, answered locally**: a 4B model in Ollama proposes a query and never sees data.
  Code looks up names, takes comparisons from the question, and needs **every word** accounted for.
- **Differencing control that is built, not only described** ([privacy](PRIVACY.md)).
- Date shifting: one offset per patient, ages computed first, so the answer holds. One exception:
  days after a 90th birthday are renumbered (525 patients, counted in the report).

## Limits

- **The differencing rule is strict.** Of 15 large queries asked in random order after the research
  question, 80% were still answered second, 40% third, 20% fourth. A pairwise rule refused none but
  misses four-query attacks.
- Drug names come from description text and a brand table, not RxNorm; unusual combinations are missed.
  Two swapped units are repaired by rules written for those tests.
- Pseudonymised, not anonymous. Screening knows the names, IDs and street addresses in `patients.csv`,
  not a city or ZIP inside free text, nor anyone else. 7 very old patients can still read as 92–93.
- Text results (such as smoking status) cannot be queried by value. The model can misread a question.
- One machine, no login. Windows Smart App Control can block DuckDB (see README).

## Left out, and why

Cloud hosting and hosted model APIs (everything stays on one machine), login and rate limits,
differential privacy (answers stop being exact), statistics other than counts, RxNorm lookup.

## AI log

**Used for:** Claude Code (Anthropic) profiled the data and wrote the code, tests and documents;
separate AI agents attacked and audited it. At run time `qwen3` 4B (local) only reads questions.

| What AI got wrong | Found by | Fix |
|---|---|---|
| First differencing rule refused the research question | Real data | Release history |
| Comparing pairs only: four queries exposed 3 people | Review | Stricter cell rule (see limits) |
| Stray quotes and mixed line endings lost rows silently, twice | Attack script, audit | Lines checked against the file; multi-line rows rejected |
| `O'Brien`, dashless SSNs and notes got through while docs said checked | Review, audit | Stricter matching; claims narrowed |
| `Metformin HCl`, brand packs, blank drug names gave wrong or unmatched counts | Review, audit | Suffixes; shared brand list; name from code |
| Odd input crashed the run or API, or a refusal looked like failure | Review, audit | Fixed with tests |
| Report hid rules that matched nothing; a 1-character key was accepted | Audit | Fixed with tests |
| Plain English dropped "children", "after", "more than once" | Test questions, audit | Refuse what is not understood |
| Pinned versions had no Python 3.15 build; Windows line endings broke WSL | Author's run | Pins removed; `.gitattributes`; `run.py` |

**Author's decisions:** keep everything local (no hosted model API, no deployment); offer plain
English and JSON queries from a web page.

**Rejected:** converting units by label (corrupts 12,773 values); recomputing age from shifted
dates; hard-coding metformin's code; free-form SQL.

**Data:** the SharePoint link was blocked where the code was written, so development used MITRE's
public copy (all four row counts match). The author's local run also gave 66 from both implementations.
