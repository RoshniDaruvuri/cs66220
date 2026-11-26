"""Live section checks against OSCAR (Georgia Tech's Banner class search: public, no login).

The timetable BuzzPlan plans with is the GT Scheduler feed, a periodic scrape of OSCAR. DegreeWorks lists
every course that *could* fill a requirement, whether or not it's offered, and the feed can lag behind
cancelled or added sections. So after planning, each planned course is looked up in OSCAR itself:

  * not listed for the term, or listed only on another campus  -> removed, and the plan is rebuilt without it
  * a section in the feed that OSCAR no longer lists             -> that section is removed, plan rebuilt
  * full, and the waitlist is full too                           -> replaced (kept if already registered)
  * open seats / full with waitlist room                         -> reported on the course (full courses stay,
                                                                    so the student can join the waitlist)

If OSCAR can't be reached, the plan stands on the feed and the result says so.
"""
from __future__ import annotations

import http.cookiejar
import json
import re
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Callable, Iterable, Mapping, Optional

from . import prereq
from .check import ATLANTA, Catalog
from .suggest import term_label

BANNER = "https://registration.banner.gatech.edu/StudentRegistrationSsb/ssb/"
USER_AGENT = "BuzzPlan-course-research/0.1 (CS 6220 class project)"
MAX_COURSES = 16
_CODE = re.compile(r"^[A-Z]{2,4} \d{4}[A-Z]?$")
WORKERS = 3  # Banner keeps search state per session, so each worker gets its own session


class OscarUnavailable(RuntimeError):
    pass


def _session(term: str, timeout: float):
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    op.addheaders = [("User-Agent", USER_AGENT)]
    op.open(BANNER + "term/search?mode=search", data=urllib.parse.urlencode({"term": term}).encode(), timeout=timeout).read()
    return op


def _search(op, term: str, code: str, timeout: float) -> list[dict]:
    subject, number = code.split(" ")
    op.open(BANNER + "classSearch/resetDataForm", data=b"", timeout=timeout).read()
    rows, offset = [], 0
    while True:
        q = urllib.parse.urlencode({"txt_subject": subject, "txt_courseNumber": number, "txt_term": term,
                                    "pageOffset": offset, "pageMaxSize": 100})
        d = json.loads(op.open(BANNER + "searchResults/searchResults?" + q, timeout=timeout).read())
        if not d.get("success", True):
            raise OscarUnavailable("OSCAR class search returned an error.")
        page = d.get("data") or []
        # the number search is a prefix match on some terms; keep the exact course only
        rows += [r for r in page if r.get("subject") == subject and r.get("courseNumber") == number]
        offset += len(page)
        if not page or offset >= (d.get("totalCount") or 0):
            return rows


def banner_fetch(term: str, codes: list[str], timeout: float = 15) -> dict[str, list[dict]]:
    """Raw OSCAR section rows for each course, a few sessions in parallel."""
    chunks = [codes[i::WORKERS] for i in range(WORKERS) if codes[i::WORKERS]]

    def run(chunk):
        op = _session(term, timeout)
        return {c: _search(op, term, c, timeout) for c in chunk}

    out: dict[str, list[dict]] = {}
    try:
        with ThreadPoolExecutor(len(chunks) or 1) as ex:
            for part in ex.map(run, chunks):
                out.update(part)
    except OscarUnavailable:
        raise
    except Exception as e:  # network, timeout, HTML error page instead of JSON
        raise OscarUnavailable(f"Couldn't reach OSCAR ({type(e).__name__}).") from e
    return out


class Oscar:
    """Cached live lookups for one term. ``fetch(term, codes) -> {code: rows}`` is replaceable for tests."""

    def __init__(self, term: str, ttl: float = 300, fetch: Callable[[str, list[str]], Mapping[str, list]] = banner_fetch):
        self.term, self.ttl, self.fetch = term, ttl, fetch
        self._cache: dict[str, tuple[float, list[dict]]] = {}
        self._lock = threading.Lock()

    def sections(self, codes: Iterable[str]) -> tuple[dict[str, list[dict]], float]:
        """Rows per course and when the oldest of them was fetched (epoch seconds)."""
        codes = [c for c in dict.fromkeys(prereq.normalize_code(c) for c in codes) if _CODE.match(c)][:MAX_COURSES]
        now = time.time()
        with self._lock:
            missing = [c for c in codes if c not in self._cache or now - self._cache[c][0] > self.ttl]
            if missing:
                got = self.fetch(self.term, missing)
                for c in missing:
                    self._cache[c] = (now, list(got.get(c) or []))
            return {c: self._cache[c][1] for c in codes}, min((self._cache[c][0] for c in codes), default=now)


