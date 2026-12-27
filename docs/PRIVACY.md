# Privacy

## What leaves the pipeline

| Raw | In the dataset |
|---|---|
| Patient ID, encounter ID | Keyed hash (HMAC-SHA256): stable per key, not reversible without it |
| Name, SSN, licence, passport, address, birthplace, city, county, ZIP, coordinates | Dropped. The made-up patient ID is all that stands for the person |
| Birth date | Dropped. Each record carries the age on its date, 90 meaning 90+ |
| Death date | Dropped. Only "deceased: yes/no" |
| Every other date | Shifted 1–365 days into the past, the same for all of one patient's records |
| Payer, costs, reason text | Dropped (not needed to count patients) |
| Free text | Kept only if at least 10 patients share it and it holds no identifier |

Ages are worked out from true dates **before** shifting. Shifting moves leap days, so an age
recomputed afterwards can be a year wrong on a birthday. So the research answer is the same for
every key, and there is a test for it.

Before publishing, every text value in the output is searched for the raw names, IDs and
addresses. One hit and nothing is published.

## Several queries that together reveal one person

The attack: ask for a group, ask for the same group minus one trait, and subtract.

**What is built.** The platform remembers which patient sets it has released. A new set that
differs from any of them by 1–9 patients (in either direction) is refused. Repeating a released
query is fine, and the whole population counts as released from the start. This covers any pair
of queries, however they are phrased: `> 5.7` against `> 5.8`, or with and without a drug.
The idea is *query-set overlap control* (Dobkin, Jones and Lipton, 1979), a defence against
Denning's "tracker" attacks. Also: no date filters, coarse age bands, lab thresholds to one
decimal, one identical refusal message, and a rounded-down catalogue.

**What it does not stop.**

- **Three or more queries.** A + B − C can isolate a person even when every pair differs by 10
  or more. Checking all combinations exactly is intractable. I would add noise to every count
  (differential privacy) with a budget per researcher, the only guarantee that holds against any
  number of queries and outside knowledge. I left it out because it makes the answer inexact.
- **Refusals as hints.** A refusal says "small, or close to something released".
- **Order.** Whoever asks first gets the answer. A curious user could block a colleague's query.
- **Releases.** History resets on each rebuild. Two builds of changing data could be compared,
  so a real service would keep history across releases and log every query with who asked.

## The dataset itself

It is **pseudonymised, not anonymous**. Rows for one person are still linked, and a rare
sequence of events could be recognised. The DuckDB file should stay behind the API, not be
handed to researchers.
