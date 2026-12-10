"""Tiny standard-library backend: serves ``dist/`` and the Check-mode API.

    GET  /api/health  -> {"ok": true, "llm": <model or null>, "prereq_source": ..., "feed_updated": ...}
    POST /api/check   -> check_plan(...) result plus "summary" and "summary_source"
    POST /api/audit   -> parse a DegreeWorks audit: raw PDF bytes (Content-Type: application/pdf)
                         or {"text": "<copied audit page>"}. Nothing is stored on the server.
    POST /api/suggest -> next term's courses picked from an imported audit (see suggest.py)
    POST /api/chat    -> a reply plus vetted changes for the browser to apply (see chat.py)
    POST /api/pathways -> semester-by-semester plans to finish the audit (see pathway.py)
    POST /api/threads -> CS threads that fit a goal (see threads.py)
    POST /api/overview -> a plain-English overview of one course (see overview.py)
    POST /api/recommend -> the same body plus {"interests": {goals, subjects, notes}}: themed course combos
                         (see interests.py); the LLM picks among eligible courses only when a key is set

POST body::

    {"plan": ["CS 3510", "CS 2110"], "completed": ["CS 1332"] | {"CS 1332": "B"}, "in_progress": ["CS 2050"],
     "credit_limit": 18, "blocked": ["F", "MW 0800-0930"] | [{"days": [4], "start": 0, "end": 1440}],
     "summarize": true}

The OpenAI key stays on the server; the browser never sees it. Binds to 127.0.0.1 by default.
"""
from __future__ import annotations

import json
import os
import threading
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional

from .audit import extract_text, parse_audit
from .chat import chat
from .check import Block, Catalog, check_plan, fallback_summary, parse_block, summarize
from .llm import LLMClient
from .history import OfferingHistory
from .interests import clean_interests, recommend
from .oscar import MAX_COURSES, Oscar, OscarUnavailable, offered_status, plan_with_oscar, summarize as oscar_summary
from .pathway import plan_pathways
from .suggest import suggest_courses, term_label
from .overview import course_overview
from .threads import load_threads, recommend_threads
from .tier2 import complete_plan, match_requirements

DIST = Path(__file__).resolve().parent.parent / "dist"
MAX_BODY = 64 * 1024
MAX_AUDIT = 5 * 1024 * 1024
MAX_SUGGEST = 512 * 1024  # carries the browser's list of supported courses
MAX_PLAN = 8


def parse_request(body: dict) -> dict:
    """Validate a /api/check body into keyword arguments for ``check_plan``. Raises ValueError."""
    if not isinstance(body, dict):
        raise ValueError("Body must be a JSON object.")
    plan = body.get("plan")
    if not isinstance(plan, list) or not plan or not all(isinstance(c, str) for c in plan):
        raise ValueError("'plan' must be a non-empty list of course codes.")
    if len(plan) > MAX_PLAN:
        raise ValueError(f"A plan can have at most {MAX_PLAN} courses.")
    completed = body.get("completed", [])
    if not isinstance(completed, (list, dict)):
        raise ValueError("'completed' must be a list of codes or a {code: grade} object.")
    in_progress = body.get("in_progress", [])
    if (not isinstance(in_progress, list) or len(in_progress) > 40
            or not all(isinstance(c, str) and c.strip() for c in in_progress)):
        raise ValueError("'in_progress' must be a list of course codes.")
    limit = body.get("credit_limit", 18)
    if limit is not None and (not isinstance(limit, (int, float)) or isinstance(limit, bool) or not 0 < limit <= 30):
        raise ValueError("'credit_limit' must be a number between 1 and 30, or null.")
    return {"plan": plan, "completed": completed, "in_progress": in_progress, "credit_limit": limit,
            "blocked": parse_blocks(body.get("blocked"))}


def parse_blocks(raw) -> list[Block]:
    blocks: list[Block] = []
    for b in raw or []:
        if isinstance(b, str):
            blocks.append(parse_block(b))
        elif isinstance(b, dict):
            days = b.get("days")
            if not isinstance(days, list) or not all(isinstance(d, int) and 0 <= d <= 6 for d in days):
                raise ValueError("Blocked 'days' must be integers 0 (Mon) to 6 (Sun).")
            start, end = int(b.get("start", 0)), int(b.get("end", 1440))
            if not 0 <= start < end <= 1440:
                raise ValueError("Blocked 'start'/'end' must be minutes with 0 <= start < end <= 1440.")
            blocks.append(Block(tuple(sorted(set(days))), start, end))
        else:
            raise ValueError("Each blocked time must be a string like 'F' or an object {days, start, end}.")
    return blocks


