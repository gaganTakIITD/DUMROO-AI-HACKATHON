# Design, limits and AI log

## Design

```
4 CSVs → staging (memory) → clean + audit → screen text → new IDs, shifted dates → leak check → DuckDB → count-only API
```

- **Raw data never reaches the output folder.** The database is created from de-identified tables
  only, so no identifier lingers even in freed pages of the file.
- **Nothing disappears quietly.** Each line is kept, or listed in the audit log with a reason.
  If the line count does not add up, the run stops.
- **Rules are data.** Units, ranges and thresholds are in one file.
- **DuckDB and plain SQL**: one file, fast (about 20 s), and a new question is a few lines.

## Beyond the brief

- **Double programming** (`minicdp verify`). In clinical trials a second programmer re-derives
  results independently; that is where the idea came from. A second implementation reads the raw
  CSVs, shares no code with the pipeline, only the written ranges, and must get the same number.
- **Differencing control that is built, not just described** ([privacy](PRIVACY.md)).
- Date shifting that keeps the answer (ages taken first) and hides ages over 89, and a leak
  check that can veto publishing.

## Limits

- Generic names come from parsing the description plus a small brand table, not from RxNorm. An
  unknown brand *with* a strength would be taken for an ingredient. `drug_names.csv` is there to
  be read; unknown brand packs are flagged, not guessed.
- The two swapped units are repaired by a rule written for those two tests. Other mislabelled
  values are rejected, never guessed.
- Pseudonymised, not anonymous. Date shifting hides real dates, not patterns.
- A few very old patients with hundreds of visits after 90 can still read as 92–93 (7 of 525).
- Identifier screening only knows the people in `patients.csv`.
- Every answered query narrows what can be asked next, and a count that leaves fewer than 10
  people outside it is refused to researchers even when it is large.
- "Platelet distribution width" holds values that look like platelet counts. Left as recorded.
- One machine, one query history, no user accounts.

## Left out, and why

Login and rate limits (deployment concerns), differential privacy (answers stop being exact),
a web page (the API has `/docs`), incremental loading (a rebuild takes 20 s), RxNorm lookup
(needs a network service).

## AI log

**Used for:** Claude Code (Anthropic) profiled the data, designed and wrote the code, tests and
documents. A second AI agent was then told to attack the result.

**What it got wrong, and the fix:**

| Mistake | Found by | Fix |
|---|---|---|
| First anti-differencing rule refused the research question itself | Real data | Release history |
| That history compared pairs only: four queries could expose 3 people | Review agent | Cell rule |
| Mixed line endings crashed the reader; an unbalanced quote silently ate lines | Attack script | Normalize endings, account for every line |
| `O'Brien`, a dashless SSN and third-party notes got through, though the docs said identifiers were checked | Review agent | Better matching, stricter text and unit rules, docs corrected |
| One junk cell could stop the build or blank real results | Review agent | Only real ID shapes count as identifiers |
| `Metformin HCl` was not read as metformin: a wrong answer on other data | Review agent | Strip the suffixes |
| Record spans still showed ages up to 101 | Review agent | Renumber dates after 90 |
| Extra columns or odd files crashed the run or changed results | Review agent | Read columns by position; harden `verify` |

**Rejected along the way:** converting units by their label (corrupts 12,773 globulin values);
recomputing age from shifted dates; hard-coding metformin's RxNorm code; a free-SQL endpoint.

**Data note:** the SharePoint link was blocked in the build environment, so the same four files
came from MITRE's public copy of the Coherent Data Set. All four row counts match the brief.
