# Design, limits and AI log

## Design

```
4 CSVs → staging (memory) → clean + audit → screen text → new IDs, shifted dates → leak check → DuckDB
web page / terminal → JSON query, or plain English → local model → code checks → disclosure guard → count
```

- **Raw data never reaches the output folder**: the database is built from de-identified tables only.
- **Nothing disappears quietly**: every line is kept or listed with a reason, or the run stops.
- **Rules are data** (units, ranges, thresholds in one file). DuckDB and plain SQL, about 20 s.

## Beyond the brief

- **Double programming** (`minicdp verify`), borrowed from clinical trials: a second implementation
  reads the raw CSVs, shares only the written ranges, and must get the same number.
- **Plain English, answered locally**: a 4B model in Ollama proposes a query and never sees data.
  Code looks up names, takes comparisons from the question's words, and answers only if **every
  word** is accounted for.
- **Differencing control that is built, not only described** ([privacy](PRIVACY.md)).
- Date shifting that keeps the answer and hides ages over 89; a leak check that can veto publishing.

## Limits

- Drug names come from the description text and a small brand table, not RxNorm (`drug_names.csv`
  is for review). Two swapped units are repaired by rules written for those tests.
- Pseudonymised, not anonymous. A few very old patients can still read as 92–93 (7 of 525).
- Identifier screening only knows the people in `patients.csv`.
- Each answered query narrows what can be asked next; a large count is refused if it leaves fewer
  than 10 people outside it.
- The model can misread a question, so the reading is shown. Unusual wording gets "please reword".
- One machine, no login. "Platelet distribution width" looks like platelet counts; left as recorded.

## Left out, and why

Cloud hosting and hosted model APIs (everything stays on one machine), login and rate limits,
differential privacy (answers stop being exact), statistics other than counts, RxNorm lookup.

## AI log

**Used for:** Claude Code (Anthropic) profiled the data and wrote the code, tests and documents. A
second AI agent attacked the result. At run time `qwen3` 4B (local) only reads typed questions.

| What it got wrong | Found by | Fix |
|---|---|---|
| First differencing rule refused the research question | Real data | Release history |
| Comparing pairs only: four queries could expose 3 people | Review agent | Cell rule |
| Mixed line endings crashed the reader; a stray quote ate lines | Attack script | Account for every line |
| `O'Brien`, a dashless SSN, third-party notes got through, though docs said checked | Review agent | Stricter matching; docs fixed |
| One junk cell could stop the build or blank results | Review agent | Only real ID shapes count |
| `Metformin HCl` not read as metformin; spans showed age 101 | Review agent | Strip suffixes; renumber dates |
| Extra columns or odd files crashed or changed results | Review agent | Read by position |
| Local model read "at least one HbA1c above 5.7" as `>=` | Test questions | The words set the comparison |
| "How many **children** have asthma?" counted everyone | Fresh questions | Every word must be explained |

**Author's decisions:** keep everything local (no hosted model API, no deployment); offer plain
English and JSON as the two ways in, from a web page.

**Rejected:** converting units by label (corrupts 12,773 values); recomputing age from shifted
dates; hard-coding metformin's code; free-form SQL.

**Data:** the SharePoint link was blocked here, so the four files came from MITRE's public copy of
the Coherent Data Set. All four row counts match the brief.
