"""Evaluation of BuzzPlan's next-semester planning on 20 synthetic students (experiments/synthetic_profiles.py).

    python experiments/evaluation.py                 # -> results/evaluation.{json,md}; needs Node.js, no network or API key
    python experiments/evaluation.py --llm           # -> results/evaluation_llm.{json,md}; combos chosen by the LLM (needs a key)
    python experiments/evaluation.py --make-labels   # -> data/reference/valid_courses_key.csv, an answer key to fill in

What runs is the app's own path: audit text -> audit.parse_audit -> interests.recommend -> dist/planner.js (through
planner_bridge.js). Live OSCAR seat checks are off, so results are repeatable.

What judges it is ``Checker``, which shares no validation code with BuzzPlan. It reads the raw timetable feed, the
degree rules in synthetic_profiles.py, and (for CS courses) OSCAR's own prerequisite tables.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import platform
import random
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "experiments")]

from synthetic_profiles import INTEREST_GROUPS, PROFILES, audit_text, matches, still_needed  # noqa: E402

from buzzplan.audit import parse_audit, planning_record  # noqa: E402
from buzzplan.check import Block, Catalog  # noqa: E402
from buzzplan.interests import recommend  # noqa: E402
from buzzplan.sources import load_catalog_subject  # noqa: E402
from buzzplan.suggest import PlanBuilder  # noqa: E402

TERM, TERM_LABEL = "202702", "Spring 2027"
FEED = ROOT / "data" / "raw" / f"gt_scheduler_{TERM}.json"
OSCAR_KEY = ROOT / "data" / "reference" / "prereqs_cs_undergrad.jsonl"
LABELS = ROOT / "data" / "reference" / "valid_courses_key.csv"
OUT = ROOT / "results"
CREDIT_LIMIT = 18
NO_PREFS = {"earliest": 0, "latest": 1440, "freeDay": -1, "gapWeight": "balanced", "buffer": 0}
DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
CHECKS = ["requirement", "prerequisite", "credits", "offered", "conflict", "preference", "already taken", "advisor note",
          "missing lab"]
LABEL_PROFILES = ["P03", "P06", "P11", "P14"]


# --------------------------------------------------------------------------- independent checker

class Checker:
    """Judges a schedule from source data only."""

    def __init__(self, feed: dict, oscar_rows: list[dict]):
        caches = feed["caches"]
        self.trees = {code: raw[2] for code, raw in feed["courses"].items()}
        self.oscar = {r["course"]: r["prerequisites"] for r in oscar_rows}
        self.sections: dict[str, dict] = {}
        self.atlanta: dict[str, list[dict]] = {}
        for code, raw in feed["courses"].items():
            for label, s in raw[1].items():
                times = []
                for m in s[1]:
                    period = re.fullmatch(r"(\d\d)(\d\d) - (\d\d)(\d\d)", caches["periods"][m[0]])
                    if period and m[1]:
                        h1, m1, h2, m2 = map(int, period.groups())
                        times += [("MTWRFSU".index(d), h1 * 60 + m1, h2 * 60 + m2) for d in m[1]]
                sec = {"course": code, "label": label, "crn": s[0], "credits": s[2], "times": times,
                       "atlanta": caches["campuses"][s[4]].startswith("Georgia Tech-Atlanta"),
                       "directed_study": caches["scheduleTypes"][s[3]].startswith("Directed Study")}
                self.sections[s[0]] = sec
                if sec["atlanta"]:
                    self.atlanta.setdefault(code, []).append(sec)

    def needs_lab(self, course: str) -> bool:
        return any(s["credits"] == 0 for s in self.atlanta.get(course, ()))

    def directed_study(self, course: str) -> bool:
        """Undergraduate research, special problems and similar: arranged with a professor, not a scheduled class."""
        return all(s["directed_study"] for s in self.atlanta.get(course, ()))

    def prereqs_met(self, course: str, profile: dict, plan=()) -> bool:
        """In-progress courses count as passed, as they do for OSCAR registration. Test scores and transfer
        credit never count, since no profile has any."""
        have = {**profile["completed"], **dict.fromkeys(profile["in_progress"], "IP")}

        def leaf(code, minimum, concurrent=False):
            if concurrent and code in plan:
                return True
            grade = have.get(code)
            return grade == "IP" or (grade is not None and grade in "ABCD" and grade <= (minimum if minimum in tuple("ABCD") else "D"))

        def oscar(n):
            if n is None:
                return True
            if n["type"] == "course":
                return leaf(n["course"], n["min_grade"], n.get("concurrent"))
            if n["type"] in ("and", "or"):
                return (all if n["type"] == "and" else any)(oscar(c) for c in n["children"])
            return False

        def feed(n):
            if not n:
                return True
            if isinstance(n, dict):
                return leaf(n["id"], n.get("grade"))
            return (all if n[0] == "and" else any)(feed(c) for c in n[1:])

        return oscar(self.oscar[course]) if course in self.oscar else feed(self.trees.get(course))

    def fills_rules(self, profile: dict, courses: list[str]) -> bool:
        """Can every course be given its own place in a remaining degree rule?"""
        rules = still_needed(profile)

        def place(i, left):
            if i == len(courses):
                return True
            for k, r in enumerate(rules):
                if left[k] > 0 and any(matches(o, courses[i]) for o in r["courses"]):
                    used = 1 if r["unit"] == "classes" else max(s["credits"] for s in self.atlanta.get(courses[i], [{"credits": 3}]))
                    if place(i + 1, left[:k] + [left[k] - used] + left[k + 1:]):
                        return True
            return False
        return place(0, [r["count"] for r in rules])

    def violations(self, profile: dict, planned: list[str], crns: list[str], prefs: dict) -> set[str]:
        """Which of CHECKS this schedule breaks. Empty = valid."""
        bad = set()
        secs = [self.sections.get(c) for c in crns]
        if None in secs or any(not s["atlanta"] for s in secs) or {s["course"] for s in secs if s} != set(planned):
            bad.add("offered")
        secs = [s for s in secs if s]
        new = [c for c in planned if c not in profile["registered"]]
        if not self.fills_rules(profile, new):
            bad.add("requirement")
        if any(not self.prereqs_met(c, profile, planned) for c in new):
            bad.add("prerequisite")
        if any(c in profile["completed"] or c in profile["in_progress"] for c in new) or len(set(planned)) < len(planned):
            bad.add("already taken")
        if any(c in profile["forbidden"] for c in new):
            bad.add("advisor note")
        if not 0 < sum(s["credits"] for s in secs) <= max(profile["target_credits"], CREDIT_LIMIT):
            bad.add("credits")
        if any(self.needs_lab(c) and not any(s["course"] == c and s["credits"] == 0 for s in secs) for c in planned):
            bad.add("missing lab")
        for i, a in enumerate(secs):
            for b in secs[i + 1:]:
                if any(d1 == d2 and s1 < e2 + prefs["buffer"] and s2 < e1 + prefs["buffer"]
                       for d1, s1, e1 in a["times"] for d2, s2, e2 in b["times"]):
                    bad.add("conflict")
        if not all(preferences_met(secs, prefs).values()):
            bad.add("preference")
        return bad

    def valid_courses(self, profile: dict) -> dict[str, list[str]]:
        """Reference set: {remaining rule: courses the student could really take next term}, labs included."""
        taken = {*profile["completed"], *profile["in_progress"], *profile["registered"]}
        return {r["name"]: sorted(c for c in self.atlanta if any(matches(o, c) for o in r["courses"]) and c not in taken
                                  and c not in profile["forbidden"] and self.prereqs_met(c, profile))
                for r in still_needed(profile)}


def preferences_met(secs: list[dict], prefs: dict) -> dict[str, bool]:
    """The time preferences a student stated (8 AM to 6 PM is the app's widest default window), and whether each holds."""
    times = [t for s in secs for t in s["times"]]
    out = {}
    if prefs["earliest"] > 480:
        out["start time"] = all(t[1] >= prefs["earliest"] for t in times)
    if prefs["latest"] < 1080:
        out["end time"] = all(t[2] <= prefs["latest"] for t in times)
    if prefs["freeDay"] >= 0:
        out["free day"] = all(t[0] != prefs["freeDay"] for t in times)
    return out


# --------------------------------------------------------------------------- running BuzzPlan

def run_planner(jobs: list[dict]) -> dict:
    done = subprocess.run(["node", str(ROOT / "experiments" / "planner_bridge.js")], text=True, capture_output=True,
                          input=json.dumps({"feed": str(FEED), "jobs": jobs}))
    if done.returncode:
        raise SystemExit("The browser scheduler failed:\n" + done.stderr)
    return json.loads(done.stdout)


def blocks(prefs: dict) -> list[Block]:
    """Same blocked times the app sends (checkBlocked in dist/app.js)."""
    out = [Block((prefs["freeDay"],))] if prefs["freeDay"] >= 0 else []
    week = (0, 1, 2, 3, 4)
    if prefs["earliest"] > 0:
        out.append(Block(week, 0, prefs["earliest"]))
    if prefs["latest"] < 1440:
        out.append(Block(week, prefs["latest"], 1440))
    return out


def plan_args(profile: dict, available, prefs: dict) -> dict:
    rec = planning_record(parse_audit(audit_text(profile)))
    return {"term": TERM, "completed": rec["completed"], "in_progress": rec["in_progress"],
            "registered": [{"course": c, "term": TERM_LABEL} for c in rec["registered"]],
            "requirements": rec["still_needed"], "notes": [profile["note"]] if profile["note"] else [],
            "available": available, "buffer": prefs["buffer"], "blocked": blocks(prefs), "credit_limit": max(profile["target_credits"], CREDIT_LIMIT),
            "max_courses": 6}


def plan_all(catalog: Catalog, available, cases: list[dict], client=None) -> list[dict]:
    """Run the app's whole path for each {profile, prefs, interest}. Adds "combos", each with its ranked schedules."""
    for case in cases:
        interests = INTEREST_GROUPS[case["interest"]][0] if case["interest"] else None
        result = recommend(catalog, interests, client, target_credits=case["profile"]["target_credits"],
                           **plan_args(case["profile"], available, case["prefs"]))
        if result.get("llm_error"):
            raise SystemExit("The LLM call failed: " + result["llm_error"])
        case["combos"] = [{"title": c["title"], "courses": [p["course"] for p in c["courses"]], "credits": c["credits"]}
                          for c in result["combos"]]
    combos = [(case, c) for case in cases for c in case["combos"]]
    out = run_planner([{"ids": [x.replace(" ", "") for x in c["courses"]], "prefs": case["prefs"]} for case, c in combos])
    for (_, c), r in zip(combos, out["results"]):
        c["schedules"] = [s["crns"] for s in r["schedules"]]
    return cases


def top_schedule(case: dict):
    """What the student sees first: the first combo's best schedule, or None."""
    first = case["combos"][0]
    return first["schedules"][0] if first["schedules"] else None


# --------------------------------------------------------------------------- 1. schedule correctness

def correctness(checker: Checker, cases: list[dict]) -> dict:
    counts, total, valid, per_profile = dict.fromkeys(CHECKS, 0), 0, 0, []
    for case in cases:
        p = case["profile"]
        n = ok = 0
        for combo in case["combos"]:
            for crns in combo["schedules"]:
                bad = checker.violations(p, combo["courses"], crns, case["prefs"])
                n, ok = n + 1, ok + (not bad)
                for b in bad:
                    counts[b] += 1
        total, valid = total + n, valid + ok
        first = case["combos"][0]
        per_profile.append({"profile": p["id"], "stage": p["stage"], "case": p["case"], "schedules": n, "valid": ok,
                            "top_courses": first["courses"], "top_credits": first["credits"], "target": p["target_credits"],
                            "has_schedule": bool(first["schedules"])})
    early = [c for r in per_profile if r["stage"] in ("first-year", "early sophomore") for c in r["top_courses"]]
    return {"schedules": total, "valid": valid, "violations": counts, "profiles": per_profile,
            "early_picks": len(early), "early_4000_level_picks": sum(c.split()[1].startswith("4") for c in early),
            "profiles_with_schedule": sum(r["has_schedule"] for r in per_profile),
            "within_3_credits_of_target": sum(r["has_schedule"] and r["top_credits"] >= r["target"] - 3 for r in per_profile)}


def degreeworks_only(checker: Checker, draws: int = 200, seed: int = 6220) -> dict:
    """Baseline: pick at random from the options DegreeWorks lists, then any section of each. Shows how often the
    constraints matter, and that the checker does reject bad schedules."""
    rng = random.Random(seed)
    electives = [c for c in load_catalog_subject("cs") if matches("CS 4XXX", c)]
    counts, valid, total = dict.fromkeys(CHECKS, 0), 0, 0
    for p in PROFILES:
        rules = still_needed(p)
        for _ in range(draws):
            planned = list(p["registered"])
            for r in rng.sample(rules, len(rules)):
                if len(planned) >= math.ceil(p["target_credits"] / 3):
                    break
                options = electives if r["courses"] == ["CS 4XXX"] else r["courses"]
                planned.append(rng.choice([c for c in options if c not in planned] or options))
            crns = []
            for c in planned:
                secs = checker.atlanta.get(c, [])
                for part in ([s for s in secs if s["credits"] > 0], [s for s in secs if s["credits"] == 0]):
                    if part:
                        crns.append(rng.choice(part)["crn"])
            bad = checker.violations(p, planned, crns, p["prefs"])
            total, valid = total + 1, valid + (not bad)
            for b in bad:
                counts[b] += 1
    return {"schedules": total, "valid": valid, "violations": counts}


# --------------------------------------------------------------------------- 2. course recommendation accuracy

def eligible(catalog: Catalog, available, profile: dict) -> dict[str, list[str]]:
    """Courses BuzzPlan considers takeable for each remaining rule, before time preferences."""
    builder = PlanBuilder(catalog, **plan_args(profile, available, NO_PREFS))
    return {r["name"]: sorted(c for c, _ in builder.candidates(r) if builder.usable(c)) for r in builder.reqs}


def ratio(a: int, b: int):
    return round(a / b, 4) if b else None


def accuracy(checker: Checker, catalog: Catalog, available, cases: list[dict]) -> dict:
    hit = extra = 0
    missed: dict[str, dict[str, int]] = {"directed study": {}, "linked lab or recitation": {}, "other": {}}
    rules = rules_with_option = 0
    blocked_rules: dict[str, int] = {}
    for p in PROFILES:
        truth, got = checker.valid_courses(p), eligible(catalog, available, p)
        for rule, valid in truth.items():
            found = set(got.get(rule, []))
            hit += len(found & set(valid))
            extra += len(found - set(valid))
            for c in set(valid) - found:
                why = ("directed study" if checker.directed_study(c) else
                       "linked lab or recitation" if checker.needs_lab(c) else "other")
                missed[why][c] = missed[why].get(c, 0) + 1
            if valid:
                rules += 1
                rules_with_option += bool(found & set(valid))
                if not found & set(valid):
                    blocked_rules[rule] = blocked_rules.get(rule, 0) + 1
    lost = sum(n for group in missed.values() for n in group.values())
    classes_lost = lost - sum(missed["directed study"].values())
    picks = [(case["profile"], c) for case in cases for combo in case["combos"] for c in combo["courses"]
             if c not in case["profile"]["registered"]]
    good = sum(any(c in v for v in checker.valid_courses(p).values()) for p, c in picks)
    return {"eligible_precision": ratio(hit, hit + extra), "eligible_recall": ratio(hit, hit + lost),
            "class_recall": ratio(hit, hit + classes_lost), "missed_classes": classes_lost, "correct": hit, "wrong": extra, "missed": lost, "missed_by_reason": missed,
            "picked": len(picks), "picked_valid": good,
            "rules_with_valid_option": rules, "rules_buzzplan_can_fill": rules_with_option, "rules_it_cannot": blocked_rules}


def make_labels(checker: Checker) -> None:
    """Sheet for people to fill in. It deliberately leaves out what BuzzPlan and the checker think."""
    if LABELS.exists():
        raise SystemExit(f"{LABELS.relative_to(ROOT)} already exists. Move it first so labels aren't overwritten.")
    rng, rows = random.Random(6220), []
    electives = [c for c in load_catalog_subject("cs") if matches("CS 4XXX", c)]
    for p in PROFILES:
        if p["id"] not in LABEL_PROFILES:
            continue
        done = " ".join(f"{c}={g}" for c, g in p["completed"].items())
        for r in still_needed(p):
            options = r["courses"] if r["courses"] != ["CS 4XXX"] else sorted(rng.sample(electives, 10))
            rows += [{"profile": p["id"], "completed": done, "in_progress": " ".join(p["in_progress"]),
                      "requirement": r["name"], "course": c, "valid": "", "why_not": "", "note": "",
                      "labelled_by": "", "checked_by": ""} for c in options]
    with open(LABELS, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"{len(rows)} rows -> {LABELS.relative_to(ROOT)}. Fill in 'valid' with y or n.")


def labelled_key(checker: Checker, catalog: Catalog, available) -> dict:
    """Precision and recall against the labelled answer key, or {"labelled": 0}."""
    if not LABELS.exists():
        return {"labelled": 0}
    with open(LABELS, newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["valid"].strip().lower()[:1] in ("y", "n")]
    by_id = {p["id"]: p for p in PROFILES}
    got = {pid: eligible(catalog, available, by_id[pid]) for pid in {r["profile"] for r in rows}}
    tp = fp = fn = directed = 0
    for r in rows:
        yes, said = r["valid"].strip().lower().startswith("y"), r["course"] in got[r["profile"]].get(r["requirement"], [])
        tp, fp, fn = tp + (yes and said), fp + (said and not yes), fn + (yes and not said)
        directed += yes and not said and checker.directed_study(r["course"])
    return {"labelled": len(rows), "labelled_by": sorted({r["labelled_by"] or "unknown" for r in rows}),
            "checked_by_a_person": sum(bool(r["checked_by"].strip()) for r in rows), "found": tp, "wrong": fp, "missed": fn,
            "missed_directed_study": directed, "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn)}


# --------------------------------------------------------------------------- 3. personalization

def personalization(checker: Checker, cases: list[dict], baseline: list[dict]) -> dict:
    def time_prefs(runs):
        met: dict[str, list[int]] = {}
        for run, case in zip(runs, cases):
            crns = top_schedule(run)
            held = preferences_met([checker.sections[c] for c in crns or []], case["prefs"])
            for name, ok in held.items():  # no schedule at all counts as not met
                met.setdefault(name, [0, 0])
                met[name][0] += bool(ok and crns)
                met[name][1] += 1
        return {**met, "all": [sum(v[0] for v in met.values()), sum(v[1] for v in met.values())]}

    def interest(runs):
        out = {}
        for key, (_, group) in INTEREST_GROUPS.items():
            plans = [r["combos"][0]["courses"] for r, c in zip(runs, cases) if c["interest"] == key]
            out[key] = {"profiles": len(plans), "matching_courses_per_plan": round(statistics.mean(sum(c in group for c in p) for p in plans), 2),
                        "share_of_plan": ratio(sum(c in group for p in plans for c in p), sum(map(len, plans)))}
        return out
    return {"time_preferences": {"buzzplan": time_prefs(cases), "baseline": time_prefs(baseline)},
            "interest": {"buzzplan": interest(cases), "baseline": interest(baseline)}}


def sensitivity(checker: Checker, catalog: Catalog, available, cases: list[dict]) -> dict:
    """Change one preference at a time. Does the top schedule respond?"""
    def changed(case, **prefs):
        return {"profile": case["profile"], "interest": case["interest"], "prefs": {**case["prefs"], **prefs}}
    out = {}
    for name, change in {
        "start at 11 AM or later": lambda c: changed(c, earliest=660),
        "finish by 3 PM": lambda c: changed(c, latest=900),
        "a different free day": lambda c: changed(c, freeDay=0 if c["prefs"]["freeDay"] == 4 else 4),
    }.items():
        runs = plan_all(catalog, available, [change(c) for c in cases])
        row = {"had_schedule": 0, "old_schedule_broke_it": 0, "fixed": 0, "no_schedule_possible": 0, "still_broken": 0}
        for old, new in zip(cases, runs):
            before, after = top_schedule(old), top_schedule(new)
            if before is None:
                continue
            row["had_schedule"] += 1
            holds = lambda crns: all(preferences_met([checker.sections[c] for c in crns], new["prefs"]).values())
            if not holds(before):
                row["old_schedule_broke_it"] += 1
                row["no_schedule_possible" if after is None else "fixed" if holds(after) else "still_broken"] += 1
        out[name] = row
    swapped = [{**changed(c), "interest": "security" if c["interest"] == "ai" else "ai"} for c in cases if c["interest"]]
    plan_all(catalog, available, swapped)
    moved = more = 0
    for old, new in zip([c for c in cases if c["interest"]], swapped):
        group = INTEREST_GROUPS[new["interest"]][1]
        a, b = old["combos"][0]["courses"], new["combos"][0]["courses"]
        moved += set(a) != set(b)
        more += sum(c in group for c in b) > sum(c in group for c in a)
    out["opposite interest"] = {"profiles": len(swapped), "courses_changed": moved, "more_courses_in_new_interest": more}
    return out


# --------------------------------------------------------------------------- 4. performance

def spread(ms: list[float]) -> dict:
    ms = sorted(ms)
    return {"median_ms": round(statistics.median(ms), 2), "p95_ms": round(ms[min(len(ms) - 1, math.ceil(0.95 * len(ms)) - 1)], 2)}


def timed(fn, repeats: int) -> dict:
    ms = []
    for _ in range(repeats):
        t = time.perf_counter()
        fn()
        ms.append(1000 * (time.perf_counter() - t))
    return spread(ms)


def performance(catalog: Catalog, sections: dict[str, list], load_ms: float) -> dict:
    rng = random.Random(6220)
    codes = sorted(sections)
    senior = next(p for p in PROFILES if p["id"] == "P10")
    args = plan_args(senior, sections, senior["prefs"])
    filtering = []
    for n in (50, 100, 200, 400, 800, len(codes)):
        rule = {"name": "Any of these", "count": 15, "unit": "credits", "courses": rng.sample(codes, n)}

        def run():
            PlanBuilder(catalog, **{**args, "requirements": [rule]}).fill(15)
        filtering.append({"courses": n, **timed(run, 15)})

    pool = [c for c in codes if 2 <= len(sections[c]) and "1000" <= c.split()[1][:4] < "5000"]
    jobs, sizes = [], []
    for n in range(2, 9):
        for _ in range(40):
            jobs.append({"ids": [c.replace(" ", "") for c in rng.sample(pool, n)], "prefs": {**NO_PREFS, "buffer": 10}})
            sizes.append(n)
    results = run_planner(jobs)["results"]
    scheduling = []
    for n in range(2, 9):
        rows = [r for r, size in zip(results, sizes) if size == n]
        scheduling.append({"courses": n, **spread([r["ms"] for r in rows]), "hit_search_cap": sum(r["truncated"] for r in rows),
                           "samples": len(rows)})

    end_to_end = []
    for n in (20, 100, 500):
        cases = [{"profile": PROFILES[i % len(PROFILES)], "prefs": PROFILES[i % len(PROFILES)]["prefs"],
                  "interest": PROFILES[i % len(PROFILES)]["interest"]} for i in range(n)]
        choose, ids = [], []
        for c in cases:
            t = time.perf_counter()
            r = recommend(catalog, INTEREST_GROUPS[c["interest"]][0] if c["interest"] else None, None,
                          target_credits=c["profile"]["target_credits"], **plan_args(c["profile"], sections, c["prefs"]))
            choose.append(1000 * (time.perf_counter() - t))
            ids.append({"ids": [p["course"].replace(" ", "") for p in r["combos"][0]["courses"]], "prefs": c["prefs"]})
        place = [r["ms"] for r in run_planner(ids)["results"]]
        both = [a + b for a, b in zip(choose, place)]
        end_to_end.append({"students": n, **spread(both), "total_s": round(sum(both) / 1000, 2)})
    return {"filtering": filtering, "scheduling": scheduling, "end_to_end": end_to_end,
            "catalog_load": timed(lambda: Catalog.load(TERM), 3), "browser_timetable_load_ms": round(load_ms, 1),
            "machine": f"{platform.system()} {platform.machine()}, Python {platform.python_version()}"}


# --------------------------------------------------------------------------- report

def pct(a: int, b: int) -> str:
    return f"{100 * a / b:.1f}% ({a}/{b})" if b else "-"


def report(r: dict) -> str:
    c, a, p = r["correctness"], r["accuracy"], r["personalization"]
    base = r["degreeworks_only"]
    lines = [
        f"# Evaluation on {len(PROFILES)} synthetic students ({TERM_LABEL})", "",
        f"Timetable feed updated {r['feed_updated']}. Combos chosen by: {r['combos_by']}. Live OSCAR checks off. "
        "Profiles and degree rules are fictional; courses, sections and prerequisites are real. "
        "Generated by `experiments/evaluation.py`.", "",
        "## 1. Schedule correctness", "",
        "Every schedule shown for every profile, judged by a checker that shares no validation code with BuzzPlan.", "",
        "| | BuzzPlan | Random picks from DegreeWorks options |", "|---|---|---|",
        f"| Schedules with no violations | {pct(c['valid'], c['schedules'])} | {pct(base['valid'], base['schedules'])} |",
        *[f"| Broke: {k} | {c['violations'][k]} | {base['violations'][k]} |" for k in CHECKS], "",
        f"Students who got at least one schedule: {pct(c['profiles_with_schedule'], len(PROFILES))}. "
        f"Within 3 credits of their target: {pct(c['within_3_credits_of_target'], len(PROFILES))}.", "",
        "Valid does not mean well advised: 4000-level courses make up "
        f"{pct(c['early_4000_level_picks'], c['early_picks'])} of the courses in the top plans for first-years and early sophomores. "
        "They have no listed prerequisites and count as electives, but an advisor would usually suggest them later.", "",
        "| Profile | Stage | Case | Top plan | Credits / target | Valid schedules |", "|---|---|---|---|---|---|",
        *[f"| {x['profile']} | {x['stage']} | {x['case']} | {', '.join(x['top_courses']) or 'none'} | "
          f"{x['top_credits']:g} / {x['target']} | {x['valid']} of {x['schedules']} |" for x in c["profiles"]], "",
        "## 2. Course recommendation accuracy", "",
        "Reference: for each remaining degree rule, every course with an Atlanta section whose prerequisites the student "
        "meets. It is computed from the raw timetable and OSCAR's prerequisite tables.", "",
        "| Measure | Result |", "|---|---|",
        f"| Precision of courses BuzzPlan treats as eligible | {pct(a['correct'], a['correct'] + a['wrong'])} |",
        f"| Recall of valid classes | {pct(a['correct'], a['correct'] + a['missed_classes'])} |",
        f"| Recall including directed study (research, special problems) | {pct(a['correct'], a['correct'] + a['missed'])} |",
        f"| Courses in recommended plans that are valid | {pct(a['picked_valid'], a['picked'])} |",
        f"| Fillable degree rules BuzzPlan can offer a course for | {pct(a['rules_buzzplan_can_fill'], a['rules_with_valid_option'])} |", "",
        "Why valid courses were missed (profile-course pairs):", "",
    ]
    for why, group in a["missed_by_reason"].items():
        if group:
            top = sorted(group.items(), key=lambda kv: (-kv[1], kv[0]))
            more = f" and {len(top) - 12} more" if len(top) > 12 else ""
            lines.append(f"- {why}: {sum(group.values())} ({', '.join(k for k, _ in top[:12])}{more})")
    if a["rules_it_cannot"]:
        lines.append("- Degree rules with a valid course but nothing BuzzPlan can plan: "
                     + ", ".join(f"{k} ({n} students)" for k, n in sorted(a["rules_it_cannot"].items(), key=lambda kv: -kv[1])))
    h = r["labelled_key"]
    if h["labelled"]:
        classes = h["missed"] - h["missed_directed_study"]
        lines += ["", "### Labelled answer key", "",
                  f"{h['labelled']} student-course pairs from {len(LABEL_PROFILES)} students (`data/reference/{LABELS.name}`). "
                  f"Labelled by: {'; '.join(h['labelled_by'])}. Rows confirmed by a person: {h['checked_by_a_person']} of {h['labelled']}.", "",
                  "| Measure | Result |", "|---|---|",
                  f"| Precision | {pct(h['found'], h['found'] + h['wrong'])} |",
                  f"| Recall of valid classes | {pct(h['found'], h['found'] + classes)} |",
                  f"| Recall including directed study | {pct(h['found'], h['found'] + h['missed'])} |"]
    else:
        lines += ["", "Labelled answer key: not filled in yet (`--make-labels` creates the sheet)."]
    lines += ["",
              "## 3. Personalization", "",
              "Baseline: the same planner with no time preferences or interests. A student with no schedule counts as a missed preference. "
              "BuzzPlan treats times as hard limits, so it can only miss one by finding no schedule at all.", "",
              "| Time preference met by the top schedule | BuzzPlan | Baseline |", "|---|---|---|"]
    tb, tn = p["time_preferences"]["buzzplan"], p["time_preferences"]["baseline"]
    lines += [f"| {k} | {pct(*tb[k])} | {pct(*tn[k])} |" for k in tb]
    lines += ["", "Interest match is judged by Georgia Tech catalog course groups, which BuzzPlan's interest matching never sees.", "",
              "| Interest | Students | Matching courses per plan: BuzzPlan | Baseline | Share of plan: BuzzPlan | Baseline |", "|---|---|---|---|---|---|"]
    for k, v in p["interest"]["buzzplan"].items():
        b = p["interest"]["baseline"][k]
        lines.append(f"| {k} | {v['profiles']} | {v['matching_courses_per_plan']} | {b['matching_courses_per_plan']} | "
                     f"{100 * v['share_of_plan']:.0f}% | {100 * b['share_of_plan']:.0f}% |")
    if "sensitivity" in r:
        lines += ["", "Changing one preference at a time:", "",
                  "| New preference | Old top schedule broke it | New top schedule follows it | No schedule possible | Still broken |", "|---|---|---|---|---|"]
        s = dict(r["sensitivity"])
        swap = s.pop("opposite interest")
        lines += [f"| {k} | {v['old_schedule_broke_it']} of {v['had_schedule']} | {v['fixed']} | {v['no_schedule_possible']} | {v['still_broken']} |"
                  for k, v in s.items()]
        lines += ["", f"Switching to the opposite interest changed the courses for {swap['courses_changed']} of {swap['profiles']} students, "
                  f"and {swap['more_courses_in_new_interest']} got more courses in the new interest."]
    if "performance" in r:
        f = r["performance"]
        lines += ["", "## 4. Performance", "", f"{f['machine']}. No LLM or network time. Loading the timetable takes "
                  f"{f['catalog_load']['median_ms']:.0f} ms on the server (once) and {f['browser_timetable_load_ms']:.0f} ms in the scheduler.", "",
                  "| Courses to filter | Median ms | p95 ms |", "|---|---|---|",
                  *[f"| {x['courses']} | {x['median_ms']} | {x['p95_ms']} |" for x in f["filtering"]], "",
                  "| Courses to schedule | Median ms | p95 ms | Hit the 50,000-step cap |", "|---|---|---|---|",
                  *[f"| {x['courses']} | {x['median_ms']} | {x['p95_ms']} | {x['hit_search_cap']} of {x['samples']} |" for x in f["scheduling"]], "",
                  "| Students planned, start to finish | Median ms each | p95 ms | Total s |", "|---|---|---|---|",
                  *[f"| {x['students']} | {x['median_ms']} | {x['p95_ms']} | {x['total_s']} |" for x in f["end_to_end"]]]
    lines += ["", "## Limits", "",
              "- The students and degree rules are synthetic and cover one simplified CS degree. Only a user study can show whether people find the plans useful.",
              "- Prerequisites for non-CS courses come from the same GT Scheduler feed BuzzPlan uses, so an error there would go unnoticed. CS prerequisites come from OSCAR's tables.",
              "- Interest match covers two interests, because the project has catalog groups for only those two.",
              "- Not checked: seats, major or level restrictions, corequisites and exam conflicts.", ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--llm", action="store_true", help="let the LLM choose combos (uses your API key); skips sensitivity and performance")
    ap.add_argument("--make-labels", action="store_true", help="write the hand-labelling sheet and stop")
    args = ap.parse_args()

    feed = json.loads(FEED.read_text())
    checker = Checker(feed, [json.loads(line) for line in OSCAR_KEY.read_text().splitlines() if line.strip()])
    if args.make_labels:
        return make_labels(checker)
    client = None
    if args.llm:
        from buzzplan.__main__ import load_env_file
        from buzzplan.llm import OpenAIClient
        load_env_file()
        client = OpenAIClient()

    catalog = Catalog.load(TERM)
    probe = run_planner([])
    available = probe["sections"]
    cases = plan_all(catalog, available, [{"profile": p, "prefs": p["prefs"], "interest": p["interest"]} for p in PROFILES], client)
    baseline = plan_all(catalog, available, [{"profile": p, "prefs": NO_PREFS, "interest": None} for p in PROFILES])
    results = {
        "term": TERM, "feed_updated": feed["updatedAt"], "combos_by": client.name if client else "rules (keyword match, no LLM)",
        "correctness": correctness(checker, cases), "degreeworks_only": degreeworks_only(checker),
        "accuracy": accuracy(checker, catalog, available, cases), "labelled_key": labelled_key(checker, catalog, available),
        "personalization": personalization(checker, cases, baseline),
    }
    if not client:
        results["sensitivity"] = sensitivity(checker, catalog, available, cases)
        results["performance"] = performance(catalog, available, probe["loadMs"])
    name = "evaluation_llm" if client else "evaluation"
    (OUT / f"{name}.json").write_text(json.dumps(results, indent=2) + "\n")
    (OUT / f"{name}.md").write_text(report(results))
    print(report(results))


if __name__ == "__main__":
    main()
