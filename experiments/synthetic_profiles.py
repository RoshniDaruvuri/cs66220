"""20 synthetic Georgia Tech CS students for the evaluation. Nobody here is real.

Each profile is a transcript plus preferences. ``still_needed`` works out the remaining degree rules, and
``audit_text`` writes them as a DegreeWorks-style page, so the evaluation goes through BuzzPlan's real audit parser.
The degree rules are modelled on data/samples/fictional_bscs_audit.txt and data/thread_groups.json. They are a
simplified CS degree, not an official one.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GROUPS = {g["name"]: g["courses"] for g in json.loads((ROOT / "data" / "thread_groups.json").read_text())["groups"]}
AI_GROUP, SECURITY_GROUP = GROUPS["Approaches to Intelligence"], GROUPS["Society and Systems"]

# (rule name, how many, unit, options). "CS 4XXX" means any 4000-level CS course.
CORE = [
    ("Intro Programming", 1, "classes", ["CS 1301"]),
    ("Object Oriented Programming", 1, "classes", ["CS 1331"]),
    ("Data Structures", 1, "classes", ["CS 1332"]),
    ("Discrete Math", 1, "classes", ["CS 2050", "CS 2051"]),
    ("Computer Organization", 1, "classes", ["CS 2110"]),
    ("Objects and Design", 1, "classes", ["CS 2340"]),
    ("Systems", 1, "classes", ["CS 2200"]),
    ("Theory", 1, "classes", ["CS 3510", "CS 3511"]),
    ("Differential Calculus", 1, "classes", ["MATH 1551"]),
    ("Integral Calculus", 1, "classes", ["MATH 1552"]),
    ("Linear Algebra", 1, "classes", ["MATH 1554"]),
    ("Multivariable Calculus", 1, "classes", ["MATH 2550", "MATH 2551"]),
    ("Combinatorics", 1, "classes", ["MATH 3012", "MATH 3022"]),
    ("Probability", 1, "classes", ["MATH 3215", "MATH 3670", "ISYE 3770"]),
    ("Composition One", 1, "classes", ["ENGL 1101"]),
    ("Composition Two", 1, "classes", ["ENGL 1102"]),
    ("Intelligence Core", 1, "classes", ["CS 3600"]),
]
DEGREES = {
    "ai-security": CORE + [
        ("Approaches to Intelligence", 3, "classes", AI_GROUP),
        ("Society and Systems", 3, "classes", SECURITY_GROUP),
        ("Free Electives", 6, "credits", ["CS 4XXX"]),
    ],
    "ai-people": CORE + [
        ("Intelligence Pick One", 1, "classes", ["CS 4641", "CS 4644", "CS 4650"]),
        ("People Core", 1, "classes", ["CS 3750", "PSYC 2015"]),
        ("Free Electives", 12, "credits", ["CS 4XXX"]),
    ],
}

# Transcripts by stage: (completed, in progress in Fall 2026). Each stage builds on the previous one.
_S1 = ["CS 1301", "MATH 1551", "ENGL 1101"]
_S2 = _S1 + ["CS 1331", "MATH 1552", "ENGL 1102"]
_S3 = _S2 + ["CS 1332", "CS 2050", "CS 2110", "MATH 1554"]
_S4 = _S3 + ["CS 2340", "CS 2200", "MATH 2550"]
_S5 = _S4 + ["CS 3510", "MATH 3012", "CS 3600", "ISYE 3770"]
STAGES = {
    "first-year": (_S1, ["CS 1331", "MATH 1552"]),
    "early sophomore": (_S2, ["CS 1332", "CS 2050", "MATH 1554"]),
    "late sophomore": (_S3, ["CS 2340", "MATH 2550"]),
    "junior": (_S4, ["CS 3510", "MATH 3012"]),
    "senior": (_S5, ["CS 4641"]),
}
CREDITS = {"CS 2110": 4, "CS 2200": 4, "MATH 1551": 2, "MATH 1552": 4, "MATH 1554": 4, "MATH 2550": 2}
AI = {"goals": ["ML / AI engineer"], "subjects": ["Machine learning", "Artificial intelligence"], "notes": ""}
SECURITY = {"goals": ["Security engineer"], "subjects": ["Security & privacy"], "notes": ""}
# interest -> (what the student tells BuzzPlan, the catalog's own course group used to judge the result)
INTEREST_GROUPS = {"ai": (AI, AI_GROUP), "security": (SECURITY, SECURITY_GROUP)}


def _p(pid, stage, degree="ai-security", *, earliest=480, latest=1080, free_day=-1, pace="balanced", interest=None,
       target=15, grades=None, registered=(), note="", forbidden=(), case="typical"):
    done, now = STAGES[stage]
    return {
        "id": pid, "stage": stage, "degree": degree, "case": case,
        "completed": {c: (grades or {}).get(c, "B") for c in done},
        "in_progress": list(now), "registered": list(registered),
        "note": note, "forbidden": list(forbidden), "interest": interest, "target_credits": target,
        "prefs": {"earliest": earliest, "latest": latest, "freeDay": free_day, "gapWeight": pace, "buffer": 10},
    }


# Times are minutes after midnight (600 = 10:00 AM). free_day: 0 = Monday ... 4 = Friday, -1 = no preference.
PROFILES = [
    _p("P01", "first-year", earliest=600),
    _p("P02", "first-year", "ai-people", free_day=4, target=12),
    _p("P03", "early sophomore", free_day=4),
    _p("P04", "early sophomore", "ai-people", earliest=600, latest=960),
    _p("P05", "early sophomore", pace="compact", target=12),
    _p("P06", "late sophomore", interest="ai", earliest=540),
    _p("P07", "late sophomore", interest="security", free_day=4),
    _p("P08", "late sophomore", "ai-people", interest="ai", earliest=600, pace="compact"),
    _p("P09", "late sophomore", latest=900, target=12),
    _p("P10", "junior", interest="ai", free_day=4),
    _p("P11", "junior", interest="security", earliest=600),
    _p("P12", "junior", "ai-people", interest="ai", latest=960),
    _p("P13", "junior", interest="security", earliest=540, latest=1020, free_day=0, target=12),
    _p("P14", "senior", interest="ai", earliest=660, target=12),
    _p("P15", "senior", interest="security", free_day=2),
    _p("P16", "senior", "ai-people", interest="security", pace="compact", target=9),
    # Edge cases
    _p("P17", "late sophomore", interest="ai", grades={"CS 1332": "D"}, case="grade too low for prerequisites"),
    _p("P18", "junior", interest="ai", forbidden=["CS 4641", "CS 4725"],
       note="Student may not take CS 4641 or CS 4725 this year.", case="advisor note rules courses out"),
    _p("P19", "junior", interest="security", registered=["CS 4263"], earliest=540, case="already registered for a course"),
    _p("P20", "junior", "ai-people", earliest=660, latest=900, free_day=4, case="very narrow availability"),
]


def matches(option: str, course: str) -> bool:
    return re.fullmatch(option.replace("X", r"\d"), course) is not None


def still_needed(profile: dict) -> list[dict]:
    """Degree rules left after completed, in-progress and registered courses. Each course counts once, in rule order."""
    unused = {c: CREDITS.get(c, 3) for c in [*profile["completed"], *profile["in_progress"], *profile["registered"]]}
    out = []
    for name, need, unit, options in DEGREES[profile["degree"]]:
        left = need
        for c in list(unused):
            if left > 0 and any(matches(o, c) for o in options):
                left -= 1 if unit == "classes" else unused[c]
                del unused[c]
        if left > 0:
            out.append({"name": name, "count": left, "unit": unit, "courses": options})
    return out


def _rule(r: dict) -> str:
    noun = "Credits" if r["unit"] == "credits" else "Class" if r["count"] == 1 else "Classes"
    return f"{r['count']} {noun} in " + " or ".join(c.replace("XXX", "@") for c in r["courses"])


def audit_text(profile: dict) -> str:
    """The profile as text copied from a DegreeWorks page."""
    rules = DEGREES[profile["degree"]]

    def row(code: str, grade: str, term: str) -> str:
        label = next((name for name, _, _, options in rules if any(matches(o, code) for o in options)), "Other")
        credits = CREDITS.get(code, 3)
        shown = f"({credits})" if grade == "IP" else credits
        return f"{label} {code} Course Title {grade} {shown} {term}"

    rows = [row(c, g, "Spring 2026") for c, g in profile["completed"].items()]
    rows += [row(c, "IP", "Fall 2026") for c in profile["in_progress"]]
    rows += [row(c, "IP", "Spring 2027") for c in profile["registered"]]
    rows += [f"{r['name']} Still needed: {_rule(r)}" for r in still_needed(profile)]
    notes = []
    if profile["note"]:
        notes = ["Notes", "Description Created on Created by", f"{profile['note']} 09/01/2026 Advisor, Sample"]
    return "\n".join([
        "Georgia Tech", "Student name Synthetic, Student", "Degree BS in Computer Science",
        "Audit date 11/10/2026  10:00 AM", "BSCS - Major Requirements INCOMPLETE", "Catalog year:  2025-2026 GPA: 3.00",
        "Course Title Grade Credits Term Repeated", *rows, *notes, "Legend", "Complete Not complete", ""])
