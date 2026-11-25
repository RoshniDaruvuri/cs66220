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
"""
from __future__ import annotations

import math
import re
from typing import Iterable, Mapping, Optional, Sequence

from . import prereq
from .audit import codes_in_text
from .check import Block, Catalog, _completed_map, _fits_blocks, _internal_conflict, find_schedules

SEASONS = {"02": "Spring", "05": "Summer", "08": "Fall"}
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


def suggest_courses(catalog: Catalog, *, term: str, completed: object = (), in_progress: Sequence[str] = (),
                    registered: Sequence[Mapping] = (), requirements: Sequence[Mapping] = (),
                    notes: Sequence[str] = (), available: Optional[Iterable[str]] = None,
                    blocked: Sequence[Block] = (), target_credits: float = 15, credit_limit: float = 18,
                    max_courses: int = 6) -> dict:
    label = term_label(term)
    done = _completed_map(completed)
    current = [prereq.normalize_code(c) for c in in_progress]
    have = {**done, **{c: None for c in current}}
    taken = set(have)
    restricted = restricted_courses(notes)
    pool = set(catalog.offerings)
    if available is not None:
        pool &= {prereq.normalize_code(c) for c in available}

    def usable(code: str, respect_blocks: bool = True) -> list:
        off = catalog.offerings.get(code)
        if not off:
            return []
        return [o for o in off.options if not _internal_conflict(o) and (not respect_blocks or _fits_blocks(o, blocked))]

    def credits_of(code: str) -> float:
        off = catalog.offerings[code]
        return max(o[0].credits for o in off.options)

    picks: list[dict] = []
    choices: dict[str, list] = {}
    unfilled: list[dict] = []
    assumptions: list[str] = []
    total = 0.0

    def try_add(code: str, fixed: bool = False) -> Optional[str]:
        """None if added, else the reason it couldn't be. ``fixed`` (registered) courses ignore blocked times."""
        nonlocal total
        if len(picks) >= max_courses:
            return "course limit reached"
        opts = usable(code) or (usable(code, respect_blocks=False) if fixed else [])
        if not opts:
            return "no section fits your available times"
        cr = credits_of(code)
        if total + cr > credit_limit:
            return "over your credit limit"
        trial = {**choices, code: opts}
        if not find_schedules(trial, limit=1)[0]:
            return "conflicts with the other planned courses in every section combination"
        choices[code] = opts
        total += cr
        return None

    # 1. already registered for this term
    for r in registered:
        code = prereq.normalize_code(r["course"])
        if r.get("term") and r["term"] != label:
            taken.add(code)  # registered for a different term: don't plan it again
            continue
        taken.add(code)
        if code not in pool:
            unfilled.append({"requirement": code, "reason": f"Registered, but no supported {label} section was found in the timetable."})
            continue
        outside = not usable(code)
        why = try_add(code, fixed=True)
        if why:
            unfilled.append({"requirement": code, "reason": f"Registered, but {why}."})
        else:
            picks.append({"course": code, "title": catalog.title(code), "credits": credits_of(code),
                          "reason": f"Already registered for {label}", "requirement": None,
                          "note": "Meets outside your preferred times; kept because you're registered." if outside else None,
                          "outside_preferences": outside})

    # 2. candidate courses for each still-needed requirement
    reqs = []
    for r in requirements:
        options = list(dict.fromkeys(c for p in r.get("courses") or [] for c in _expand(p, pool)))
        unit, count = r.get("unit") or "classes", r.get("count") or 1
        need = math.ceil(count) if unit == "classes" else float(count)
        reqs.append({"name": r.get("name") or "Requirement", "options": options, "unit": unit, "need": need,
                     "met": 0, "skips": {}, "broad": any("X" in str(p) or "@" in str(p) for p in r.get("courses") or [])})

    wanted = {c for r in reqs for c in r["options"]}
    unlocks = {c: 0 for c in wanted}
    for c in wanted:
        for dep in prereq.leaves(catalog.prereqs.get(c)) if c in catalog.prereqs else ():
            if dep in unlocks and dep != c:
                unlocks[dep] += 1

    def candidates(r: dict) -> list[tuple]:
        out = []
        for c in r["options"]:
            if c in taken or c in choices:
                continue
            if c in restricted:
                r["skips"][c] = "ruled out by an advisor note"
                continue
            if c not in pool:
                r["skips"][c] = (f"not offered in {label} on the Atlanta campus" if c not in catalog.offerings else
                                 "has linked lab/recitation sections the calendar can't schedule yet; add it in OSCAR")
                continue
            res = prereq.evaluate(catalog.prereqs.get(c), have) if c in catalog.prereqs else {"status": "met", "missing": [], "assumptions": []}
            if res["status"] == "unmet":
                r["skips"][c] = "prerequisites not met: " + "; ".join(res["missing"])
                continue
            out.append(((res["status"] != "met", -unlocks.get(c, 0), c.split(" ")[-1], c), c, res))
        return sorted(out)

    # 3. one course per requirement per pass: specific rules before broad electives ("CS 4@"), then rules whose
    #    courses unlock other still-needed courses, then audit order
    order = sorted(range(len(reqs)), key=lambda i: (reqs[i]["broad"],
                                                    -max((unlocks.get(c, 0) for c in reqs[i]["options"]), default=0), i))
    progress = True
    while progress and total < target_credits and len(picks) < max_courses:
        progress = False
        for i in order:
            r = reqs[i]
            if r["met"] >= r["need"] or total >= target_credits:
                continue
            for _, c, res in candidates(r):
                why = try_add(c)
                if why:
                    r["skips"][c] = why
                    continue
                cr = credits_of(c)
                r["met"] += 1 if r["unit"] == "classes" else cr
                taken.add(c)
                note = "Prerequisite needs a manual check" if res["status"] == "unknown" else None
                relies = sorted(prereq.leaves(catalog.prereqs.get(c)) & set(current)) if c in catalog.prereqs else []
                if relies:
                    note = "Counts on passing " + ", ".join(relies) + " this term"
                assumptions += res["assumptions"]
                picks.append({"course": c, "title": catalog.title(c), "credits": cr, "reason": r["name"],
                              "requirement": r["name"], "note": note})
                progress = True
                break

    for r in reqs:
        if r["met"] >= r["need"]:
            continue
        open_options = candidates(r)
        if open_options and (total >= target_credits or len(picks) >= max_courses):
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

    return {"term": label, "picks": picks, "unfilled": unfilled, "credits": total, "target_credits": target_credits,
            "assumptions": sorted(set(assumptions)),
            "not_checked": ["seat availability", "major/level/class restrictions", "corequisites", "shared-credit rules"]}
