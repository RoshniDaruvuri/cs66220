"""Pick next term's courses from an imported DegreeWorks audit. Deterministic; the planner then ranks schedules.

Order of work:
  1. Keep courses the student is already registered for in the planning term.
  2. Walk the "Still needed" requirements (DegreeWorks already nets out completed and in-progress courses)
     and fill them with courses that are offered, not already taken or registered, not restricted by an
     advisor note, and whose prerequisites are met by completed + in-progress courses.
  3. Fill specific rules before broad electives ("CS 4@"). Within a rule, prefer courses that unlock other
     still-needed courses, then lower course numbers. Requirements get one course per pass, so a long degree
     spreads across requirements instead of finishing one block first.
  4. Only add a course if a conflict-free section combination still exists, avoiding blocked times.
  5. Stop at the credit target.
Everything skipped is reported with a reason, so the student knows why a requirement wasn't planned.

``PlanBuilder`` holds that state so other planners (``interests.py``) can propose courses in a different order
and still get every check above.
"""
from __future__ import annotations

import math
import re
from typing import Iterable, Mapping, Optional, Sequence, Union

from . import prereq
from .audit import codes_in_text
from .check import Block, Catalog, _completed_map, _fits_blocks, _internal_conflict, find_schedules

SEASONS = {"02": "Spring", "05": "Summer", "08": "Fall"}
NOT_CHECKED = ["seat availability", "major/level/class restrictions", "corequisites", "shared-credit rules"]
_RESTRICT = re.compile(r"\b(cannot|can't|can not|may not|must not|not (?:be )?(?:take|taken|allowed|eligible|count|used)|"
                       r"excluded|ineligible|do not)\b", re.I)


def term_label(term: str) -> str:
    """'202702' -> 'Spring 2027'."""
    return f"{SEASONS.get(term[4:], term[4:])} {term[:4]}"


def restricted_courses(notes: Iterable[str]) -> dict[str, str]:
    """Courses named in a note that says the student can't take or count them."""
    out: dict[str, str] = {}
    for note in notes:
        if _RESTRICT.search(note):
            for c in codes_in_text(note):
                out.setdefault(c, note)
    return out


def _expand(pattern: str, offered: Iterable[str]) -> list[str]:
    code = prereq.normalize_code(pattern)
    if "X" not in code.split(" ")[-1]:
        return [code]
    rx = re.compile("^" + re.escape(code).replace("X", r"\d") + "$")
    return sorted(c for c in offered if rx.match(c))


