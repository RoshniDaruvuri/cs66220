# Course search evaluation

Finds courses by topic among 1235 undergraduate courses in the Spring 2027 feed. The relevant courses for each query were chosen by an AI (Claude) from the catalog text before any search was run on it; no person has checked them. Scores therefore compare the searches; they are not exact quality figures.

## New queries (held-out set 2)

13 queries written by gpt-4.1-mini, first run after the search was tuned. Small later fixes left these scores unchanged. **This is the fairest estimate.** Best possible precision@5: 0.88, because some queries have fewer than 5 relevant courses.

| | Old keyword search | BM25 without the alias table | BM25 (shipped) |
|---|---|---|---|
| Precision@5 | 0.3 | 0.36 | 0.42 |
| Recall@10 | 0.204 | 0.347 | 0.424 |
| MRR | 0.5 | 0.55 | 0.67 |
| Relevant share of all results | 0.205 | 0.323 | 0.432 |
| Returned nothing when nothing fits | 0 of 3 | 3 of 3 | 3 of 3 |
| Median time (ms) | 7.4 | 0.39 | 0.41 |

## Development queries

29 queries used while building the search and its alias table, so these scores are optimistic. Best possible precision@5: 0.82.

| | Old keyword search | BM25 without the alias table | BM25 (shipped) |
|---|---|---|---|
| Precision@5 | 0.288 | 0.232 | 0.696 |
| Recall@10 | 0.331 | 0.249 | 0.808 |
| MRR | 0.468 | 0.433 | 0.98 |
| Relevant share of all results | 0.279 | 0.493 | 0.68 |
| Returned nothing when nothing fits | 2 of 4 | 4 of 4 | 4 of 4 |
| Median time (ms) | 9.5 | 0.04 | 0.18 |

## Held-out set 1

16 more queries from gpt-4.1-mini. The first run showed gaps, which were fixed, so the last column is no longer a fair test. Best possible precision@5: 1.00.

| | Old keyword search | BM25, first run | BM25 (shipped) |
|---|---|---|---|
| Precision@5 | 0.3 | 0.367 | 0.65 |
| Recall@10 | 0.249 | 0.377 | 0.572 |
| MRR | 0.521 | 0.476 | 0.875 |
| Relevant share of all results | 0.197 | 0.521 | 0.557 |
| Returned nothing when nothing fits | 1 of 4 | 4 of 4 | 4 of 4 |
| Median time (ms) | 12.79 | - | 0.49 |

## Precision@5 by kind of query (development and set 2)

| Kind | Old keyword search | BM25 (shipped) |
|---|---|---|
| topic | 0.47 | 0.62 |
| career | 0.32 | 0.80 |
| slang | 0.28 | 0.58 |
| paraphrase | 0.08 | 0.42 |

## Notes

- The alias table ("NLP" -> "natural language") matters more than BM25: without it, scores on the development queries fall below the old search, and on the new queries about half the gain is lost. A topic in everyday words that the table doesn't cover can still find nothing.
- The sets are small: one query is worth 0.10 of each score in held-out set 2.
- Embeddings would be the usual fix. They were not tested: the configured endpoint has no `text-embedding-3-small` deployment (one test call returned 404).
- Building the index takes about 31 ms, once per server start. Searching needs no network or API key.

## Weakest results: held-out set 2

- "planning to be a digital artist, which courses should I pick?": top results none; expected e.g. AECT 1000, AECT 1500, AECT 3000
- "got any courses in comp lit (comparative literature)?": top results ML 2500; expected e.g. KOR 4002, LMC 2000, LMC 3202
- "looking for bio (biology) electives.": top results EAS 4802, MSE 4335, CHBE 4530; expected e.g. BIOS 1107, BIOS 1108, BIOS 1208
- "looking for classes on the study of human behavior and mind.": top results NEUR 3003, NEUR 4300, PSYC 3012; expected e.g. CS 3790, NEUR 3003, PHIL 3790

## Weakest results: development

- "teaching machines to recognize what is in a photo": top results CS 4476, LMC 3407, LMC 2730; expected e.g. CS 4476, CS 4644, ECE 4271
- "how the brain stores what we learn": top results NEUR 4300, NEUR 3010, NEUR 3003; expected e.g. CS 3790, NEUR 3001, NEUR 4300
- "I'm hoping to become a doctor, which classes would help?": top results BMED 3100, LMC 3318, HTS 2080; expected e.g. BIOS 1107, BIOS 1108, BIOS 3753
- "video games and computer graphics": top results CS 4455, HTS 2087, LMC 4710; expected e.g. CS 2261, CS 4455, ID 4316
