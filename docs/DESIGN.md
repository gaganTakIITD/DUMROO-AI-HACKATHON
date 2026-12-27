# Design, limits and AI log

Gagan · Dumroo Hackathon 2026, Problem 3

## Design

```
4 CSVs → staging (memory) → clean + audit → screen text → new IDs, shifted dates → leak check → DuckDB
web page / terminal → JSON query, or plain English → Ollama → code checks → disclosure guard → count
```

- **Data**: every line is kept or logged with a reason, or the run stops. Total protein and globulin
  carry swapped unit labels, so values are rescaled by plausible range. The research answer is **66**, from both implementations.
- **Privacy**: patient and encounter IDs become stable keyed IDs; names, addresses and government ID
  numbers are removed, not replaced. Ages are computed first, then each patient's dates are shifted.
- **Queries**: counts only, none under 10. Released answers split patients into cells, and a new answer
  is refused if any cell would fall under 10 ([privacy](PRIVACY.md)).
- **Plain English**: Ollama is not sent loaded patient rows or result counts, but anything typed in the
  question goes to the configured host (this machine by default), with fixed instructions and a schema.
  Code resolves names and needs every word accounted for.
- **Beyond the brief**: `minicdp verify`, double programming borrowed from clinical trials. Separate
  code re-derives the answer from the raw files, sharing the query format, unit ranges and brand list.

## Limits

- **The date-shift bonus is only partly met**: dates after a 90th birthday are also renumbered (525
  patients, 269,004 rows), so record spans cannot reveal ages over 89.
- **The guard is strict**: in random orders of 15 large queries after the research question, the 2nd
  was answered 80% of the time, the 3rd 40%, the 4th 20%. Comparing only pairs refused none but misses
  four-query attacks. History resets on rebuild, and there is no login.
- **Pseudonymised, not anonymous**: city and ZIP inside free text are not screened, and 7 very old
  patients can still read as 92–93. Removing rare drug names leaves 415 medication rows unnamed.
- **Multi-line fields are judged by comma count**, a heuristic: a damaged short line swallowed by stray
  quotes is accepted (only flagged `row.multiline`), a comma-rich genuine value is rejected, and stray
  quotes in different columns stop the run.
- Drug names come from text and a brand table, not RxNorm. Plain English only ANDs diagnoses, drugs,
  lab thresholds and age at first dose, and can misread. Text results cannot be queried.

## Left out, and why

Cloud hosting, hosted model APIs, login and rate limits: it runs on one machine and data stays there.
Differential privacy: counts would stop being exact. Other statistics: the brief asks for counts.
RxNorm lookup: needs an outside vocabulary.

## AI log

**Used for:** Claude Code (Anthropic) profiled the data and wrote the code, tests and documents;
separate AI agents attacked and audited it. `qwen3` 4B reads questions at run time. An earlier
demo was a captioned replay of terminal output. The current one was recorded on an earlier local build,
edited in Skydive with waits shortened, voiced by Microsoft Clipchamp text-to-speech, then trimmed by
Claude Code (silent waits, taskbar, recorder popups).

**Directed:** keep it local (no hosted API or deployment); offer plain English and JSON on a web page.

| What AI got wrong | Found by | Fix |
|---|---|---|
| First differencing rule refused the research question | Full-data run | Release history |
| Comparing pairs only: four queries exposed 3 people | Review | Cell rule |
| Stray quotes lost rows silently; the first fix rejected valid multi-line fields | Audit, review | Lines counted; comma-count check |
| `O'Brien`, dashless SSNs and notes passed though docs said checked | Review, audit | Stricter matching; claims narrowed |
| `Metformin HCl`, brand packs and blank names gave wrong counts | Review, audit | Suffixes; shared brand list; name from code |
| Mixed line endings and odd input crashed; zero counts hidden; 1-character key accepted | Review, audit | Fixed with tests |
| Plain English dropped "children", "after", "more than once" | Test questions, audit | Refuse what is not understood |
| Pinned versions broke Python 3.15; Windows line endings broke WSL | Local run | Pins removed; `.gitattributes`; `run.py` |

**Rejected:** converting units by label, recomputing age from shifted dates, hard-coded codes, raw SQL.

**Data:** all patients are synthetic. The official link was blocked in development, so MITRE's public
copy was used (row counts match). The official ZIP's SHA-256 matches the demo's public ZIP.
