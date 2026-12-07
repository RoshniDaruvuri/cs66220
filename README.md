# BuzzPlan

LLM-assisted course planning for Georgia Tech (Spring 2027 prototype). BuzzPlan builds conflict-free weekly schedules, checks a plan's prerequisites, imports a DegreeWorks audit to plan next term, suggests course combos that match a student's interests, and confirms planned courses against live OSCAR data. Code decides what is valid; the LLM only explains results and chooses among courses the code has already checked.

## How to run

### Requirements
- **Python 3.9 or newer** (tested on 3.9 and 3.13). Check with `python3 --version`; install from [python.org](https://www.python.org/downloads/) if needed.
- **macOS or Linux** use `run.sh`; **Windows** uses `run.bat`.
- **Internet** on the first run, to install the three dependencies in `requirements.txt` (`openai`, `pypdf`, `pytest`). The Spring 2027 timetable, catalog and OSCAR prerequisite data are bundled under `data/raw/`, so the app runs offline after that. Only the live OSCAR seat check needs the internet, and it can be turned off with `--no-oscar`.
- **An OpenAI API key is optional.** See [OpenAI key](#openai-key-optional) below.

### Start the app
From the project folder:

```bash
./run.sh          # macOS / Linux
run.bat           # Windows (Command Prompt or double-click)
```

The first run creates a virtual environment in `.venv/` and installs the dependencies (about a minute). It then starts the BuzzPlan server at **http://127.0.0.1:8000** and opens it in your browser. Later runs start in a few seconds. Press **Ctrl+C** in the terminal to stop the server.

If macOS or Linux says `permission denied`, run `bash run.sh` or make the script executable once with `chmod +x run.sh`.

### Launcher options

| Command | What it does |
|---|---|
| `./run.sh` | Start the web app and open it in the browser |
| `./run.sh --port 8080` | Use another port (if 8000 is busy) |
| `./run.sh --no-oscar` | Skip the live OSCAR seat check (fully offline) |
| `./run.sh --no-llm` | Never call the LLM, even if a key is set |
| `./run.sh --no-browser` | Start the server without opening a browser (macOS / Linux) |
| `./run.sh test` | Run the test suite (73 tests, no network or API key needed) |
| `./run.sh check "CS 3510" CS2200 --completed CS1331 CS1332=B --block F` | Check one plan in the terminal |
| `./run.sh audit path/to/audit.pdf` | Parse a DegreeWorks audit in the terminal |
| `./run.sh serve --help` | List every server option. Any other `python -m buzzplan` command works the same way |

On Windows, replace `./run.sh` with `run.bat`.

### OpenAI key (optional)
Without a key every feature still works: plan summaries are rule-based, and interest-based combos come from a keyword match instead of the LLM. To turn the LLM on, create a file named `.env` in the project folder (it is git-ignored):

```
OPENAI_API_KEY=sk-...
BUZZPLAN_OPENAI_MODEL=gpt-4.1-mini   # optional; this is the default
```

The key stays on the local server and is never sent to the browser. Azure OpenAI and other OpenAI-compatible endpoints also work; see [Setup](#setup) below.

### A two-minute walkthrough
1. **Schedule builder:** add a few courses and click **Find my best schedules**. The default sections are fictional demo data; to use the real timetable, click **Load Spring 2027 timetable** under **Data & sources**.
2. Click **Check my plan** to verify prerequisites, availability, time conflicts and the credit limit.
3. **Degree progress → Import audit:** paste the contents of [`data/samples/fictional_bscs_audit.txt`](data/samples/fictional_bscs_audit.txt) (a fictional audit), or drop a DegreeWorks PDF saved with *Save as PDF*. Review and save it, and BuzzPlan plans next term automatically.
4. On **Degree progress → What you're aiming for**, pick goals and subjects you enjoy and save them. Planning next term then offers themed course combos alongside "Fastest degree progress".
5. Click **Explore completion & threads** to see prerequisite status and AI & Cybersecurity and Privacy thread progress.

### Manual setup (without the launcher)

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt        # Windows: .venv\Scripts\pip install -r requirements.txt
.venv/bin/python -m buzzplan serve --open        # Windows: .venv\Scripts\python -m buzzplan serve --open
```

### Planner only (no Python packages)
The schedule builder also runs as a static site: `python3 -m http.server 8080 --directory dist`, then open http://localhost:8080. **Check my plan**, audit import, next-term planning, interest combos and OSCAR checks need the BuzzPlan server above.

### Troubleshooting
- **"Can't start BuzzPlan on 127.0.0.1:8000 (Address already in use)":** another program is using the port. Run `./run.sh --port 8001`.
- **"BuzzPlan needs Python 3.9 or newer":** install a newer Python, or point the launcher at one: `PYTHON=/path/to/python3 ./run.sh`.
- **Planned courses say OSCAR couldn't be reached:** the plan falls back to the bundled timetable. Check your connection, or run with `--no-oscar`.
- **Start over:** delete the `.venv/` folder and run the launcher again. Your saved plans live in the browser's local storage, not in the project folder.

## Features
- Course selection, section swaps, weekly calendar, conflict and travel-buffer detection.
- Ranked schedule alternatives honoring earliest/latest times and a free weekday.
- Check mode: deterministic prerequisite, availability, schedule and credit-limit checks, with an LLM-written summary.
- DegreeWorks audit import (PDF or copied text) and automatic next-term planning from the "Still needed" requirements.
- Interest-based course combos: the LLM chooses among courses the code has already verified.
- Live OSCAR checks of planned courses: courses not offered are replaced, and open seats and waitlists are shown.
- Prerequisite extraction pipeline and evaluation against OSCAR's official prerequisite tables.
- Local saved schedules and time-zone-aware .ics export.

## Data boundaries
Default sections are illustrative, not official or registration-ready. The real timetable is the GT Scheduler feed (`https://gt-scheduler.github.io/crawler-v2/202702.json`), a periodic scrape of OSCAR; planned courses are confirmed against live OSCAR when it can be reached. Only Atlanta, fully timed weekday, fixed positive-credit sections are supported. Courses with separate zero-credit components are omitted conservatively because required associations are not reliably inferred. Major/level/class restrictions, co-requisites, exam conflicts, holidays and shared-credit rules are not checked and require official verification. Course Critique is linked for user research; historical grades/ratings are not automatically ingested. DegreeWorks is never logged into or scraped: students import their own audit, it is parsed on the local server, and nothing is stored there. BuzzPlan is not an official degree audit.

The scheduler searches at most 50,000 nodes; results are ranked heuristic matches, not guaranteed globally optimal schedules. Calendars use America/New_York; user-entered range applies to all events, with no holiday/exam exclusions.

## Files
- `run.sh`, `run.bat`: launchers (setup, then start the app)
- `buzzplan/`: Python package: server, Check mode, audit parser, planner, LLM pipeline (see [Modules](#modules))
- `dist/`: the web app (`index.html`, `styles.css`, `app.js` UI, `planner.js` scheduler and calendar export, `tier2.js` completion and threads)
- `data/`: bundled timetable, catalog and OSCAR data (`raw/`), extraction results, reference sets, thread groups and a sample audit
- `experiments/`, `results/`: the prerequisite-extraction and course-availability experiments and their results
- `tests/`: the test suite

User data lives in browser localStorage (`buzzplan-v1`). **Check my plan**, audit import and planning send your plan, completed-course codes and blocked times to the local BuzzPlan server, which forwards a compact, non-identifying summary to OpenAI only when an API key is configured. Fonts may be fetched from Google Fonts. Clearing browser storage removes local plans.

---

# LLM integration (Tier 1)

Python package `buzzplan/` with two parts: the **prerequisite-extraction pipeline** (proposal 4.1, 6.1) and **Check mode** (4.3), which is wired into the frontend via a small local server.

## Setup
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export OPENAI_API_KEY=sk-...            # optional for Check mode, required for extraction
# or put OPENAI_API_KEY / OPENAI_BASE_URL / BUZZPLAN_OPENAI_MODEL in .env (git-ignored); it's loaded automatically.
# Azure OpenAI: OPENAI_BASE_URL=https://<resource>.services.ai.azure.com/openai/v1, model = deployment name
export BUZZPLAN_OPENAI_MODEL=gpt-4.1-mini  # optional default model
.venv/bin/python -m pytest -q            # 73 tests, no network or API key needed
```
All commands are `python -m buzzplan [--term 202702] <command> --help`.

## Check mode in the app
```bash
python -m buzzplan serve            # http://127.0.0.1:8000 : serves dist/ and POST /api/check
```
Click **Check my plan** under the preferences panel. Code decides validity. It checks prerequisites against your completed-course checklist, Spring 2027 Atlanta availability, a conflict-free section combination (lecture plus linked lab/recitation) that avoids your blocked times, and the credit limit. The LLM only writes the plain-language summary from those facts. Without an API key the server returns a rule-based summary. Not checked: seats, major/level restrictions, corequisites, exam conflicts, or a full degree audit.

## DegreeWorks audit import
On **Degree progress → Import audit**, drop the PDF from DegreeWorks' *Save as PDF*, or select all on the audit page and paste it. The local server parses it (`POST /api/audit`, PDF bytes or `{"text": ...}`; nothing is stored server-side), and the student reviews the result before saving it to localStorage:
- **Completed** courses with grades are added to the completed-course checklist. Existing entries are kept, because a BS/MS student's undergrad courses aren't on the MS audit.
- **Taking now** (earliest `IP` term) counts toward prerequisites in Check mode (`in_progress`), and each course that relies on one says so. **Registered** courses (later `IP` terms) are tagged in the planner.
- **Still needed** rules such as `1 Class in CS 7641 or CSE 6740`, `6 Credits in CS 4@` become requirement cards, and course cards show "Still needed: <requirement>". Rules with `and`/`except` clauses are shown verbatim and flagged for review instead of guessed.
- Advisor notes are shown verbatim. A requirement whose options also appear in a note is flagged. Fall Through courses are flagged as not counting.
- The student's name, ID and GPA and staff names are never returned or saved.

### Planning next term from the audit
Saving an audit plans the next term automatically. The same flow is on **Plan from my DegreeWorks audit** in the planner and **Plan next semester** on Degree progress. The browser loads the Spring 2027 timetable and `POST /api/suggest` ([suggest.py](buzzplan/suggest.py)) picks courses deterministically:
1. Courses already registered for the term are kept, even outside preferred hours. The planner widens its hours to fit them and says so.
2. "Still needed" rules are filled with courses that are offered, schedulable in the calendar, not completed, in progress or registered, not ruled out by an advisor note ("cannot take…"), and whose prerequisites are met by the completed checklist plus in-progress courses.
3. Specific rules come before broad electives (`CS 4@`). Within a rule, courses that unlock other still-needed courses come first, then lower numbers. Rules get one course per pass until the credit target is reached (default 15, adjustable in the summary).
4. A course is only added if a conflict-free section combination still fits the blocked times.

The planner then ranks its usual 5 schedule options. A summary lists what each course fills and why every other rule wasn't planned this term: credit target, prerequisites, not offered, linked labs the calendar can't schedule, or an advisor note.

### Checking against OSCAR
DegreeWorks lists every course that *counts* toward a rule, whether or not it's taught next term, so some options can't actually be taken. BuzzPlan checks this in two places:
- **Degree progress** marks each option against the Spring 2027 timetable (`POST /api/offered`, instant, no network): "not offered Spring 2027", "Online only", or "CS 4xxx · 42 offered". A rule with no offered option gets a "plan this for a later term" warning. The timetable is the GT Scheduler feed, a periodic scrape of OSCAR, so the date it was scraped is shown.
- **Planned courses are confirmed live in OSCAR** ([oscar.py](buzzplan/oscar.py)). After `/api/suggest` or `/api/recommend` plans a term, the server looks each planned course up in OSCAR's public class search (no login, about 0.4 s per course, 3 sessions in parallel, cached 5 minutes). Then:
  - A course that isn't listed, is listed only on another campus, or is full with a full waitlist is removed, and the plan is rebuilt without it. That can mean calling the LLM again.
  - Sections OSCAR no longer lists are left out of the conflict check and the calendar.
  - Each course shows live seats ("89 seats open across 3 sections", "Full · 44 waitlist spots left"). Full courses with waitlist room stay in the plan.
  - Courses you're already registered for are kept, but flagged if OSCAR doesn't list them.
  - If OSCAR can't be reached, the plan comes from the timetable and the summary says so.

How often this matters: `python experiments/course_availability.py` counts undergraduate catalog courses with no Atlanta section next term (46% across 9 subjects, 39% for CS in Spring 2027; [results/course_availability.md](results/course_availability.md)).

`POST /api/oscar {"courses": [...]}` (up to 16) returns the same live status for any courses. `serve --no-oscar` turns live checks off.

### Course combos from interests
On **Degree progress → What you're aiming for** (or **Add interests** in the plan summary), students pick career goals and subjects they enjoy and can add a free-text note. Planning then calls `POST /api/recommend` ([interests.py](buzzplan/interests.py)), which takes the `/api/suggest` body plus `{"interests": {"goals", "subjects", "notes"}}`:
1. **Code decides eligibility.** `PlanBuilder` lists the courses that are eligible for each remaining requirement: offered, schedulable, prerequisites met, not ruled out by a note, not already taken.
2. **The LLM only chooses.** It sees that menu (public titles and descriptions, at most 12 per requirement, best interest matches first), the interests and the credit target. It returns up to 3 themed combos through a strict JSON schema, with a reason per course.
3. **Code re-checks every pick.** Each course must fill an open requirement, keep a conflict-free schedule and stay within the credit limit. Rejected courses are listed under "Suggested but removed", and the combo is topped up to the credit target.
4. **Without an API key** or if the call fails, a keyword match over titles and descriptions builds a "Closest to your interests" combo instead.

"Fastest degree progress" is always offered, and identical combos are merged. Choosing a combo loads it into the planner, which ranks its usual 5 schedule options. No grades or identifying audit data are sent to the model.

Demo without a personal audit: paste [data/samples/fictional_bscs_audit.txt](data/samples/fictional_bscs_audit.txt), a fictional BS CS audit with 8 "Still needed" rules.

Terminal: `python -m buzzplan audit path/to/audit.pdf [--full]`. Parsing is deterministic and tested on a fictional audit in `tests/test_audit.py`; `*audit*.pdf` and `data/private/` are git-ignored.

## Tier 2 planning aids

**Explore completion & threads** checks prerequisites for the selected courses and shows their status, the size of the reachable prerequisite graph, and any missing data or cycles. The API returns the graph edges and AND/OR expressions, but the dialog does not draw them. The same endpoint matches completed and planned courses against the two named groups in `data/thread_groups.json`, sourced from the linked Georgia Tech catalog page. These are selected groups for the Artificial Intelligence & Cybersecurity and Privacy thread pair, not the entire degree. Shared credit, grades, catalog year, substitutions, and graduation eligibility still require DegreeWorks and advisor review. `POST /api/complete` accepts `{"targets":["CS 3510"],"completed":["CS 1332"]}`.

Terminal equivalent:
```bash
python -m buzzplan check "CS 3510" CS2200 --completed CS1331 CS1332=B CS2050=C CS2110=D --block F --credit-limit 15
```
By default prerequisites come from GT Scheduler's trees. Pass `--prereqs data/extractions/<method>.jsonl` (or the reference file) to `check`/`serve` to run the planner on any extraction method's graph.

## Extraction pipeline
```bash
python -m buzzplan fetch --subjects cs --offered-only     # catalog + OSCAR requisites -> data/documents/202702.jsonl (cached in data/raw)
python -m buzzplan bootstrap-reference                    # draft data/reference/prereqs.jsonl from GT Scheduler (verified=false)
#   -> hand-check each row against OSCAR, fix it, set "verified": true
python -m buzzplan extract --model gpt-4.1-mini            # 3-step prompts -> data/extractions/gpt-4.1-mini.jsonl (resumable)
python -m buzzplan extract --model llama3.1 --base-url http://localhost:11434/v1   # open-weight via Ollama/vLLM/Together/Groq
python -m buzzplan gt-baseline                             # GT Scheduler's trees as a no-LLM baseline
python -m buzzplan vote data/extractions/{gpt-4.1-mini,llama3.1,...}.jsonl
python -m buzzplan summarize data/extractions/{gpt-4.1-mini,llama3.1,...}.jsonl --model gpt-4.1
python -m buzzplan evaluate --verified-only --price gpt-4.1-mini=0.4,1.6 --show-mismatches 5
```
`evaluate` reports, per method: exact match on the canonical AND/OR expression, course-level precision/recall (with and without min grade), multi-hop precision/recall on the transitive prerequisite set, tokens, latency and cost per course.

### Experiment: 83 undergraduate CS courses (Spring 2027)
```bash
python -m buzzplan oscar-reference --docs data/documents/202702_cs_undergrad.jsonl --out data/reference/prereqs_cs_undergrad.jsonl
python -m buzzplan extract --docs data/documents/202702_cs_undergrad.jsonl --method "gpt-4.1-mini 3-step (follow-up when flagged)" --out data/extractions/cs_undergrad/gpt-4.1-mini_conditional.jsonl
python -m buzzplan extract --docs data/documents/202702_cs_undergrad.jsonl --always-followup --method "gpt-4.1-mini 3-step (always follow-up)" --out data/extractions/cs_undergrad/gpt-4.1-mini_always.jsonl
python experiments/prereq_extraction.py      # -> results/prereq_extraction.{md,json}
```
- **The answer key** is OSCAR's official prerequisite table for each course, parsed by `oscar-reference`. That covers And/Or rows, parentheses (including rows that only open or close a group), test scores and AND-before-OR precedence. The parser refuses anything it can't read exactly.
- **The answer key agrees with GT Scheduler's crawler on all 83 courses.** The two parsers were written independently, so this checks both.
- **The no-follow-up variant reuses the default run.** It scores the default run's step-2 answer (`step2_prerequisites`, `usage_step2`) instead of calling the model again.

[results/prereq_extraction.md](results/prereq_extraction.md) has the results.

**Teammates on other providers** (Claude, Gemini, the RAG baseline, the multimodal variant) don't need this OpenAI client. Use the prompts in `buzzplan/extraction/prompts.py` (`PROMPT_VERSION` v1) and write one JSONL row per course to `data/extractions/<method>.jsonl`:
```json
{"course": "CS 3510", "method": "claude-x", "prerequisites": {"type": "and", "children": [...]},
 "usage": {"calls": 3, "input_tokens": 0, "output_tokens": 0, "seconds": 0}}
```
Expression nodes are `course` (`course`, `min_grade`, `concurrent`), `and`/`or` (`children`), `test` and `other` (`text`); `null` = no prerequisites (see `buzzplan/prereq.py`). Any file in that format works with `vote`, `summarize`, `evaluate` and `check --prereqs`. Alternatively add a client class with `chat_json`/`chat_text` next to `OpenAIClient` in `buzzplan/llm.py`.

## Modules
- `prereq.py`: expression model, canonical form, evaluation against a transcript (min grades, OR, concurrent, `1X51` wildcards)
- `sources.py`: cached fetchers for the GT catalog, OSCAR requisite tables and the GT Scheduler feed; builds the per-course source text
- `llm.py`: OpenAI / OpenAI-compatible client with strict JSON-schema output and usage tracking
- `extraction/prompts.py`, `extract.py`, `aggregate.py`: shared prompts and follow-up triggers, per-model runner, majority vote and anonymised summarizer
- `evaluate.py`: metrics against the reference set; OSCAR prerequisite-table parser for the answer key
- `audit.py`: DegreeWorks audit parser (PDF via pypdf, or copied text)
- `suggest.py`: picks next term's courses from an audit (`PlanBuilder`)
- `oscar.py`: live OSCAR section/seat lookups; replaces planned courses OSCAR doesn't list
- `interests.py`: interest-based combos (LLM chooses among eligible courses; keyword fallback)
- `check.py`, `server.py`, `__main__.py`: Check mode, HTTP API, CLI
