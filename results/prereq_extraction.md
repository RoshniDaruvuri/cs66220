Prerequisite extraction, 83 undergraduate CS courses offered Spring 2027 (49 with prerequisites). Answer key: OSCAR prerequisite tables.

| Method | Exact match | Course P / R | P / R incl. min grade | Multi-hop P / R | Follow-ups run (changed answer) | Calls / course | Tokens / course | Sec / course | $ / course |
|---|---|---|---|---|---|---|---|---|---|
| GT Scheduler feed (no LLM) | 100.0% | 100.0% / 100.0% | 100.0% / 100.0% | 100.0% / 100.0% | - | 0.00 | 0 | 0.00 | 0.0000 |
| gpt-4.1-mini, 2 steps (no follow-up) | 97.6% | 100.0% / 99.5% | 100.0% / 99.5% | 100.0% / 99.8% | 28.9% (0) | 2.00 | 2091 | 2.71 | 0.0010 |
| gpt-4.1-mini, 3 steps (follow-up when flagged) | 97.6% | 100.0% / 99.5% | 100.0% / 99.5% | 100.0% / 99.8% | 28.9% (0) | 2.29 | 2620 | 3.55 | 0.0014 |
| gpt-4.1-mini, 3 steps (always follow-up) | 97.6% | 100.0% / 99.5% | 100.0% / 99.5% | 100.0% / 99.8% | 100.0% (2) | 3.00 | 3547 | 4.57 | 0.0019 |

Exact match by prerequisite structure (number of courses):

| Method | flat AND / OR (16) | nested AND+OR (17) | none (34) | single course (16) |
|---|---|---|---|---|
| GT Scheduler feed (no LLM) | 100.0% | 100.0% | 100.0% | 100.0% |
| gpt-4.1-mini, 2 steps (no follow-up) | 93.8% | 94.1% | 100.0% | 100.0% |
| gpt-4.1-mini, 3 steps (follow-up when flagged) | 93.8% | 94.1% | 100.0% | 100.0% |
| gpt-4.1-mini, 3 steps (always follow-up) | 100.0% | 88.2% | 100.0% | 100.0% |

Mismatches (gpt-4.1-mini, 3 steps when flagged):
- CS 4239: predicted `(CS 3235 (min C) AND CS 4235 (min C)) OR CS 4725 (min C) OR MGT 4058 (min C)`; OSCAR `CS 3235 (min C) OR CS 4235 (min C) OR CS 4725 (min C) OR MGT 4058 (min C)`
- CS 4641: predicted `(CS 1332 (min C) OR ISYE 3133 (min C)) AND (MATH 1551 (min D) OR MATH 1X51 (min T)) AND (MATH 1553 (min D) OR MATH 1554 (min D) OR MATH 1X53 (min T) OR MATH 1X54 (min T))`; OSCAR `(CS 1332 (min C) OR ISYE 3133 (min C)) AND (MATH 1551 (min D) OR MATH 1X51 (min T)) AND (MATH 1553 (min D) OR MATH 1554 (min D) OR MATH 1564 (min D) OR MATH 1X53 (min T) OR MATH 1X54 (min T))`
