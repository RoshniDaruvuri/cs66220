# Thread advice and course overviews

## 12 goals

Claude wrote the goals and expected threads before running either mode. They are made up, and no advisor has checked them.

| | keywords (no LLM) | gpt-4.1-mini | random order |
|---|---|---|---|
| Top thread is one an advisor would name first | 10 of 12 | 12 of 12 | 1.4 of 12 |
| One of those threads is in the top 3 | 12 of 12 | 12 of 12 | 4.2 of 12 |
| Top thread is a first or reasonable second choice | 10 of 12 | 12 of 12 | 2.8 of 12 |

Wrong first choice, keywords (no LLM):

- "Write firmware for wearables and smart-home gadgets": expected embedded-devices, got cybersecurity-privacy, embedded-devices, information-internetworks
- "Create health apps that older patients can actually use and trust": expected people, got systems-architecture, people, embedded-devices

gpt-4.1-mini had no wrong first choices.

Code rejected 7 item(s) from gpt-4.1-mini:

- embedded-devices: CS 4220 (not a course in this thread)
- information-internetworks: CS 4675: Fundamental issues, concepts, techniques, and technical challenges critical for designing and developing Internet systems, services and applications (quote isn't in the catalog description)
- media: CS 3751 (not a course in this thread)
- embedded-devices: CS 4220 (not a course in this thread)
- embedded-devices: CS 4220 (not a course in this thread)
- people: CS 4263 (not a course in this thread)
- artificial-intelligence: CS 4711 (not a course in this thread)

## Overviews of 10 courses

The grounding check removed 4 of 93 statements written by gpt-4.1-mini. The check works on words, so it can miss a wrong statement that uses the right words.

| Course | Kept | Removed |
|---|---|---|
| CS 1332 Data Structures and Algorithms for Applications | 9 | 0 |
| CS 2110 Computer Organization and Programming | 10 | 0 |
| CS 3220 Computer Structures: Hardware/Software Codesign of a Processor | 8 | 0 |
| CS 3630 Introduction to Perception and Robotics | 8 | 1 |
| CS 4400 Introduction to Database Systems | 11 | 0 |
| CS 4460 Introduction to Information Visualization | 6 | 0 |
| CS 4590 Principles and Applications of Computer Audio | 6 | 2 |
| CS 4650 Natural Language Understanding | 12 | 0 |
| ECE 4180 Embedded Systems Design | 9 | 1 |
| PSYC 2012 Introduction to Research Methods | 10 | 0 |

Removed:

- CS 3630, core_concepts: "robot action" (its quote isn't in the description)
- CS 4590, core_concepts: "principles of computer audio" (its quote isn't in the description)
- CS 4590, core_concepts: "technology of computer audio" (its quote isn't in the description)
- ECE 4180, work: "Unsupervised Laboratory" (mentions labs, which the description doesn't; its quote isn't in the description)

## Read by hand

Claude read all 36 pieces of thread advice and all 10 overviews. No person has checked them. Problems the code did not catch:

- The Embedded Devices advice for the NVIDIA goal says the thread teaches "real-time systems". No course listed in that thread mentions them; CS 4220, which does, is in Systems and Architecture.
- The same advice says the topics are "relevant to low-level system design at companies like NVIDIA", although the prompt says not to mention companies.
- Six pieces of advice say a goal "requires" some knowledge. That is the model's own view, not the catalog's.
- The CS 4650 overview suggests reviewing "partial derivatives". That is sensible for multivariable calculus, but it isn't in the catalog text the model was given.
- Some concepts are true but not useful, such as "other methods" and "some statistics" for PSYC 2012.

An earlier prompt did worse. Code removed 19 of 102 overview statements and rejected 36 items of thread advice, mostly course titles given as quotes and career names wrongly flagged as made-up names. Reading that version also showed that it said CS 4460 has no prerequisites when the data simply doesn't include them, and that it presented alternative prerequisites as all required. Both are now handled by code or the prompt. These 10 courses were used to find those problems, so the counts above are not a test on unseen courses.

The LLM scored 12 of 12 on all three runs without tuning. Keyword mode scored 9 of 12 on its first run; a short list of everyday terms was then added after it missed the NVIDIA goal, so its 10 of 12 is not a clean test. The goals are easy, too. Claude had read the thread descriptions before writing them, and most goals name a topic that one thread is about.
