# BuzzPlan

LLM-assisted course planning for Georgia Tech (Spring 2027 prototype). Code decides what is valid; the LLM only explains results and chooses among courses the code has already checked.

- **Schedule builder:** pick courses, swap sections and get up to 5 ranked, conflict-free schedules that honor your earliest/latest times, a free weekday and travel buffers. Save schedules locally or export them as time-zone-aware `.ics`.
- **Check mode:** verify a plan's prerequisites, availability, time conflicts and credit limit, with a plain-language summary.
- **DegreeWorks import:** load an audit (PDF or copied text) and plan next term from its "Still needed" requirements.
- **Interest-based combos:** get themed course combos that match your goals and favorite subjects.
- **Plan to the finish:** up to 3 semester-by-semester routes through your remaining requirements, with tradeoffs and how likely each course is to be offered.
- **Threads and course overviews:** see which CS threads fit your goals, and read a plain-English overview of any course.
- **Chat:** ask for changes ("swap the 8am class", "keep Fridays free") or explanations ("why is CS 3600 in my plan?").
- **Live OSCAR checks:** replace planned courses that aren't offered, and show open seats and waitlists.
- **Prerequisite extraction:** an LLM pipeline, evaluated against OSCAR's official prerequisite tables.

**Contents:** [Quick start](#quick-start) · [Walkthrough](#a-two-minute-walkthrough) · [Troubleshooting](#troubleshooting) · [Limits and privacy](#limits-and-privacy) · [How it works](#how-it-works) · [Extraction pipeline](#prerequisite-extraction-pipeline) · [Evaluation](#evaluation) · [Project layout](#project-layout)

## Quick start

You need **Python 3.9 or newer** (tested on 3.9 and 3.13) and internet on the first run to install dependencies. From the project folder:

```bash
./run.sh          # macOS / Linux
run.bat           # Windows (Command Prompt or double-click)
```

The first run creates a virtual environment in `.venv/` and installs `requirements.txt` (about a minute). It then starts the server at **http://127.0.0.1:8000** and opens it in your browser. Press **Ctrl+C** in the terminal to stop it.

The Spring 2027 timetable, catalog and OSCAR prerequisite data are bundled under `data/raw/`. After setup, only the live OSCAR checks and the optional LLM features need internet.

### Launcher options
On Windows, replace `./run.sh` with `run.bat`.

| Command | What it does |
|---|---|
| `./run.sh` | Start the web app and open it in the browser |
| `./run.sh --port 8080` | Use another port |
| `./run.sh --no-oscar` | Skip live OSCAR checks |
| `./run.sh --no-llm` | Never call the LLM, even if a key is set |
| `./run.sh --no-browser` | Start the server without opening a browser (macOS / Linux only) |
| `./run.sh test` | Run the test suite (234 tests, no network or API key needed) |
| `./run.sh check ...` | Check one plan in the terminal ([example](#check-mode)) |
| `./run.sh audit path/to/audit.pdf` | Parse a DegreeWorks audit in the terminal |
| `./run.sh serve --help` | List every server option |

Any other `python -m buzzplan` command works the same way.

### OpenAI key (optional)
Without a key every app feature still works: plan summaries are rule-based, and combos come from a keyword match. Only the [extraction pipeline](#prerequisite-extraction-pipeline) requires a model. To turn the LLM on, create a file named `.env` in the project folder (it is git-ignored):

```
OPENAI_API_KEY=sk-...
BUZZPLAN_OPENAI_MODEL=gpt-4.1-mini   # optional; this is the default
```

The key stays on the local server and is never sent to the browser. For Azure OpenAI or another OpenAI-compatible endpoint, also set `OPENAI_BASE_URL`. On Azure that is `https://<resource>.services.ai.azure.com/openai/v1`, and the model is your deployment name.

### Manual setup (without the launcher)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip install -r requirements.txt
.venv/bin/python -m buzzplan serve --open        # Windows: .venv\Scripts\python -m buzzplan serve --open
```

The schedule builder alone also runs as a static site with no Python packages: run `python3 -m http.server 8080 --directory dist`, then open http://localhost:8080. Everything else needs the BuzzPlan server.

## A two-minute walkthrough
1. **Schedule builder:** add a few courses and click **Find my best schedules**. The default sections are fictional demo data; to use the real timetable, click **Load Spring 2027 timetable** under **Data & sources**.
2. Click **Check my plan** to verify prerequisites, availability, time conflicts and the credit limit.
3. **Degree progress → Import audit:** paste the contents of [`data/samples/fictional_bscs_audit.txt`](data/samples/fictional_bscs_audit.txt) (a fictional BS CS audit with 8 "Still needed" rules), or drop a DegreeWorks PDF saved with *Save as PDF*. Review and save it, and BuzzPlan plans next term automatically.
4. On **Degree progress → What you're aiming for**, set your graduation term and workload, pick goals and subjects you enjoy, and save them. Planning next term then offers themed course combos alongside "Fastest degree progress".
5. On **Degree progress**, click **Plan to the finish** to see routes to your graduation term, and **Compare threads** to match a goal to official CS threads. Click a course on your schedule, then **About this course**, for an overview.
6. Click **Ask BuzzPlan** and try "swap my earliest class" or "why is CS 3510 in my plan?".
7. Click **Explore completion & threads** to see prerequisite status and AI & Cybersecurity and Privacy thread progress.

## Troubleshooting
- **`permission denied` on macOS or Linux:** run `bash run.sh`, or make the script executable once with `chmod +x run.sh`.
- **"Can't start BuzzPlan on 127.0.0.1:8000 (Address already in use)":** another program is using the port. Run `./run.sh --port 8001`.
- **"BuzzPlan needs Python 3.9 or newer":** install a newer Python, or on macOS / Linux point the launcher at one: `PYTHON=/path/to/python3 ./run.sh`.
- **Planned courses say OSCAR couldn't be reached:** the plan falls back to the bundled timetable. Check your connection, or run with `--no-oscar`.
- **Start over:** delete the `.venv/` folder and run the launcher again. Your saved plans live in the browser's local storage, not in the project folder.

## Limits and privacy

**BuzzPlan is not an official degree audit.** Confirm sections, restrictions and seats in OSCAR before registering, and degree progress with DegreeWorks and an advisor.

- **Not checked:** major/level/class restrictions, corequisites, exam conflicts, holidays and shared-credit rules.
- **Timetable source:** the default sections are illustrative. The real timetable is the [GT Scheduler feed](https://gt-scheduler.github.io/crawler-v2/202702.json), a periodic scrape of OSCAR, so the app shows its scrape date.
- **Supported sections:** only Atlanta, fully timed weekday, fixed-credit sections. Labs and recitations are planned with their lecture, paired by section letter (`A` with `A01`), which is how OSCAR links them. Lectures whose labs can't be matched that way, such as PHYS 2211, are left out.
- **Schedule search:** at most 50,000 nodes. Results are ranked heuristic matches, not guaranteed optimal schedules.
- **Calendar export:** uses America/New_York. The date range you enter applies to all events, with no holiday or exam exclusions.
- **Course Critique:** linked for your own research; historical grades and ratings are not ingested.

**Where your data goes**
- Plans live in browser localStorage (`buzzplan-v1`). Clearing browser storage removes them.
- **Check my plan**, audit import, planning and chat send your plan, completed-course codes and blocked times to the local server. It forwards a compact, non-identifying summary to OpenAI only when an API key is configured. Grades and identifying audit data are never sent to the model when it builds combos.
- With an API key, **Compare threads** sends your goal and interests to OpenAI, and course overviews send only public catalog text.
- With an API key, chat sends your messages, plan, completed course codes and interests to OpenAI. It never sends grades or identifying audit data, unless you type them. Conversations are not saved.
- BuzzPlan never logs into or scrapes DegreeWorks. You import your own audit, the local server parses it, and nothing is stored there. Your name, ID and GPA and staff names are never returned or saved.
- Fonts may be fetched from Google Fonts.

## How it works

### Check mode
**Check my plan** calls `POST /api/check`. Code decides validity by checking:
- prerequisites against your completed-course checklist and in-progress courses
- Spring 2027 Atlanta availability
- a conflict-free section combination (lecture plus linked lab/recitation) that avoids your blocked times
- the credit limit

The LLM only writes the summary from those facts. Check mode does not look at seats. The same check runs in the terminal:

```bash
./run.sh check "CS 3510" CS2200 --completed CS1331 CS1332=B CS2050=C CS2110=D --block F --credit-limit 15
```

By default prerequisites come from GT Scheduler's trees. Pass `--prereqs data/extractions/<method>.jsonl` (or the reference file) to `check` or `serve` to use any extraction method's output instead.

### DegreeWorks audit import
On **Degree progress → Import audit**, drop the PDF from DegreeWorks' *Save as PDF*, or select all on the audit page and paste it. The server parses it deterministically (`POST /api/audit`, PDF bytes or `{"text": ...}`), and you review the result before it is saved in the browser:
- **Completed** courses with grades are added to the completed-course checklist. Existing entries are kept, because a BS/MS student's undergrad courses aren't on the MS audit.
- **Taking now** (earliest `IP` term) counts toward prerequisites in Check mode, and each course that relies on one says so. **Registered** courses (later `IP` terms) are tagged in the planner.
- **Still needed** rules such as `1 Class in CS 7641 or CSE 6740` or `6 Credits in CS 4@` become requirement cards, and course cards show "Still needed: <requirement>". Rules with `and`/`except` clauses are shown verbatim and flagged for review instead of guessed.
- **Advisor notes** are shown verbatim, and a requirement whose options also appear in a note is flagged. Fall Through courses are flagged as not counting.

In the terminal, `./run.sh audit path/to/audit.pdf --full` prints every parsed field. `*audit*.pdf` and `data/private/` are git-ignored, so personal audits stay out of the repo.

### Planning next term
Saving an audit plans the next term automatically. The same flow is on **Plan from my DegreeWorks audit** in the planner and **Plan next semester** on Degree progress. The browser loads the Spring 2027 timetable, and `POST /api/suggest` ([suggest.py](buzzplan/suggest.py)) picks courses deterministically:
1. Courses already registered for the term are kept, even outside preferred hours. The planner widens its hours to fit them and says so.
2. "Still needed" rules are filled with courses that are offered, schedulable in the calendar, not completed, in progress or registered, not ruled out by an advisor note ("cannot take…"), and whose prerequisites are met by completed plus in-progress courses.
3. Specific rules come before broad electives (`CS 4@`). Within a rule, courses that unlock other still-needed courses come first, then lower numbers. Rules get one course per pass until the credit target is reached (default 15, adjustable in the summary).
4. A course is only added if a conflict-free section combination still fits the blocked times.

The planner then ranks its usual 5 schedule options. A summary lists what each course fills and why every other rule wasn't planned this term: credit target, prerequisites, not offered, no section at a time the student is free, or an advisor note.

### Course combos from interests
On **Degree progress → What you're aiming for** (or **Add interests** in the plan summary), students pick career goals and subjects and can add a free-text note. Planning then calls `POST /api/recommend` ([interests.py](buzzplan/interests.py)), which takes the `/api/suggest` body plus `{"interests": {"goals", "subjects", "notes"}}`:
1. **Code decides eligibility.** `PlanBuilder` lists the courses eligible for each remaining requirement, using the same rules as above.
2. **The LLM only chooses.** It sees that menu (public titles and descriptions, at most 12 per requirement, best interest matches first), the interests and the credit target. It returns up to 3 themed combos through a strict JSON schema, with a reason per course.
3. **Code re-checks every pick.** Each course must fill an open requirement, keep a conflict-free schedule and stay within the credit limit. Rejected courses are listed under "Suggested but removed", and the combo is topped up to the credit target.
4. **Without an API key**, or if the call fails, a keyword match over titles and descriptions builds a "Closest to your interests" combo instead.

"Fastest degree progress" is always offered, and identical combos are merged. Choosing a combo loads it into the planner.

### Chat
**Ask BuzzPlan** calls `POST /api/chat` ([chat.py](buzzplan/chat.py)). The LLM proposes; code decides:
1. **Code gathers the facts:** the current schedule, remaining requirements with the courses the student is eligible for, every course the message names, and catalog courses on its topic, with section times, past offerings and whether each fits the week. Topic search ([retrieval.py](buzzplan/retrieval.py)) is BM25 ranking over catalog titles and descriptions, plus a table of common terms ("NLP" → "natural language"). It uses no embeddings. Replies list the catalog courses they drew on.
2. **The LLM returns a reply and typed actions** through a strict JSON schema: move, add, remove or replace a course, change preferences, or re-plan the semester.
3. **The server vets each action.** Courses that aren't offered, have unmet prerequisites, or are ruled out by an advisor note are refused with the reason. Course codes in the reply that aren't in the facts are flagged.
4. **The browser applies what's left with the normal scheduler** ([chat.js](dist/chat.js)), keeping other classes where they are when it can. The result line (✓ or ✗) is written by code, so the LLM can't claim a change that didn't happen. The latest change can be undone.

Without an API key, simple rules handle common requests and "why this course?". Chat changes one semester, points to **Plan to the finish** for later ones, and has no data on professors, difficulty or workload. Courses it adds are not checked live in OSCAR.

### Plan to the finish
**Degree progress → Plan to the finish** calls `POST /api/pathways` ([pathway.py](buzzplan/pathway.py)). No LLM is involved.
- The first term uses the real timetable and the same rules as next-term planning.
- Later terms follow prerequisite order and past offerings: 13 terms of GT Scheduler data, Fall 2022 to Fall 2026, summarized in `data/history/offerings.json` ([history.py](buzzplan/history.py)). Each course shows how likely it is to be offered. These are estimates, not schedules.
- Courses needed only as prerequisites are added and labelled. Anything that can't be planned is listed with the reason.
- Up to 3 routes are compared, such as fastest, lighter terms and best interest match. Summers are optional.
- It covers what the audit still lists, not total graduation credits, shared-credit rules or minors.

### Threads and course overviews
**Compare threads** calls `POST /api/threads` ([threads.py](buzzplan/threads.py)). `data/threads.json` holds all 9 CS threads, taken from the 36 thread-pair pages in the Georgia Tech catalog on December 10, 2026. The LLM ranks them and explains the match. Code supplies the courses, progress and availability, and drops anything that isn't in the thread. Some requirements change with the pair, so check the linked official page.

**About this course** calls `POST /api/overview` ([overview.py](buzzplan/overview.py)). The LLM rewrites the catalog description. Code writes prerequisites, related courses and threads, and removes statements the description doesn't support. BuzzPlan has no syllabi, so the overview says when the catalog doesn't describe the assignments. The checks match words, so an unsupported claim can still slip through.

Without an API key, threads are matched by keyword and overviews use the catalog's own sentences.

### Checking against OSCAR
DegreeWorks lists every course that *counts* toward a rule, whether or not it's taught next term. BuzzPlan checks this in two places:
- **Degree progress** marks each option against the bundled timetable (`POST /api/offered`, instant, no network): "not offered Spring 2027", "Online only", or "CS 4xxx · 42 offered". A rule with no offered option gets a "plan this for a later term" warning.
- **Planned courses are confirmed live** ([oscar.py](buzzplan/oscar.py)). After `/api/suggest` or `/api/recommend` plans a term, the server looks each course up in OSCAR's public class search (no login, about 0.4 s per course, 3 sessions in parallel, cached 5 minutes). Then:
  - A course that isn't listed, is listed only on another campus, or is full with a full waitlist is removed, and the plan is rebuilt without it. That can mean calling the LLM again.
  - Sections OSCAR no longer lists are left out of the conflict check and the calendar.
  - Each course shows live seats ("89 seats open across 3 sections", "Full · 44 waitlist spots left"). Full courses with waitlist room stay in the plan.
  - Courses you're already registered for are kept, but flagged if OSCAR doesn't list them.
  - If OSCAR can't be reached, the plan comes from the timetable and the summary says so.

`POST /api/oscar {"courses": [...]}` (up to 16) returns the same live status for any courses.

How often this matters: 46% of undergraduate catalog courses across 9 subjects (39% for CS) have no Atlanta section in Spring 2027. See [results/course_availability.md](results/course_availability.md), generated by `experiments/course_availability.py`.

### Completion and threads
**Explore completion & threads** calls `POST /api/complete` with `{"targets": ["CS 3510"], "completed": ["CS 1332"]}`. It shows:
- prerequisite status for the selected courses, the size of the reachable prerequisite graph, and any missing data or cycles. The API also returns the graph edges and AND/OR expressions, but the dialog does not draw them.
- completed and planned courses matched against the two groups in `data/thread_groups.json`, taken from the linked Georgia Tech catalog page. These cover selected groups for the Artificial Intelligence & Cybersecurity and Privacy thread pair, not the entire degree. Shared credit, grades, catalog year, substitutions and graduation eligibility are not considered.

## Prerequisite extraction pipeline
Turns catalog and OSCAR text into AND/OR prerequisite expressions with one or more models, then scores them against a reference set. Run these inside the virtual environment (`source .venv/bin/activate`), or replace `python -m buzzplan` with `./run.sh`. Add `--help` to any command for its options; `--term` (default `202702`) goes before the command name.

```bash
python -m buzzplan fetch --subjects cs --offered-only     # catalog + OSCAR requisites -> data/documents/202702.jsonl (cached in data/raw)
python -m buzzplan bootstrap-reference                    # draft data/reference/prereqs.jsonl from GT Scheduler (verified=false)
#   -> hand-check each row against OSCAR, fix it, set "verified": true
python -m buzzplan extract --model gpt-4.1-mini           # 3-step prompts -> data/extractions/gpt-4.1-mini.jsonl (resumable)
python -m buzzplan extract --model llama3.1 --base-url http://localhost:11434/v1   # open-weight via Ollama/vLLM/Together/Groq
python -m buzzplan gt-baseline                            # GT Scheduler's trees as a no-LLM baseline
python -m buzzplan vote data/extractions/{gpt-4.1-mini,llama3.1,...}.jsonl
python -m buzzplan summarize data/extractions/{gpt-4.1-mini,llama3.1,...}.jsonl --model gpt-4.1
python -m buzzplan evaluate --verified-only --price gpt-4.1-mini=0.4,1.6 --show-mismatches 5
```

`evaluate` reports, per method: exact match on the canonical AND/OR expression, course-level precision/recall (with and without min grade), multi-hop precision/recall on the transitive prerequisite set, tokens, latency and cost per course.

### Experiment: 83 undergraduate CS courses (Spring 2027)
With gpt-4.1-mini, 97.6% of courses matched OSCAR's expression exactly, with or without the follow-up step. Full results: [results/prereq_extraction.md](results/prereq_extraction.md). To reproduce:

```bash
python -m buzzplan oscar-reference --docs data/documents/202702_cs_undergrad.jsonl --out data/reference/prereqs_cs_undergrad.jsonl
python -m buzzplan extract --docs data/documents/202702_cs_undergrad.jsonl --method "gpt-4.1-mini 3-step (follow-up when flagged)" --out data/extractions/cs_undergrad/gpt-4.1-mini_conditional.jsonl
python -m buzzplan extract --docs data/documents/202702_cs_undergrad.jsonl --always-followup --method "gpt-4.1-mini 3-step (always follow-up)" --out data/extractions/cs_undergrad/gpt-4.1-mini_always.jsonl
python experiments/prereq_extraction.py      # -> results/prereq_extraction.{md,json}
```

- **The answer key** is OSCAR's official prerequisite table for each course, parsed by `oscar-reference`. That covers And/Or rows, parentheses (including rows that only open or close a group), test scores and AND-before-OR precedence. The parser refuses anything it can't read exactly.
- **The answer key agrees with GT Scheduler's crawler on all 83 courses.** The two parsers were written independently, so this checks both.
- **The no-follow-up variant reuses the default run.** It scores the default run's step-2 answer (`step2_prerequisites`, `usage_step2`) instead of calling the model again.

### Adding results from other providers
Other methods (Claude, Gemini, the RAG baseline, the multimodal variant) don't need this OpenAI client. Use the prompts in `buzzplan/extraction/prompts.py` (`PROMPT_VERSION` v1) and write one JSONL row per course to `data/extractions/<method>.jsonl`:

```json
{"course": "CS 3510", "method": "claude-x", "prerequisites": {"type": "and", "children": [...]},
 "usage": {"calls": 3, "input_tokens": 0, "output_tokens": 0, "seconds": 0}}
```

Expression nodes are `course` (`course`, `min_grade`, `concurrent`), `and`/`or` (`children`), `test` and `other` (`text`); `null` means no prerequisites (see `buzzplan/prereq.py`). Any file in that format works with `vote`, `summarize`, `evaluate` and `check --prereqs`. Alternatively, add a client class with `chat_json`/`chat_text` next to `OpenAIClient` in `buzzplan/llm.py`.

## Evaluation
[results/evaluation.md](results/evaluation.md) tests next-semester planning on 20 synthetic students, using the app's real audit parser, course picker and scheduler. A separate checker judges the results from the raw timetable and OSCAR's prerequisite tables.

| Question | Result |
|---|---|
| Schedules with no violations | 100% (86 of 86), against 0.8% for random picks from the options DegreeWorks lists |
| Courses BuzzPlan treats as eligible that really are | 100% |
| Valid classes BuzzPlan finds | 100%. Counting directed study such as research credits, which BuzzPlan leaves out, 80.8% |
| Time preferences met by the top schedule | 21 of 21, against 5 of 21 without personalization |
| Time to plan one student (no LLM or network) | about 25 ms |

```bash
python experiments/evaluation.py                # rerun everything; needs Node.js, no network or API key
python experiments/evaluation.py --llm          # let the LLM choose the combos -> results/evaluation_llm.md (uses your API key)
```

The chatbot is measured separately on 25 fixed messages ([results/chat_evaluation.md](results/chat_evaluation.md)): gpt-4.1-mini handled 22 to 24 of 25 as expected across runs, and the no-LLM rules 16 of 25. Rerun it with `python experiments/chat_evaluation.py`.

| Other features | Result |
|---|---|
| Plan to the finish ([details](results/pathway_evaluation.md)) | 56 of 56 routes for the 20 students broke no rule |
| Past offerings as a forecast, undergraduate CS | Fall 2026: 88% precision, 92% recall. Spring 2026: 93% and 89%. The method was adjusted after seeing these terms |
| Topic search, 13 new queries ([details](results/retrieval_evaluation.md)) | precision@5 of 0.42, against 0.30 for the old keyword search (best possible 0.88) |
| Thread advice, 12 goals ([details](results/thread_evaluation.md)) | Expected thread first: 12 of 12 with the LLM, 10 of 12 by keyword |

The expected answers for search and threads were written by Claude, not by advisors.

The students are synthetic, so this does not show whether people find the plans useful. The smaller labelled answer key, `data/reference/valid_courses_key.csv`, was labelled by Claude from OSCAR on December 10, 2026 (evidence in `valid_courses_oscar_evidence.json`). To confirm a row yourself, put your name in `checked_by` and rerun.

## Project layout
- `run.sh`, `run.bat`: launchers (setup, then start the app)
- `dist/`: the web app (`index.html`, `styles.css`, `app.js` UI, `planner.js` scheduler and calendar export, `chat.js` chat panel, `advisor.js` routes, threads and overviews, `tier2.js` completion and threads)
- `data/`: bundled timetable, catalog and OSCAR data (`raw/`), source documents, extraction results, reference sets, thread groups and a sample audit
- `experiments/`, `results/`: the planning, chatbot, pathway, search and thread evaluations, the prerequisite-extraction and course-availability experiments, and their results
- `tests/`: the test suite
- `buzzplan/`: the Python package
  - `server.py`, `__main__.py`: HTTP API and CLI
  - `check.py`: Check mode
  - `audit.py`: DegreeWorks audit parser (PDF via pypdf, or copied text)
  - `suggest.py`: picks next term's courses from an audit (`PlanBuilder`)
  - `pathway.py`, `history.py`: routes to the finish, and when courses were taught before
  - `threads.py`, `overview.py`: CS thread advice and course overviews
  - `retrieval.py`: topic search over the catalog
  - `interests.py`: interest-based combos (LLM chooses among eligible courses; keyword fallback)
  - `chat.py`: chat facts, action checks and the no-LLM rules
  - `oscar.py`: live OSCAR section/seat lookups; replaces planned courses OSCAR doesn't list
  - `tier2.py`: prerequisite graph analysis and thread-group matching
  - `prereq.py`: expression model, canonical form, evaluation against a transcript (min grades, OR, concurrent, `1X51` wildcards)
  - `sources.py`: cached fetchers for the GT catalog, OSCAR requisite tables and the GT Scheduler feed; builds the per-course source text
  - `llm.py`: OpenAI / OpenAI-compatible client with strict JSON-schema output and usage tracking
  - `extraction/`: shared prompts and follow-up triggers (`prompts.py`), per-model runner (`extract.py`), majority vote and anonymised summarizer (`aggregate.py`)
  - `evaluate.py`: metrics against the reference set; OSCAR prerequisite-table parser for the answer key
