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
export BUZZPLAN_OPENAI_MODEL=gpt-4.1-mini  # optional default model
.venv/bin/python -m pytest -q            # 36 tests, no network or API key needed
```
All commands are `python -m buzzplan [--term 202702] <command> --help`.

## Check mode in the app
```bash
python -m buzzplan serve            # http://127.0.0.1:8000 : serves dist/ and POST /api/check
```
Click **Check my plan** under the preferences panel. Code decides validity. It checks prerequisites against your completed-course checklist, Spring 2027 Atlanta availability, a conflict-free section combination (lecture plus linked lab/recitation) that avoids your blocked times, and the credit limit. The LLM only writes the plain-language summary from those facts. Without an API key the server returns a rule-based summary. Not checked: seats, major/level restrictions, corequisites, exam conflicts, or a full degree audit.

## Tier 2 planning aids

**Explore completion & threads** opens a graph of prerequisites reachable from the selected courses. It shows missing data and cycles; AND/OR expressions remain visible, so alternative prerequisites are not silently turned into required courses. Course status uses the completed-course checklist. The same endpoint also matches completed and planned courses against the two named groups in `data/thread_groups.json`, sourced from the linked Georgia Tech catalog page. These are selected groups for the Artificial Intelligence & Cybersecurity and Privacy thread pair, not the entire degree. Shared credit, grades, catalog year, substitutions, and graduation eligibility still require DegreeWorks and advisor review. `POST /api/complete` accepts `{"targets":["CS 3510"],"completed":["CS 1332"]}`.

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
- `evaluate.py`: metrics against the hand-labelled reference set
- `check.py`, `server.py`, `__main__.py`: Check mode, HTTP API, CLI