def _codes(body: dict, key: str, cap: int) -> list[str]:
    v = body.get(key, [])
    if not isinstance(v, list) or len(v) > cap or not all(isinstance(c, str) and c.strip() for c in v):
        raise ValueError(f"'{key}' must be a list of course codes.")
    return v


class App:
    def __init__(self, catalog: Catalog, client: Optional[LLMClient] = None, dist: Path = DIST, term: str = "202702",
                 oscar: Optional[Oscar] = None):
        self.catalog = catalog
        self.term = term
        self.client = client
        self.oscar = oscar  # live OSCAR checks of planned courses; None = timetable feed only
        self.dist = dist
        self.history = OfferingHistory.load()  # when each course was taught before
        self._llm_lock = threading.Lock()

    def health(self) -> dict:
        return {"ok": True, "llm": self.client.name if self.client else None,
                "prereq_source": self.catalog.prereq_source, "feed_updated": self.catalog.feed_updated,
                "oscar": self.oscar is not None}

    def check(self, body: dict) -> dict:
        args = parse_request(body)
        result = check_plan(self.catalog, **args)
        result["summary"], result["summary_source"] = fallback_summary(result), "rules"
        if body.get("summarize", True) and self.client is not None:
            try:
                with self._llm_lock:  # usage counters on the client aren't thread-safe
                    result["summary"] = summarize(self.client, result)
                result["summary_source"] = self.client.name
            except Exception as e:  # the deterministic result is still useful without the LLM
                result["summary_error"] = f"{type(e).__name__}: {e}"
        return result

    def audit(self, data: bytes, content_type: str) -> dict:
        if "pdf" in content_type or data.startswith(b"%PDF"):
            text = extract_text(data)
        else:
            body = json.loads(data)
            if not isinstance(body, dict) or not isinstance(body.get("text"), str) or not body["text"].strip():
                raise ValueError("Send a PDF, or JSON {\"text\": ...} with the copied audit page.")
            text = body["text"]
        result = parse_audit(text)
        if not result["courses"] and not result["requirements"]:
            raise ValueError("No DegreeWorks courses or requirements found. Upload the audit PDF, "
                             "or select all on the audit page and paste it.")
        return result

    def _plan_args(self, body: dict) -> dict:
        """Validate the shared /api/suggest and /api/recommend body into PlanBuilder keyword arguments."""
        if not isinstance(body, dict):
            raise ValueError("Body must be a JSON object.")
        completed = body.get("completed", [])
        if not isinstance(completed, (list, dict)) or len(completed) > 300:
            raise ValueError("'completed' must be a list of codes or a {code: grade} object.")
        registered = body.get("registered", [])
        if not isinstance(registered, list) or len(registered) > 40 or not all(
                isinstance(r, dict) and isinstance(r.get("course"), str) for r in registered):
            raise ValueError("'registered' must be a list of {course, term} objects.")
        reqs = body.get("requirements", [])
        if not isinstance(reqs, list) or len(reqs) > 200 or not all(
                isinstance(r, dict) and isinstance(r.get("courses", []), list) for r in reqs):
            raise ValueError("'requirements' must be a list of {name, count, unit, courses} objects.")
        notes = body.get("notes", [])
        if not isinstance(notes, list) or not all(isinstance(n, str) for n in notes):
            raise ValueError("'notes' must be a list of strings.")

        def num(key, default, lo, hi):
            v = body.get(key, default)
            if not isinstance(v, (int, float)) or isinstance(v, bool) or not lo <= v <= hi:
                raise ValueError(f"'{key}' must be a number between {lo} and {hi}.")
            return v

        available = body.get("available")  # course codes, or {course: [[CRN, lab CRN], ...]} from the browser's calendar
        if isinstance(available, dict):
            if len(available) > 20000 or not all(isinstance(units, list) and all(
                    isinstance(u, list) and all(isinstance(crn, str) for crn in u) for u in units) for units in available.values()):
                raise ValueError("'available' must be a list of course codes or {course: [[CRN, ...], ...]}.")
        elif available is not None:
            available = _codes(body, "available", 20000)
        return {"term": self.term, "completed": completed, "in_progress": _codes(body, "in_progress", 40),
                "registered": registered, "requirements": reqs, "notes": notes,
                "available": available, "buffer": int(num("buffer", 0, 0, 120)),
                "blocked": parse_blocks(body.get("blocked")), "target_credits": num("target_credits", 15, 1, 30),
                "credit_limit": num("credit_limit", 18, 1, 30), "max_courses": int(num("max_courses", 6, 1, 8))}

    def suggest(self, body: dict) -> dict:
        args = self._plan_args(body)
        return plan_with_oscar(lambda un, crns: suggest_courses(self.catalog, unavailable=un, cancelled_crns=crns, **args),
                               self.catalog, self.oscar)

    def recommend(self, body: dict) -> dict:
        """Interest-based combos (LLM chooses among eligible courses; code re-checks), plus fastest progress.
        Planned courses are then confirmed in OSCAR; anything it doesn't list is replaced."""
        args = self._plan_args(body)
        interests = clean_interests(body.get("interests"))

        def run(unavailable, cancelled):
            kw = {**args, "unavailable": unavailable, "cancelled_crns": cancelled}
            if self.client is None:
                return recommend(self.catalog, interests, None, **kw)
            with self._llm_lock:
                return recommend(self.catalog, interests, self.client, **kw)
        return plan_with_oscar(run, self.catalog, self.oscar)

    def threads(self, body: dict) -> dict:
        """Official CS threads that fit a goal, with the student's progress in each (see threads.py)."""
        if not isinstance(body, dict):
            raise ValueError("Body must be a JSON object.")
        completed = body.get("completed", [])
        if not isinstance(completed, (list, dict)) or len(completed) > 300:
            raise ValueError("'completed' must be a list of codes or a {code: grade} object.")
        kw = {"goal_text": body.get("goal_text", ""), "completed": completed, "in_progress": _codes(body, "in_progress", 40)}
        if self.client is None:
            return recommend_threads(self.catalog, body.get("interests"), **kw)
        with self._llm_lock:
            return recommend_threads(self.catalog, body.get("interests"), client=self.client, **kw)

    def overview(self, body: dict) -> dict:
        """A plain-English overview of one course, from its catalog description (see overview.py)."""
        code = body.get("course") if isinstance(body, dict) else None
        if not isinstance(code, str) or not 0 < len(code) <= 12:
            raise ValueError("'course' must be a course code such as \"CS 3510\".")
        kw = {"threads": load_threads(), "term": self.term}
        if self.client is None:
            result = course_overview(self.catalog, code, **kw)
        else:
            with self._llm_lock:
                result = course_overview(self.catalog, code, client=self.client, **kw)
        return {**result, "past_offerings": self.history.pattern(result["course"])["label"]}

    def pathways(self, body: dict) -> dict:
        """Semester-by-semester plans until the audit's remaining requirements are done (see pathway.py)."""
        args = self._plan_args(body)
        args["first_term"], args["credits_per_term"] = args.pop("term"), args.pop("target_credits")
        goal = body.get("graduation_term")
        if goal is not None and not isinstance(goal, str):
            raise ValueError("'graduation_term' must be text such as \"Spring 2028\".")
        return plan_pathways(self.catalog, self.history, **args, graduation_term=goal or None,
                             summers=bool(body.get("summers")), interests=clean_interests(body.get("interests")))

    def chat(self, body: dict) -> dict:
        """Answer a message about the plan and propose changes. The browser applies them (see chat.py)."""
        args = self._plan_args(body)
        args = {k: v for k, v in args.items() if k != "target_credits"}
        if self.client is None:
            return chat(self.catalog, body, None, **args)
        with self._llm_lock:
            return chat(self.catalog, body, self.client, **args)

    def offered(self, body: dict) -> dict:
        """Which DegreeWorks course patterns have sections this term, from the timetable feed (instant, no network)."""
        patterns = body.get("patterns") if isinstance(body, dict) else None
        if not isinstance(patterns, list) or len(patterns) > 600 or not all(isinstance(p, str) and 0 < len(p) <= 20 for p in patterns):
            raise ValueError("'patterns' must be a list of course codes such as \"CS 3510\" or \"CS 4XXX\".")
        return {"term": term_label(self.term), "feed_updated": self.catalog.feed_updated,
                "patterns": offered_status(self.catalog, dict.fromkeys(patterns))}

    def live(self, body: dict) -> dict:
        """Look courses up in OSCAR right now: sections, seats, waitlist."""
        codes = _codes(body if isinstance(body, dict) else {}, "courses", MAX_COURSES)
        if not codes:
            raise ValueError(f"'courses' must list 1 to {MAX_COURSES} course codes.")
        if self.oscar is None:
            raise OscarUnavailable("Live OSCAR checks are turned off on this server (--no-oscar).")
        rows, _ = self.oscar.sections(codes)
        label = term_label(self.term)
        return {"term": label, "courses": {c: oscar_summary(self.catalog, c, r, label) for c, r in rows.items()}}

    def complete(self, body: dict) -> dict:
        if not isinstance(body, dict) or not isinstance(body.get("targets"), list) or not body["targets"]:
            raise ValueError("'targets' must be a non-empty list of course codes.")
        targets, completed = body["targets"], body.get("completed", [])
        if (len(targets) > 8 or not all(isinstance(c, str) and c.strip() for c in targets)
                or not isinstance(completed, list) or len(completed) > 200
                or not all(isinstance(c, str) and c.strip() for c in completed)):
            raise ValueError("Invalid targets or completed courses.")
        result = complete_plan(self.catalog.prereqs, targets, completed)
        rules = json.loads((DIST.parent / "data" / "thread_groups.json").read_text())
        result["thread_groups"] = match_requirements(rules, completed, targets)
        return result