class PlanBuilder:
    """One proposed term. Registered courses are added on construction; requirements are filled by ``fill``
    (default order) or ``add`` (a course chosen elsewhere, e.g. by an LLM)."""

    def __init__(self, catalog: Catalog, *, term: str, completed: object = (), in_progress: Sequence[str] = (),
                 registered: Sequence[Mapping] = (), requirements: Sequence[Mapping] = (), notes: Sequence[str] = (),
                 available: Union[Iterable[str], Mapping[str, Iterable[Iterable[str]]], None] = None, buffer: int = 0, blocked: Sequence[Block] = (), credit_limit: float = 18,
                 max_courses: int = 6, unavailable: Mapping[str, str] = {}, cancelled_crns: Iterable[str] = ()):
        # available: what the browser's calendar can schedule, as course codes or {course: [[CRN, lab CRN], ...]}.
        # With CRNs, courses are only picked if the calendar can place them; buffer is the travel time it keeps free.
        # unavailable: {course: reason} found by a live OSCAR check; cancelled_crns: sections OSCAR no longer lists
        self.catalog, self.blocked, self.buffer = catalog, blocked, buffer
        self.units = ({prereq.normalize_code(c): {frozenset(u) for u in units} for c, units in available.items()}
                      if isinstance(available, Mapping) else None)
        self.credit_limit, self.max_courses = credit_limit, max_courses
        self.label = term_label(term)
        done = _completed_map(completed)
        self.current = [prereq.normalize_code(c) for c in in_progress]
        self.have = {**done, **{c: None for c in self.current}}
        self.taken = set(self.have)
        self.restricted = restricted_courses(notes)
        self.pool = set(catalog.offerings)
        if available is not None:
            self.pool &= {prereq.normalize_code(c) for c in available}
        self.unavailable = {prereq.normalize_code(c): why for c, why in unavailable.items()}
        self.pool -= set(self.unavailable)
        self.cancelled = set(cancelled_crns)
        self.picks: list[dict] = []
        self.choices: dict[str, list] = {}
        self.unfilled: list[dict] = []
        self.assumptions: list[str] = []
        self.total = 0.0

        for r in registered:  # 1. already registered for this term
            code = prereq.normalize_code(r["course"])
            self.taken.add(code)
            if r.get("term") and r["term"] != self.label:
                continue  # registered for a different term: don't plan it again
            if code in self.unavailable:
                self.unfilled.append({"requirement": code, "reason": f"Registered, but OSCAR says: {self.unavailable[code]}. Check your registration."})
                continue
            if code not in self.pool:
                self.unfilled.append({"requirement": code, "reason": f"Registered, but no supported {self.label} section was found in the timetable."})
                continue
            outside = not self.usable(code)
            why = self.try_add(code, fixed=True)
            if why:
                self.unfilled.append({"requirement": code, "reason": f"Registered, but {why}."})
            else:
                self.picks.append({"course": code, "title": catalog.title(code), "credits": self.credits_of(code),
                                   "reason": f"Already registered for {self.label}", "requirement": None, "registered": True,
                                   "note": "Meets outside your preferred times; kept because you're registered." if outside else None,
                                   "outside_preferences": outside})

        self.reqs = []  # 2. candidate courses for each still-needed requirement
        for r in requirements:
            options = list(dict.fromkeys(c for p in r.get("courses") or [] for c in _expand(p, self.pool)))
            unit, count = r.get("unit") or "classes", r.get("count") or 1
            need = math.ceil(count) if unit == "classes" else float(count)
            self.reqs.append({"name": r.get("name") or "Requirement", "options": options, "unit": unit, "need": need,
                              "met": 0, "skips": {}, "broad": any("X" in str(p) or "@" in str(p) for p in r.get("courses") or [])})
        wanted = {c for r in self.reqs for c in r["options"]}
        self.unlocks = {c: 0 for c in wanted}
        for c in wanted:
            for dep in prereq.leaves(catalog.prereqs.get(c)) if c in catalog.prereqs else ():
                if dep in self.unlocks and dep != c:
                    self.unlocks[dep] += 1

    # ------------------------------------------------------------------ checks
    def usable(self, code: str, respect_blocks: bool = True) -> list:
        off = self.catalog.offerings.get(code)
        if not off:
            return []
        return [o for o in off.options if not _internal_conflict(o) and (not respect_blocks or _fits_blocks(o, self.blocked))
                and (self.units is None or frozenset(s.crn for s in o) in self.units.get(code, ()))
                and not any(s.crn in self.cancelled for s in o)]

    def not_offered(self, c: str) -> str:
        if c in self.catalog.elsewhere:
            return f"only offered {' / '.join(self.catalog.elsewhere[c])} in {self.label}, not on the Atlanta campus"
        if c not in self.catalog.offerings:
            return f"not offered in {self.label}"
        return "has sections or labs the calendar can't schedule (no set times, or labs it can't match to a lecture); add it in OSCAR"

    def outside_times(self, code: str) -> str:
        """Why no section fits, naming the smallest set of times the student would have to free up."""
        blocks = [b.as_meeting() for b in self.blocked]
        clashes = [[m.describe() for s in o for m in s.meetings if any(m.overlaps(b) for b in blocks)]
                   for o in self.usable(code, respect_blocks=False)]
        if not clashes:
            return "no section fits your available times"
        return "no section fits your available times; the closest one also needs " + " and ".join(dict.fromkeys(min(clashes, key=len)))

    def credits_of(self, code: str) -> float:
        return max(o[0].credits for o in self.catalog.offerings[code].options)

    def try_add(self, code: str, fixed: bool = False) -> Optional[str]:
        """None if added, else the reason it couldn't be. ``fixed`` (registered) courses ignore blocked times."""
        if len(self.picks) >= self.max_courses:
            return "course limit reached"
        opts = self.usable(code) or (self.usable(code, respect_blocks=False) if fixed else [])
        if not opts:
            return self.outside_times(code)
        cr = self.credits_of(code)
        if self.total + cr > self.credit_limit:
            return "over your credit limit"
        if not find_schedules({**self.choices, code: opts}, limit=1, buffer=self.buffer)[0]:
            return "conflicts with the other planned courses in every section combination"
        self.choices[code] = opts
        self.total += cr
        return None

    def candidates(self, r: dict) -> list[tuple[str, dict]]:
        """Eligible, not-yet-planned options for a requirement in default order; records why others were skipped."""
        out = []
        for c in r["options"]:
            if c in self.taken or c in self.choices:
                continue
            if c in self.restricted:
                r["skips"][c] = "ruled out by an advisor note"
                continue
            if c in self.unavailable:
                r["skips"][c] = self.unavailable[c][:1].lower() + self.unavailable[c][1:] + " (checked live)"
                continue
            if c not in self.pool:
                r["skips"][c] = self.not_offered(c)
                continue
            res = (prereq.evaluate(self.catalog.prereqs.get(c), self.have) if c in self.catalog.prereqs
                   else {"status": "met", "missing": [], "assumptions": []})
            if res["status"] == "unmet":
                r["skips"][c] = "prerequisites not met: " + "; ".join(res["missing"])
                continue
            out.append(((res["status"] != "met", -self.unlocks.get(c, 0), c.split(" ")[-1], c), c, res))
        return [(c, res) for _, c, res in sorted(out)]

    def open_requirements(self) -> list[dict]:
        return [r for r in self.reqs if r["met"] < r["need"]]

    # ------------------------------------------------------------------ adding
    def _record(self, r: dict, c: str, res: dict, why: Optional[str] = None) -> None:
        cr = self.credits_of(c)
        r["met"] += 1 if r["unit"] == "classes" else cr
        self.taken.add(c)
        note = "Prerequisite needs a manual check" if res["status"] == "unknown" else None
        relies = sorted(prereq.leaves(self.catalog.prereqs.get(c)) & set(self.current)) if c in self.catalog.prereqs else []
        if relies:
            note = "Counts on passing " + ", ".join(relies) + " this term"
        self.assumptions += res["assumptions"]
        self.picks.append({"course": c, "title": self.catalog.title(c), "credits": cr, "reason": r["name"],
                           "requirement": r["name"], "note": note, "why": why})

    def add(self, code: str, requirement: Optional[str] = None, why: Optional[str] = None) -> Optional[str]:
        """Add a specific course toward ``requirement`` (or the first open one it fits). None, or why it can't be."""
        code = prereq.normalize_code(code)
        fits = [r for r in self.open_requirements() if code in r["options"]]
        if not fits:
            return "doesn't fill any remaining requirement"
        fits.sort(key=lambda r: r["name"] != requirement)
        for r in fits:
            eligible = dict(self.candidates(r))
            if code in eligible:
                reason = self.try_add(code)
                if reason:
                    return reason
                self._record(r, code, eligible[code], why)
                return None
        return fits[0]["skips"].get(code, "not eligible")

    def fill(self, target_credits: float, score: Optional[Mapping[str, float]] = None, why: Optional[Mapping[str, str]] = None,
             deep: bool = False) -> None:
        """3. One course per requirement per pass until the credit target. ``score`` (higher first) reorders choices
        and requirements, e.g. by interest; ties keep the default order. ``deep`` keeps taking scored (matching)
        courses from a requirement before moving to the next, e.g. two security electives instead of one."""
        score = score or {}
        best = lambda r: max((score.get(c, 0) for c in r["options"]), default=0)
        order = sorted(range(len(self.reqs)), key=lambda i: (-best(self.reqs[i]), self.reqs[i]["broad"],
                                                             -max((self.unlocks.get(c, 0) for c in self.reqs[i]["options"]), default=0), i))
        progress = True
        while progress and self.total < target_credits and len(self.picks) < self.max_courses:
            progress = False
            for i in order:
                r = self.reqs[i]
                if r["met"] >= r["need"] or self.total >= target_credits:
                    continue
                cands = self.candidates(r)
                cands.sort(key=lambda cr: -score.get(cr[0], 0))  # stable: default order breaks ties
                for c, res in cands:
                    if r["met"] >= r["need"] or self.total >= target_credits:
                        break
                    if deep and r["met"] and score.get(c, 0) <= 0:
                        break  # only keep going within a requirement while courses match
                    reason = self.try_add(c)
                    if reason:
                        r["skips"][c] = reason
                        continue
                    self._record(r, c, res, (why or {}).get(c))
                    progress = True
                    if not (deep and score.get(c, 0) > 0):
                        break

    # ------------------------------------------------------------------ result
    def result(self, target_credits: float) -> dict:
        unfilled = list(self.unfilled)
        for r in self.reqs:
            if r["met"] >= r["need"]:
                continue
            untried = any(c not in r["skips"] for c, _ in self.candidates(r))  # the rest have a more useful reason
            if untried and (self.total >= target_credits or len(self.picks) >= self.max_courses):
                reason = "Credit target reached; plan this in a later term."
            elif not r["options"]:
                reason = "No matching courses were found for this rule."
            elif r["skips"]:
                grouped: dict[str, list[str]] = {}
                for c, why in r["skips"].items():
                    grouped.setdefault(why, []).append(c)
                reason = " ".join(f"{', '.join(cs)}: {why}." for why, cs in grouped.items())
            else:
                reason = "Every option is already completed, in progress or registered."
            if r["met"]:
                unit = "classes" if r["unit"] == "classes" else "credits"
                reason = f"Partly planned ({r['met']:g} of {r['need']:g} {unit}). " + reason
            unfilled.append({"requirement": r["name"], "reason": reason})
        return {"term": self.label, "picks": self.picks, "unfilled": unfilled, "credits": self.total,
                "target_credits": target_credits, "assumptions": sorted(set(self.assumptions)), "not_checked": NOT_CHECKED}


def suggest_courses(catalog: Catalog, *, target_credits: float = 15, **kw) -> dict:
    """Fastest progress through the audit's remaining requirements (see module docstring)."""
    plan = PlanBuilder(catalog, **kw)
    plan.fill(target_credits)
    return plan.result(target_credits)
