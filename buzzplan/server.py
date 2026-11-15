"""Tiny standard-library backend: serves ``dist/`` and the Check-mode API.

    GET  /api/health  -> {"ok": true, "llm": <model or null>, "prereq_source": ..., "feed_updated": ...}
    POST /api/check   -> check_plan(...) result plus "summary" and "summary_source"

POST body::

    {"plan": ["CS 3510", "CS 2110"], "completed": ["CS 1332"] | {"CS 1332": "B"},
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

from .check import Block, Catalog, check_plan, fallback_summary, parse_block, summarize
from .llm import LLMClient
from .tier2 import complete_plan, match_requirements

DIST = Path(__file__).resolve().parent.parent / "dist"
MAX_BODY = 64 * 1024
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
    limit = body.get("credit_limit", 18)
    if limit is not None and (not isinstance(limit, (int, float)) or isinstance(limit, bool) or not 0 < limit <= 30):
        raise ValueError("'credit_limit' must be a number between 1 and 30, or null.")
    blocks: list[Block] = []
    for b in body.get("blocked", []) or []:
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
    return {"plan": plan, "completed": completed, "credit_limit": limit, "blocked": blocks}


class App:
    def __init__(self, catalog: Catalog, client: Optional[LLMClient] = None, dist: Path = DIST):
        self.catalog = catalog
        self.client = client
        self.dist = dist
        self._llm_lock = threading.Lock()

    def health(self) -> dict:
        return {"ok": True, "llm": self.client.name if self.client else None,
                "prereq_source": self.catalog.prereq_source, "feed_updated": self.catalog.feed_updated}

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
            if path not in ("/api/check", "/api/complete"):
                return self._json(404, {"error": "Not found"})
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = -1
            if not 0 < length <= MAX_BODY:
                return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE if length > MAX_BODY else 400,
                                  {"error": "Request body missing or too large."})
            try:
                body = json.loads(self.rfile.read(length))
                return self._json(200, app.check(body) if path == "/api/check" else app.complete(body))
            except (ValueError, json.JSONDecodeError) as e:
                return self._json(400, {"error": str(e)})
            except Exception as e:  # pragma: no cover - surfaced to the UI
                self.log_error("check failed: %r", e)
                return self._json(500, {"error": "Internal error while checking the plan."})

        def log_message(self, fmt, *args):
            if os.environ.get("BUZZPLAN_QUIET") != "1":
                super().log_message(fmt, *args)

    return Handler


def serve(app: App, host: str = "127.0.0.1", port: int = 8000) -> None:
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    print(f"BuzzPlan on http://{host}:{port}  (prereqs: {app.catalog.prereq_source}; "
          f"LLM summary: {app.client.name if app.client else 'off - set OPENAI_API_KEY'})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
