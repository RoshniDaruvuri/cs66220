# BuzzPlan

Independent Georgia Tech schedule-planning prototype. Built as a static, responsive site: no install, framework or backend required.

## Run locally
Serve `dist/` with any static HTTP server, for example `python3 -m http.server 8080 --directory dist`. Then open http://localhost:8080.

## Features
- Fictional demo sections are explicit and separate from real timetable snapshots.
- Course selection, section swaps, weekly calendar, conflict and travel-buffer detection.
- Ranked schedule alternatives honoring earliest/latest times and a free weekday.
- Manual completed-course-code checklist import, with explicit review.
- Local saved schedules and time-zone-aware .ics export.
- Optional browser fetch of Spring 2027 GT Scheduler's public CORS-enabled v3 feed.

## Data boundaries
Default data is illustrative, not official or registration-ready. Optional feed: `https://gt-scheduler.github.io/crawler-v2/202702.json`. It is periodically refreshed, not live seats. Only Atlanta, fully timed weekday, fixed positive-credit sections are supported. Courses with separate zero-credit components are omitted conservatively because required associations are not reliably inferred. All prerequisites, restrictions, co-requisites, associated components, campus, date ranges, holidays and enrollment availability require official verification. Course Critique is linked for user research; historical grades/ratings are not automatically ingested. DegreeWorks is not authenticated or scraped; PDF parsing and official degree-audit logic are not implemented.

The scheduler searches at most 50,000 nodes; results are ranked heuristic matches, not guaranteed globally optimal schedules. Calendars use America/New_York; user-entered range applies to all events, with no holiday/exam exclusions.

## Files
- `dist/index.html`: application shell
- `dist/styles.css`: responsive styling
- `dist/app.js`: UI, local persistence, dialogs
- `dist/planner.js`: data adapters, scheduler, conflict analysis, parser and calendar export

User data lives in browser localStorage (`buzzplan-v1`). The static site sends nothing to a backend; **Check my plan** sends your plan, completed-course codes and blocked times to the local BuzzPlan server (below), which forwards a compact check result to OpenAI only when an API key is configured. Fonts may be fetched from Google Fonts; the optional timetable is fetched only on request. Clearing browser storage removes local plans.

To transfer to a future repository, copy `dist/` and this README. `.openai/hosting.json` is specific to the existing private Sites deployment and should not be copied into an unrelated new Site.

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
