# Design and limits

Mini Clinical Data Platform · Dumroo Hackathon 2026, Problem 3 · Gagan

## Design

four CSVs → clean and audit → de-identify → leak check → DuckDB → question → privacy guard → count or refusal

- **No silent drops.** Every line is kept or logged with a reason, or the run stops.
- **Main lab tests are checked against plausible ranges, not just unit labels.** Total protein and globulin carry each other's labels (25,546 values).
- **Privacy.** Patient and encounter IDs become keyed stand-ins; names, addresses and government numbers are removed; sex, race and ethnicity are kept but cannot be queried. Each patient's dates shift by one offset, except after age 90.
- **Several queries together.** Released answers split patients into cells, and a new answer is refused if any cell would hold fewer than 10. Comparing queries only in pairs is not enough (docs/PRIVACY.md).
- **Plain English (optional).** A model proposes a query; code looks up names and refuses questions with words or numbers it cannot account for, though a reading can still be wrong. It runs on this machine by default; a changed host receives the typed question. Loaded patient rows and result counts are not separately sent.
- **Own feature.** Double programming, from clinical trials: separate code reads the raw files and its count is compared with the pipeline's (both **66**).

## Limits

- **Date-shift bonus only partly met:** dates after a 90th birthday are also renumbered (525 patients, 269,004 rows).
- **Most identifiers are deleted, not replaced:** only patient and encounter IDs get stand-ins, though the brief says to replace names, addresses and all ID numbers.
- **The guard over-refuses:** in a test starting with the research question, the next large query was answered in 95% of 20 random orders, the one after in 20%, then 15%. History resets on rebuild.
- **Pseudonymised, not anonymous:** text screening matches the names, IDs and street addresses in patients.csv, not birth dates, places or ZIP codes typed into notes; 7 very old patients can be inferred as 92–93.
- **Heuristics:** multi-line fields are judged by comma count and can be misread; drug names come from text, not RxNorm.
- Questions cover diagnoses, drugs, lab thresholds and age at first dose, joined by "and". One machine, no login.

## Left out, and why

Hosting and hosted model APIs (the default setup runs on one machine; loaded rows and counts are not separately sent to the model), differential privacy (counts would not be exact), other statistics (the brief asks for counts), RxNorm lookup (needs an outside vocabulary).

## AI log

Claude Code and GPT were used to help develop and review the project.

**Got wrong, for example.** Plain English read "started metformin by age 50" as "50 or over". It is now refused.

**Author's choices:** no online deployment or hosted model; plain English through a local model alongside JSON; a web page, not only a terminal; read valid multi-line fields instead of rejecting them.

**Rejected, for example.** Converting lab values by their unit labels: total protein and globulin carry each other's labels, so values are checked against plausible ranges.
