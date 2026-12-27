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
- **DuckDB and plain SQL**: one file, fast enough (30 s), and a new question is a few lines.

## Beyond the brief

- **Double programming** (`minicdp verify`). In clinical trials a second programmer re-derives
  results independently; that is where the idea came from. A second implementation reads the raw
  CSVs, shares no cleaning code, and must get the same number.
- **A release history against differencing**, instead of only writing about it ([privacy](PRIVACY.md)).
- Date shifting that keeps the answer by construction (ages taken first), and a leak check that can veto
  publishing.

## Limits

- Generic names come from parsing the description plus a small brand table, not from RxNorm. An
  unknown brand *with* a strength would be taken for an ingredient. `drug_names.csv` is there to
  be read; unknown brand packs are flagged, not guessed.
- The two swapped units are repaired by a rule written for those two tests. Other mislabelled
  values are rejected, never guessed.
- Pseudonymised, not anonymous. Date shifting hides real dates, not patterns.
- Differencing with three or more queries is not stopped.
- Identifier screening knows the values in `patients.csv`; it cannot recognise a stranger's name.
  The 10-patient rule for free text is the backstop.
- "Platelet distribution width" holds values that look like platelet counts. Not my call to fix.
- One machine, one query history, no user accounts.

## Left out, and why

Login and rate limits (deployment concerns), differential privacy (answers stop being exact),
a web page (the API has `/docs`), incremental loading (a rebuild takes 30 s), RxNorm lookup
(needs a network service and would send data outside).

## AI log

**Used for:** Claude Code (Anthropic) profiled the data, proposed the design, and wrote the code,
tests and these documents, under my direction.

**What it got wrong, and the fix:**

| Mistake | Found by | Fix |
|---|---|---|
| First anti-differencing rule refused the research question itself | Running on real data | Replaced with the release history, which is also stronger |
| File with mixed line endings crashed the reader | Its own attack script | Normalize endings; fixing it showed an unbalanced quote silently ate lines, so added line accounting |
| Leak check would fail on a patient surnamed "White" | Self-review | Skip fixed-list columns |
| Used a database feature needing a library that was not installed | First run | Bulk insert instead |
| Renamed `ug/L` to `ng/mL` though the test had only one unit | Reading the report | Removed the alias |

**Rejected along the way:** converting units by their label (corrupts 12,773 globulin values);
recomputing age from shifted dates; hard-coding metformin's RxNorm code; a free-SQL endpoint.

**Data note:** the SharePoint link was blocked in the build environment, so the same four files
came from MITRE's public copy of the Coherent Data Set. All four row counts match the brief.
