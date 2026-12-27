# Design, limits and AI log (Gagan)

## Design

```
4 CSVs → staging (memory) → clean + audit → screen text → new IDs, shifted dates → leak check → DuckDB
web page / terminal → JSON query, or plain English → local model → code checks → disclosure guard → count
```

- **Nothing disappears quietly**: every line is kept or logged with a reason, or the run stops. The
  database is built from de-identified tables only.
- **Patient and encounter IDs become stable made-up keys**; names, addresses and government ID numbers
  are dropped, not swapped for invented ones. DuckDB and plain SQL, about 25 s.

## Beyond the brief

- **Double programming** (`minicdp verify`), borrowed from clinical trials: separate code reads the raw
  CSVs and must get the same number. It shares the query format, unit ranges and brand-name list.
- **Plain English, locally**: a 4B model in Ollama proposes a query and never sees data; code looks up
  names and needs **every word** accounted for. Differencing control is built ([privacy](PRIVACY.md)).

## Limits

- **The date-shifting bonus is only partly met**: days after a 90th birthday are also renumbered (525
  patients, 269,004 rows) so record spans do not reveal ages over 89. The research answer is unchanged.
- **The differencing rule is strict**: of 15 large queries in random order after the research question,
  80% were still answered second, 40% third, 20% fourth. Pairwise refused none but misses 4-query attacks.
- Pseudonymised, not anonymous. Screening knows names, IDs and street addresses from `patients.csv`, not
  city or ZIP in free text. 7 very old patients can still read as 92–93.
- Drug names come from description text and a brand table, not RxNorm. Plain English only ANDs
  diagnoses, drugs, lab thresholds and age at first dose, and can misread. Text results are not queryable.
- Multi-line fields are judged by comma count, a heuristic: a damaged short line swallowed by stray
  quotes is accepted (only flagged `row.multiline`), a comma-rich genuine value is rejected, and stray
  quotes in different columns stop the run.

## Left out, and why

Cloud hosting, hosted model APIs, login and rate limits: it runs on one machine and data stays there.
Differential privacy: answers stop being exact. Other statistics: the brief asks for counts. RxNorm
lookup: needs an outside vocabulary.

## AI log

**Used for:** Claude Code (Anthropic) profiled the data and wrote the code, tests and documents;
separate AI agents attacked and audited it. At run time `qwen3` 4B (local) only reads questions.
The committed `demo/demo.mp4` is a captioned replay of actual terminal output, made by Claude Code.
Gagan later recorded and edited a demo with Skydive, narrated by Microsoft Clipchamp text-to-speech.

| What AI got wrong | Found by | Fix |
|---|---|---|
| First differencing rule refused the research question | Full-data run | Release history |
| Comparing pairs only: four queries exposed 3 people | Review | Stricter cell rule (see limits) |
| Stray quotes lost rows silently; the first fix rejected valid multi-line fields | Audit, review | Lines counted; comma-count check (see limits) |
| `O'Brien`, dashless SSNs and notes got through while docs said checked | Review, audit | Stricter matching; claims narrowed |
| `Metformin HCl`, brand packs, blank drug names gave wrong or unmatched counts | Review, audit | Suffixes; shared brand list; name from code |
| Mixed line endings and odd input crashed things; report hid zero counts; a 1-character key passed | Review, audit | Fixed with tests |
| Plain English dropped "children", "after", "more than once" | Test questions, audit | Refuse what is not understood |
| Pinned versions had no Python 3.15 build; Windows line endings broke WSL | Gagan's run | Pins removed; `.gitattributes`; `run.py` |

**Gagan's decisions:** keep everything local (no hosted model API, no deployment); offer plain
English and JSON queries from a web page.

**Rejected:** converting units by label; recomputing age from shifted dates; hard-coding metformin's
code; free-form SQL.

**Data:** all patients are synthetic. The official link was blocked where the code was written, so
development used MITRE's public copy (row counts match). Gagan reports that the official ZIP has
the same SHA-256 as the public ZIP used for the demo, and that a local run gave 66 both ways.