def make_handler(app: App):
    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(app.dist), **kw)

        def _json(self, status: int, payload: dict) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.split("?")[0] == "/api/health":
                return self._json(200, app.health())
            if self.path.startswith("/api/"):
                return self._json(404, {"error": "Not found"})
            return super().do_GET()

        def do_POST(self):
            path = self.path.split("?")[0]
            if path not in ("/api/check", "/api/complete", "/api/audit", "/api/suggest", "/api/recommend", "/api/offered", "/api/oscar", "/api/chat", "/api/pathways", "/api/threads", "/api/overview"):
                return self._json(404, {"error": "Not found"})
            cap = {"/api/audit": MAX_AUDIT, "/api/suggest": MAX_SUGGEST, "/api/recommend": MAX_SUGGEST, "/api/chat": MAX_SUGGEST, "/api/pathways": MAX_SUGGEST}.get(path, MAX_BODY)
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 < length <= cap:
                return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE if length > cap else 400,
                                  {"error": "Request body missing or too large."})
            try:
                if path == "/api/audit":
                    return self._json(200, app.audit(self.rfile.read(length), self.headers.get("Content-Type") or ""))
                body = json.loads(self.rfile.read(length))
                handler = {"/api/check": app.check, "/api/complete": app.complete, "/api/suggest": app.suggest,
                           "/api/recommend": app.recommend, "/api/offered": app.offered, "/api/oscar": app.live, "/api/chat": app.chat, "/api/pathways": app.pathways,
                           "/api/threads": app.threads, "/api/overview": app.overview}[path]
                return self._json(200, handler(body))
            except (ValueError, json.JSONDecodeError) as e:
                return self._json(400, {"error": str(e)})
            except OscarUnavailable as e:
                return self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": str(e)})
            except RuntimeError as e:  # e.g. pypdf not installed
                return self._json(500, {"error": str(e)})
            except Exception as e:  # pragma: no cover - surfaced to the UI
                self.log_error("check failed: %r", e)
                return self._json(500, {"error": "Internal error while checking the plan."})

        def log_message(self, fmt, *args):
            if os.environ.get("BUZZPLAN_QUIET") != "1":
                super().log_message(fmt, *args)

    return Handler


def serve(app: App, host: str = "127.0.0.1", port: int = 8000, open_browser: bool = False) -> None:
    try:
        httpd = ThreadingHTTPServer((host, port), make_handler(app))
    except OSError as e:
        raise SystemExit(f"Can't start BuzzPlan on {host}:{port} ({e.strerror or e}). "
                         f"Another program may be using that port: try --port {port + 1}.") from None
    url = f"http://{host}:{port}"
    print(f"BuzzPlan on {url}  (prereqs: {app.catalog.prereq_source}; "
          f"LLM summary: {app.client.name if app.client else 'off - set OPENAI_API_KEY'}; "
          f"live OSCAR check: {'on' if app.oscar else 'off'})")
    print("Press Ctrl+C to stop.", flush=True)
    if open_browser:
        import webbrowser
        threading.Timer(0.5, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
