# Design and limits

Mini Clinical Data Platform · Dumroo Hackathon 2026, Problem 3 · Gagan

## Design

```
four CSVs → staging → clean + audit → screen → stand-in IDs + date shift → leak check → DuckDB
question (web page, terminal, API) → query → count → disclosure guard → number or refusal
```

- **No silent drops.** Every line is kept or logged with a reason, or the run stops. Raw data is never
  written to the output folder.
- **Unit labels are checked, not trusted.** Total protein and globulin carry each other's labels, so
  converting by label would corrupt 25,546 values.
- **Privacy.** Patient and encounter IDs become keyed stand-ins (HMAC-SHA256); names, addresses and
  government numbers are removed rather than replaced. Ages come from true dates, then each patient's
  dates shift by one offset.
- **Several queries together.** Released answers split patients into cells, and a new answer is refused
  if any cell would fall under 10. This holds for any number of queries ([privacy](PRIVACY.md)).
- **Plain English.** A small local model proposes a query; code looks up names and needs every word
  accounted for. The model gets the question and a schema, not patient rows or counts. Whatever is
  typed goes to the configured host, this machine by default.
- **Own feature: double programming,** borrowed from clinical trials. Separate code reads the raw files
  and must reach the same number (**66**), sharing only the query format, unit ranges and brand names.

## Limits

| Limit | Detail |
|---|---|
| Date-shift bonus only partly met | Days after a 90th birthday are also renumbered (525 patients, 269,004 rows), so record spans cannot reveal ages over 89 |
| The guard over-refuses | In random orders of 15 large queries after the research question, the 2nd was answered 80% of the time, the 3rd 40%, the 4th 20%. Checking pairs only refuses none of them but misses four-query attacks |
| Pseudonymised, not anonymous | City and ZIP inside free text are not searched; 7 very old patients can still read as 92–93; query history resets on rebuild |
| Drug names | Taken from text and a brand table, not RxNorm; rare ones are removed (415 medication rows) |
| Multi-line fields | Judged by comma count: a short damaged line swallowed by stray quotes is accepted and flagged, a comma-rich real value is rejected, stray quotes in different columns stop the run |
| Questions | Diagnoses, drugs, lab thresholds and age at first dose joined by "and"; no text results; the model can misread |

## Left out, and why

| Left out | Why |
|---|---|
| Hosting, login, rate limits | It runs on one machine and the data stays there |
| Hosted model APIs | Questions should not leave the machine |
| Differential privacy | Counts would no longer be exact |
| Other statistics | The brief asks for counts |
| RxNorm lookup | Needs an outside vocabulary |
