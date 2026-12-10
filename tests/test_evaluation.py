"""The evaluation's checker must reject bad schedules, or its 100% means nothing. Uses the bundled timetable."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "experiments"))

from evaluation import CHECKS, FEED, OSCAR_KEY, Checker  # noqa: E402
from synthetic_profiles import PROFILES, audit_text, still_needed  # noqa: E402

from buzzplan.audit import parse_audit, planning_record  # noqa: E402

PREFS = {"earliest": 0, "latest": 1440, "freeDay": -1, "gapWeight": "balanced", "buffer": 10}


@pytest.fixture(scope="module")
def checker():
    return Checker(json.loads(FEED.read_text()), [json.loads(l) for l in OSCAR_KEY.read_text().splitlines()])


def profile(pid, **changes):
    return {**next(p for p in PROFILES if p["id"] == pid), **changes}


def crn(checker, course, pick=lambda s: s["credits"] > 0):
    return next(s["crn"] for s in checker.atlanta[course] if pick(s))


def plan(checker, *courses):
    """One conflict-free section per course (courses without labs)."""
    chosen = []
    for c in courses:
        clash = lambda s: any(a[0] == b[0] and a[1] < b[2] + 10 and b[1] < a[2] + 10
                              for o in chosen for a in o["times"] for b in s["times"])
        chosen.append(next(s for s in checker.atlanta[c] if not clash(s)))
    return list(courses), [s["crn"] for s in chosen]


def test_valid_schedule_passes(checker):
    assert checker.violations(profile("P10"), *plan(checker, "CS 3600", "CS 4641"), PREFS) == set()


def test_every_kind_of_fault_is_caught(checker):
    junior = profile("P10")
    good, crns = plan(checker, "CS 3600", "CS 4641")
    heavy = ["CS 3600", "CS 4641", "CS 4649", "CS 4644", "CS 4263", "CS 4725", "CS 4240"]  # 21 credits
    ai = checker.atlanta["CS 3600"][0]
    clash = next(s for c in checker.atlanta if c != "CS 3600" for s in checker.atlanta[c]
                 if any(a[0] == b[0] and a[1] < b[2] and b[1] < a[2] for a in ai["times"] for b in s["times"]))
    cases = {
        "requirement": (junior, *plan(checker, "ENGL 1102"), PREFS),
        "prerequisite": (profile("P06"), *plan(checker, "CS 4650"), PREFS),  # needs CS 3510
        "credits": (junior, heavy, [crn(checker, c) for c in heavy], PREFS),
        "offered": (junior, good, ["00000", crns[1]], PREFS),
        "conflict": (junior, ["CS 3600", clash["course"]], [ai["crn"], clash["crn"]], PREFS),
        "preference": (junior, good, crns, {**PREFS, "freeDay": ai["times"][0][0]}),
        "already taken": (profile("P10", completed={**junior["completed"], "CS 4641": "B"}), good, crns, PREFS),
        "advisor note": (profile("P10", forbidden=["CS 4641"]), good, crns, PREFS),
        "missing lab": (profile("P06"), ["CS 2200"], [crn(checker, "CS 2200")], PREFS),
    }
    assert set(cases) == set(CHECKS)
    for fault, args in cases.items():
        assert fault in checker.violations(*args), fault


def test_grade_minimums(checker):
    assert checker.prereqs_met("CS 3600", profile("P06"))
    assert not checker.prereqs_met("CS 3600", profile("P17"))  # D in CS 1332, needs a C


def test_rules_cannot_be_double_counted(checker):
    senior = profile("P16")  # needs 12 elective credits or fewer, nothing else that these courses fill
    left = sum(r["count"] for r in still_needed(senior) if r["unit"] == "credits")
    electives = [c for c in checker.atlanta if c.startswith("CS 4") and len(c) == 7][: left // 3 + 2]
    assert not checker.fills_rules(senior, electives)


def test_audit_parser_reads_every_profile_back():
    for p in PROFILES:
        rec = planning_record(parse_audit(audit_text(p)))
        assert rec["completed"] == p["completed"]
        assert sorted(rec["in_progress"]) == sorted(p["in_progress"]) and rec["registered"] == p["registered"]
        assert rec["still_needed"] == still_needed(p)
