# Privacy

## What happens to each field

| Raw | In the dataset |
|---|---|
| Patient ID, encounter ID | Keyed hash (HMAC-SHA256): stable for one key, not reversible without it |
| Name, SSN, licence, passport, address, birthplace, city, county, ZIP, coordinates | Removed. The stand-in patient ID is all that stands for the person |
| Birth date | Removed. Each record carries the age on its date, with 90 meaning 90 or over |
| Death date | Removed. Only "deceased: yes or no" |
| Every other date | Shifted 1 to 365 days into the past, the same for all of one patient's records |
| Dates after a 90th birthday | Also renumbered one day apart, in order. This limits, but does not remove, what a record's span shows about age: for seven patients in the supplied data an age of 92 or 93 can still be inferred. It is the one exception to the single shift |
| Payer, costs, reason text | Removed; not needed to count patients |
| Text results, test and diagnosis names | Kept only if short, shared by 10 or more patients and passing the identifier screening below |
| Drug names | An ingredient is kept only if 10 or more patients take it |
| Units | Must be a single unit-like token |

Ages are worked out from true dates **before** shifting. Shifting moves leap days, so an age
recomputed afterwards can be a year wrong on a birthday. The research answer is the same for every
key, and a test checks it.

Screening looks for values known from `patients.csv`: ID numbers, however punctuated and also when typed
as a number, and names and street addresses as whole words. All released text is searched again for
them, and one hit publishes nothing. It is screening, not a guarantee that text identifies no one.

Not searched for when typed into a result or note: birth and death dates, birthplace, city, county,
ZIP and coordinates. Their own columns are removed. Also not recognised: people who are not in
`patients.csv`, nicknames and initials. The 10-patient rule for free text is the backstop.

## Several queries that together reveal one person

**The attack.** Ask for overlapping groups, then add or subtract the counts until one person is left.
Comparing pairs of queries is not enough: with A, A+X, A+Y and A+X+Y every pair can differ by 10 or
more while `A − AX − AY + AXY = 3`.

**The guard.** Released groups cut the population into *cells*: patients that no released answer tells
apart. Anything obtained by adding and subtracting answers is made of whole cells. So a new group is
released only if every cell it creates still holds at least 10 patients. This holds for any number of
queries, however they are phrased, within one build, and repeating a query is always allowed. The idea descends from
*query-set overlap control* (Dobkin, Jones and Lipton, 1979), a defence against Denning's "tracker"
attacks.

Supporting limits: no date filters, coarse age bands, lab thresholds to one decimal, one identical
refusal message, and a catalogue with rounded counts.

**The cost.** Each answer cuts the cells finer, so later queries are refused more often and whoever
asks first is served first. It bites quickly: after the research question and a couple of large
queries, most others are refused (`evals/refusal_rate.py`). A large count is also refused if fewer than 10 other patients would be
left over. The data owner, who holds the raw files, can still check such a number with
`minicdp verify`, which labels it as not for researchers.

**What it does not stop.**

- If all 10 people in a cell share a condition, knowing someone is in the cell reveals it.
- Someone who knows 9 of the 10 learns about the tenth.
- Refusals and rounded catalogue counts still give hints.
- The history resets on each rebuild. A service would keep it and record who asked.
- The history is locked within one process only, so the guard assumes one running process.

Differential privacy (noise in every count and a budget per researcher) gives a guarantee that does
not depend on what an attacker already knows, and is worth considering before using real records. It
is not used here because the task asks for exact counts.

## Plain-English questions

The question goes to Ollama, on this machine unless `OLLAMA_HOST` says otherwise, with fixed
instructions and a reply schema. Loaded patient rows and result counts are not separately sent; anything typed
in the question is. The returned query is checked by code and counted through the same guard as a JSON query,
so the model cannot widen what is released. The application does not store or log questions.

## The dataset

It is **pseudonymised, not anonymous**. Rows for one person stay linked, and a rare sequence of events
could be recognised. The DuckDB file belongs behind the API, not in researchers' hands.
