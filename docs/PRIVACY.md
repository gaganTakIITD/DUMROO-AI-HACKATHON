# Privacy

## What leaves the pipeline

| Raw | In the dataset |
|---|---|
| Patient ID, encounter ID | Keyed hash (HMAC-SHA256): stable per key, not reversible without it |
| Name, SSN, licence, passport, address, birthplace, city, county, ZIP, coordinates | Dropped. The made-up patient ID is all that stands for the person |
| Birth date | Dropped. Each record carries the age on its date, 90 meaning 90+ |
| Death date | Dropped. Only "deceased: yes/no" |
| Every other date | Shifted 1–365 days into the past, the same for all of one patient's records |
| Dates after a 90th birthday | Renumbered one day apart, keeping their order, so the record span cannot show "101". The one exception to "same shift for every date", so the brief's date-shifting bonus is only partly met |
| Payer, costs, reason text | Dropped (not needed to count patients) |
| Text results and test or diagnosis names | Kept only if short, shared by 10+ patients and free of identifiers |
| Drug names | An ingredient is kept only if 10+ patients take it |
| Units | Must be a single unit-like token |

Ages are worked out from true dates **before** shifting. Shifting moves leap days, so an age
recomputed afterwards can be a year wrong on a birthday. So the research answer is the same for
every key, and there is a test for it.

IDs are recognised however they are punctuated, also when typed as a number; names and street
addresses as whole words. Everything about to be published is searched again, and one hit
publishes nothing. **What is not searched for:** city and ZIP inside free text (their columns are
dropped), people who are not in `patients.csv`, nicknames and initials. The 10-patient rule for
free text is the backstop.

## Several queries that together reveal one person

The attack: ask for overlapping groups and add or subtract the counts until one person is left.
Checking pairs of queries is not enough: with A, A+X, A+Y and A+X+Y, every pair can differ by
10 or more while `A − AX − AY + AXY = 3`.

**What is built.** The released groups cut the population into *cells*: patients that no released
answer tells apart. Anything obtained by adding and subtracting answers is made of whole cells.
So a new group is released only if every cell it creates still has at least 10 patients. That
holds for any number of queries, however they are phrased. Repeating a query is always fine.
The idea descends from *query-set overlap control* (Dobkin, Jones and Lipton, 1979), a defence
against Denning's "tracker" attacks. Also: no date filters, coarse age bands, lab thresholds to
one decimal, one identical refusal message, and a catalogue with rounded counts.

**What it costs.** Each answer cuts the cells finer, so later queries are refused more often,
and whoever asks first wins. This is a built-in query budget. It also refuses a large count if
fewer than 10 of everyone else are left over. The data owner, who holds the raw files, can
still check such a number with `minicdp verify`, which labels it as not for researchers.

**What it does not stop.**

- **Shared traits.** If all 10 people in a cell have a condition, knowing someone is in the
  cell reveals it.
- **Outside knowledge.** Someone who knows 9 of the 10 learns about the tenth.
- **Refusals as hints**, and the rounded catalogue counts give ranges.
- **Releases.** History resets on each rebuild. A real service would keep it across releases
  and log every query with who asked.

The guarantee that survives outside knowledge is differential privacy: noise in every count and
a budget per researcher. I would add it before using real patients' records (this data is synthetic). I left it out because the brief wants an
exact answer.

## Plain-English questions

By default the question goes to Ollama on the same machine, with fixed instructions and a JSON
schema. No loaded patient rows or result counts are sent, but anything typed in the question is. Code checks the returned query, and the count goes through the same guard as a JSON query, so the
model cannot widen what is released. Questions are not stored or logged. Pointing `OLLAMA_HOST` at
another machine would send questions there.

## The dataset itself

It is **pseudonymised, not anonymous**. Rows for one person are still linked, and a rare
sequence of events could be recognised. The DuckDB file should stay behind the API, not be
handed to researchers.