def summarize(catalog: Catalog, code: str, rows: list[dict], label: str) -> dict:
    """One course's live status, compared with the sections BuzzPlan planned from."""
    here = [r for r in rows if r.get("campusDescription") == (catalog.campus or ATLANTA)]
    primary = [r for r in here if (r.get("creditHours") if r.get("creditHours") is not None else 1) > 0] or here
    seats = sum(max(0, r.get("seatsAvailable") or 0) for r in primary)
    wait = sum(max(0, r.get("waitAvailable") or 0) for r in primary)
    live_crns = {str(r.get("courseReferenceNumber")) for r in here}
    off = catalog.offerings.get(code)
    feed_crns = {s.crn for o in off.options for s in o} if off else set()
    cancelled = sorted(feed_crns - live_crns) if here else []
    out = {"course": code, "sections": len(primary), "seats": seats, "waitlist": wait, "cancelled_crns": cancelled,
           "campuses": sorted({r.get("campusDescription", "").rstrip(" *") for r in rows} - {""})}
    if not rows:
        out["status"], out["label"] = "not_listed", f"Not listed in OSCAR for {label}"
    elif not here:
        out["status"] = "elsewhere"
        out["label"] = f"Only offered {' / '.join(out['campuses'])} in {label}, not on the Atlanta campus"
    elif seats > 0:
        out["status"] = "open"
        out["label"] = f"{seats} seat{'s' if seats != 1 else ''} open across {len(primary)} section{'s' if len(primary) != 1 else ''}"
    elif wait > 0:
        out["status"], out["label"] = "full", f"Full · {wait} waitlist spot{'s' if wait != 1 else ''} left"
    else:
        out["status"], out["label"] = "closed", "Full, and the waitlist is full"
    if cancelled:
        out["note"] = f"{len(cancelled)} section{'s' if len(cancelled) != 1 else ''} in BuzzPlan's timetable copy {'are' if len(cancelled) != 1 else 'is'} no longer in OSCAR (CRN {', '.join(cancelled)})"
    return out


def _picks(result: dict) -> list[dict]:
    return [p for c in result.get("combos") or [result] for p in c.get("picks", c.get("courses", []))]


def plan_with_oscar(run: Callable[[dict, set], dict], catalog: Catalog, oscar: Optional[Oscar], rounds: int = 3) -> dict:
    """Run a planner, check its picks in OSCAR, and re-run without anything OSCAR doesn't list.

    ``run(unavailable, cancelled_crns)`` returns a /api/suggest or /api/recommend result.
    """
    unavailable: dict[str, str] = {}
    cancelled: set[str] = set()
    result = run(unavailable, cancelled)
    if oscar is None:
        return result
    label = term_label(oscar.term)
    live: dict[str, dict] = {}
    for n in range(rounds):
        codes = [p["course"] for p in _picks(result)]
        try:
            rows, fetched = oscar.sections(codes)
        except OscarUnavailable as e:
            result["oscar"] = {"ok": False, "error": str(e), "removed": unavailable}
            return result
        live = {c: summarize(catalog, c, r, label) for c, r in rows.items()}
        registered = {p["course"] for p in _picks(result) if p.get("registered")}
        gone = {c: s["label"] for c, s in live.items() if c not in unavailable and (
            s["status"] in ("not_listed", "elsewhere") or s["status"] == "closed" and c not in registered)}  # no way to get in
        dead = {crn for s in live.values() if s["status"] not in ("not_listed", "elsewhere") for crn in s["cancelled_crns"]} - cancelled
        if not gone and not dead or n == rounds - 1:
            break
        unavailable.update(gone)
        cancelled |= dead
        result = run(unavailable, cancelled)
    for p in _picks(result):
        if p["course"] in live:
            p["oscar"] = live[p["course"]]
    result["oscar"] = {"ok": True, "checked_at": datetime.fromtimestamp(fetched, timezone.utc).isoformat(timespec="seconds"),
                       "removed": unavailable, "cancelled_crns": sorted(cancelled)}
    return result


def offered_status(catalog: Catalog, patterns: Iterable[str]) -> dict[str, dict]:
    """Timetable-based status for DegreeWorks course patterns (no network): which options have sections."""
    out = {}
    for p in patterns:
        code = prereq.normalize_code(p)
        num = code.split(" ")[-1]
        if "X" in num:
            rx = re.compile("^" + re.escape(code).replace("X", r"\d") + "$")
            offered = sorted(c for c in catalog.offerings if rx.match(c))
            elsewhere = {c: v for c, v in catalog.elsewhere.items() if rx.match(c)}
        else:
            offered = [code] if code in catalog.offerings else []
            elsewhere = {code: catalog.elsewhere[code]} if code in catalog.elsewhere else {}
        out[p] = {"offered": offered, "elsewhere": elsewhere}
    return out
