"""Evaluation of multi-semester pathways and of the offering estimates behind them.

    python experiments/pathway_evaluation.py      # -> results/pathway_evaluation.{json,md}; no network, no LLM

1. Pathways: every pathway for the 20 synthetic students (synthetic_profiles.py), plus harder settings, judged by
   ``judge`` below. It imports nothing from pathway.py, suggest.py or prereq.py: it reads the raw Spring 2027 feed,
   OSCAR's prerequisite tables for CS courses, and the list of past terms each course was taught in.
   A naive planner that ignores prerequisites and seasons goes through the same checks, to show they catch mistakes.
2. Back-test: predict terms that already happened using only earlier terms.
"""
from __future__ import annotations

import json
import re
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(Path(__file__).resolve().parent)]

from synthetic_profiles import INTEREST_GROUPS, PROFILES, audit_text, matches, still_needed  # noqa: E402

from buzzplan.audit import parse_audit, planning_record  # noqa: E402
from buzzplan.check import Block, Catalog  # noqa: E402
from buzzplan.history import OfferingHistory  # noqa: E402
from buzzplan.pathway import plan_pathways  # noqa: E402
from buzzplan.suggest import suggest_courses  # noqa: E402

TERM, TERM_LABEL, CREDIT_LIMIT = "202702", "Spring 2027", 18
OUT = ROOT / "results"
CHECKS = ["prerequisite order", "repeated course", "credit limit", "requirement coverage", "season never offered",
          "first-term timetable", "advisor note", "registered course moved", "unneeded prerequisite", "claims complete but isn't"]
SETTINGS = {"base": {}, "summers": {"summers": True}, "18 credits a term": {"credits_per_term": 18},
            "9 credits a term": {"credits_per_term": 9}}


# --------------------------------------------------------------------------- independent checker

class Source:
    """Raw facts only."""

    def __init__(self):
        feed = json.loads((ROOT / "data" / "raw" / f"gt_scheduler_{TERM}.json").read_text())
        past = json.loads((ROOT / "data" / "history" / "offerings.json").read_text())
        caches = feed["caches"]
        self.terms, self.past = past["terms"], past["courses"]
        self.tables = {}
        for line in (ROOT / "data" / "reference" / "prereqs_cs_undergrad.jsonl").read_text().splitlines():
            row = json.loads(line)
            self.tables[row["course"]] = row["prerequisites"]
        self.trees = {c: r.get("prereqs") for c, r in self.past.items()}
        self.trees.update({c: raw[2] for c, raw in feed["courses"].items()})
        self.text = {c: raw[3] or "" for c, raw in feed["courses"].items() if len(raw) > 3}
        self.lectures: dict[str, list[list[tuple]]] = {}
        self.credits = {c: r["credits"] for c, r in self.past.items()}
        for code, raw in feed["courses"].items():
            for s in raw[1].values():
                if not caches["campuses"][s[4]].startswith("Georgia Tech-Atlanta") or not s[2]:
                    continue
                times = []
                for m in s[1]:
                    p = re.fullmatch(r"(\d\d)(\d\d) - (\d\d)(\d\d)", caches["periods"][m[0]])
                    if p and m[1]:
                        a, b, c, d = map(int, p.groups())
                        times += [("MTWRFSU".index(x), a * 60 + b, c * 60 + d) for x in m[1]]
                self.lectures.setdefault(code, []).append(times)
                self.credits[code] = max(s[2], self.credits.get(code, 0)) if code in self.lectures else s[2]

    def prereqs_met(self, course: str, have: dict) -> bool:
        """``have``: {course: grade}, "P" for a planned or in-progress course assumed passed. Test scores and transfer
        credit never count, since no profile has any."""
        def leaf(code, minimum):
            grade = have.get(code)
            return grade == "P" or (grade is not None and grade in "ABCD" and grade <= (minimum if minimum in tuple("ABCD") else "D"))

        def table(n):
            if n is None:
                return True
            if n["type"] == "course":
                return leaf(n["course"], n["min_grade"])
            return n["type"] in ("and", "or") and (all if n["type"] == "and" else any)(table(c) for c in n["children"])

        def tree(n):
            if not n:
                return True
            if isinstance(n, dict):
                return leaf(n["id"], n.get("grade"))
            return (all if n[0] == "and" else any)(tree(c) for c in n[1:])
        return table(self.tables[course]) if course in self.tables else tree(self.trees[course]) if course in self.trees else False

    def times_fit(self, courses: list[str], prefs: dict) -> bool:
        """Some choice of lecture sections has no conflicts and respects the student's hours. Labs aren't checked here."""
        def ok(times):
            return all(s >= prefs["earliest"] and e <= prefs["latest"] and d != prefs["freeDay"] for d, s, e in times)

        def walk(i, placed):
            if i == len(courses):
                return True
            return any(walk(i + 1, placed + times) for times in self.lectures.get(courses[i], ()) if ok(times) and not any(
                d == d2 and s < e2 + prefs["buffer"] and s2 < e + prefs["buffer"] for d, s, e in times for d2, s2, e2 in placed))
        return walk(0, [])

    def seasons(self, course: str, term: str) -> tuple[int, int]:
        same = [t for t in self.terms if t[4:] == term[4:]]
        return sum(t in self.past.get(course, {}).get("regular", ()) for t in same), len(same)


def covered(src: Source, rules: list[dict], courses: list[str]) -> list[str]:
    """Rules left unfilled when each course may count once. Finds the best assignment by exhaustive search with pruning."""
    left = [r["count"] for r in rules]
    fits = {c: [k for k, r in enumerate(rules) if any(matches(o, c) for o in r["courses"])] for c in courses}
    todo = sorted((c for c in courses if fits[c]), key=lambda c: len(fits[c]))
    best = [sum(1 for x in left if x > 0), list(left)]
    seen = set()

    def walk(i, left):
        short = sum(1 for x in left if x > 0)
        if short < best[0] or (short == best[0] and sum(max(x, 0) for x in left) < sum(max(x, 0) for x in best[1])):
            best[:] = [short, list(left)]
        if i == len(todo) or best[0] == 0 or (i, tuple(left)) in seen:
            return
        seen.add((i, tuple(left)))
        for k in fits[todo[i]]:
            if left[k] > 0:
                walk(i + 1, left[:k] + [left[k] - (1 if rules[k]["unit"] == "classes" else src.credits.get(todo[i], 3))] + left[k + 1:])
        walk(i + 1, left)
    walk(0, left)
    return [r["name"] for r, x in zip(rules, best[1]) if x > 0]


def judge(src: Source, profile: dict, terms: list[tuple[str, list[str]]], claims_complete: bool, unplanned: set[str],
          most: float = CREDIT_LIMIT) -> tuple[set[str], dict]:
    """(checks this plan breaks, counts). ``terms``: [(term code, [course, ...]), ...]."""
    bad, stats = set(), Counter()
    have = {**profile["completed"], **dict.fromkeys(profile["in_progress"], "P")}
    flat = [c for _, cs in terms for c in cs]
    new = [c for c in flat if c not in profile["registered"]]
    for i, (term, courses) in enumerate(terms):
        for c in courses:
            if c in profile["registered"]:
                continue
            if not src.prereqs_met(c, have):
                bad.add("prerequisite order")
            if i == 0:
                if c not in src.lectures:
                    bad.add("first-term timetable")
            else:
                hits, _ = src.seasons(c, term)
                stats["later courses"] += 1
                if not hits and not (term[4:] == TERM[4:] and c in src.lectures):
                    bad.add("season never offered")
        if i == 0 and not src.times_fit([c for c in courses if c not in profile["registered"]], profile["prefs"]):
            bad.add("first-term timetable")
        if sum(src.credits.get(c, 3) for c in courses) > most:
            bad.add("credit limit")
        have.update(dict.fromkeys(courses, "P"))
    grades = profile["completed"]
    if len(set(flat)) < len(flat) or any(c in profile["in_progress"] or grades.get(c, "F") in ("A", "B", "C") for c in new):
        bad.add("repeated course")
    if any(c in profile["forbidden"] for c in new):
        bad.add("advisor note")
    if terms and any(c not in terms[0][1] for c in profile["registered"]):
        bad.add("registered course moved")
    rules = still_needed(profile)
    short = covered(src, rules, new)
    if len(short) > len(unplanned):  # overlapping rules can trade courses, so compare how many are short, not which
        bad.add("requirement coverage")
    if claims_complete and short:
        bad.add("claims complete but isn't")
    stats["shared credit"] = shared_credit(src, [*profile["completed"], *profile["in_progress"], *flat])
    return bad, stats


def shared_credit(src: Source, courses: list[str]) -> int:
    """Pairs whose catalog text says credit isn't allowed for both. The app doesn't check this; counted to be open about it."""
    pairs = set()
    for c in courses:
        for sentence in re.findall(r"[Cc]redit (?:is |will )?not (?:be )?(?:allowed|awarded|given)[^.]*\.", src.text.get(c, "")):
            named = set(re.findall(r"[A-Z]{2,5} \d{4}", sentence))
            pairs |= {frozenset((c, d)) for d in named & set(courses) if d != c}
    return len(pairs)


# --------------------------------------------------------------------------- running the planners

def blocks(prefs: dict) -> list[Block]:
    week, out = (0, 1, 2, 3, 4, 5, 6), []
    if prefs["freeDay"] >= 0:
        out.append(Block((prefs["freeDay"],)))
    if prefs["earliest"] > 0:
        out.append(Block(week, 0, prefs["earliest"]))
    if prefs["latest"] < 1440:
        out.append(Block(week, prefs["latest"], 1440))
    return out


def arguments(profile: dict) -> dict:
    rec = planning_record(parse_audit(audit_text(profile)))
    return {"completed": rec["completed"], "in_progress": rec["in_progress"],
            "registered": [{"course": c, "term": TERM_LABEL} for c in rec["registered"]], "requirements": rec["still_needed"],
            "notes": [profile["note"]] if profile["note"] else [], "blocked": blocks(profile["prefs"]),
            "buffer": profile["prefs"]["buffer"], "credit_limit": CREDIT_LIMIT}


def naive(src: Source, profile: dict) -> list[tuple[str, list[str]]]:
    """First listed options in audit order, 5 a term, ignoring prerequisites and seasons."""
    taken, picks = {*profile["completed"], *profile["in_progress"], *profile["registered"]}, []
    for r in still_needed(profile):
        left = r["count"]
        options = [c for o in r["courses"] for c in (sorted(x for x in src.credits if matches(o, x)) if "X" in o else [o])]
        for c in options:
            if left > 0 and c not in taken:
                taken.add(c)
                picks.append(c)
                left -= 1 if r["unit"] == "classes" else src.credits.get(c, 3)
    picks = profile["registered"] + picks
    terms = ["202702", "202708", "202802", "202808", "202902", "202908", "203002"]
    return [(t, picks[i * 5:i * 5 + 5]) for i, t in enumerate(terms) if picks[i * 5:i * 5 + 5]]


def percentile(xs: list[float], q: float) -> float:
    return sorted(xs)[min(len(xs) - 1, int(q * len(xs)))]


def evaluate_pathways(src: Source, catalog: Catalog, history: OfferingHistory) -> dict:
    out: dict = {"settings": {}, "profiles": []}
    base_results = {}
    for name, extra in SETTINGS.items():
        broken, stats, failures, ms, shown, complete, agree, count = Counter(), Counter(), [], [], [], 0, 0, 0
        for p in PROFILES:
            interest = INTEREST_GROUPS[p["interest"]][0] if p["interest"] else None
            kw = {**arguments(p), "credits_per_term": p["target_credits"], **extra}
            start = time.perf_counter()
            result = plan_pathways(catalog, history, interests=interest, **kw)
            ms.append((time.perf_counter() - start) * 1000)
            shown.append(len(result["pathways"]))
            first = None
            for path in result["pathways"]:
                terms = [(t["term"], [x["course"] for x in t["courses"]]) for t in path["terms"]]
                bad, got = judge(src, p, terms, path["complete"], {u["requirement"] for u in path["unplanned"]})
                if any(x["kind"] == "prerequisite" and not needed(src, p, terms, x["course"]) for t in path["terms"] for x in t["courses"]):
                    bad.add("unneeded prerequisite")
                stats.update(got)
                for t in path["terms"][1:]:
                    stats.update(f"confidence {x['offering']['confidence']}" for x in t["courses"])
                broken.update(bad)
                count += 1
                complete += path["complete"]
                if bad:
                    failures.append({"profile": p["id"], "pathway": path["id"], "checks": sorted(bad), "terms": terms})
                first = first or terms[0][1]
            same = None
            if name == "base":
                picks = suggest_courses(catalog, term=TERM, target_credits=kw["credits_per_term"], available=[
                    c for c in catalog.offerings if any(u[0].schedule_type != "Directed Study" for u in catalog.offerings[c].options)],
                    **{k: v for k, v in kw.items() if k != "credits_per_term"})["picks"]
                base_results[p["id"]] = result["pathways"]
                same = {x["course"] for x in picks} <= set(first or ())
                agree += same
                out["profiles"].append({
                    "id": p["id"], "first_term_note": result["pathways"][0]["first_term_note"] if result["pathways"] else None, "stage": p["stage"], "case": p["case"], "first_term_matches_next_semester_plan": same,
                    "pathways": [{k: path[k] for k in ("id", "finish_label", "semesters", "total_credits", "max_credits", "complete",
                                                       "extra_prerequisite_credits", "interest_matches", "tradeoff")}
                                 | {"unplanned": path["unplanned"], "risks": [r["kind"] for r in path["risks"]],
                                    "terms": {t["label"]: [x["course"] for x in t["courses"]] for t in path["terms"]}}
                                 for path in result["pathways"]]})
        out["settings"][name] = {
            "students": len(PROFILES), "pathways": count, "valid": count - len(failures), "complete": complete,
            "broken": {c: broken[c] for c in CHECKS}, "failures": failures, "stats": dict(stats),
            "pathways_per_student": dict(sorted(Counter(shown).items())),
            "ms": {"median": round(statistics.median(ms), 1), "p95": round(percentile(ms, 0.95), 1), "max": round(max(ms), 1)},
            **({"first_term_agrees": agree} if name == "base" else {})}
    broken, valid = Counter(), 0
    for p in PROFILES:
        bad, _ = judge(src, p, naive(src, p), True, set())
        broken.update(bad)
        valid += not bad
    out["planted_errors"] = planted_errors(src, base_results)
    out["naive"] = {"pathways": len(PROFILES), "valid": valid, "broken": {c: broken[c] for c in CHECKS}}
    return out


def needed(src: Source, profile: dict, terms: list[tuple[str, list[str]]], course: str) -> bool:
    """Would some later planned course lose its prerequisites without this one?"""
    have = {**profile["completed"], **dict.fromkeys(profile["in_progress"], "P")}
    for _, courses in terms:
        if any(c != course and c not in profile["registered"] and not src.prereqs_met(c, have) for c in courses):
            return True
        have.update({c: "P" for c in courses if c != course})
    return False


def planted_errors(src: Source, results: dict) -> dict:
    """Break valid pathways on purpose, one way at a time, to show each check can fail: {check: [caught, planted]}."""
    out = {c: [0, 0] for c in ("repeated course", "credit limit", "requirement coverage", "claims complete but isn't",
                               "advisor note", "registered course moved", "prerequisite order")}
    for p in PROFILES:
        for path in results[p["id"]]:
            terms = [(t["term"], [x["course"] for x in t["courses"]]) for t in path["terms"]]
            if len(terms) < 2 or not path["complete"]:
                continue
            last, rows = terms[-1], [x for t in path["terms"] for x in t["courses"]]
            gone = next(x["course"] for x in reversed(rows) if x["kind"] == "requirement")
            without = [(t, [c for c in cs if c != gone]) for t, cs in terms]
            broken = {
                "repeated course": terms[:-1] + [(last[0], last[1] + [next(iter(p["completed"]))])],
                "credit limit": terms[:-1] + [(last[0], last[1] + ["CS 2110", "CS 2200", "CS 4117", "MATH 1554", "MATH 1552"])],
                "requirement coverage": without, "claims complete but isn't": without}
            if p["forbidden"]:
                broken["advisor note"] = terms[:-1] + [(last[0], last[1] + [p["forbidden"][0]])]
            if p["registered"]:
                moved = p["registered"][0]
                broken["registered course moved"] = [(terms[0][0], [c for c in terms[0][1] if c != moved])] + terms[1:-1] + [(last[0], last[1] + [moved])]
            needs = next((x for x in rows if x["prerequisite_for"]), None)
            if needs:  # swap a course with one that depends on it
                a, b = needs["course"], needs["prerequisite_for"][0]
                broken["prerequisite order"] = [(t, [{a: b, b: a}.get(c, c) for c in cs]) for t, cs in terms]
            for check, plan in broken.items():
                out[check][0] += check in judge(src, p, plan, True, set())[0]
                out[check][1] += 1
    return out


# --------------------------------------------------------------------------- back-test

def score(predicted: set, actual: set) -> dict:
    hit = len(predicted & actual)
    return {"predicted": len(predicted), "actual": len(actual), "correct": hit,
            "precision": round(hit / len(predicted), 3) if predicted else None,
            "recall": round(hit / len(actual), 3) if actual else None}


def backtest(history: OfferingHistory) -> dict:
    """Predict each target from terms before ``cutoff``. Truth: a regular for-credit Atlanta section that term."""
    number = lambda c: int(re.sub(r"\D", "", c.split(" ")[1])[:1] or 9)
    groups = {"all courses": lambda c: True, "undergraduate": lambda c: number(c) < 5, "undergraduate CS": lambda c: c.startswith("CS ") and number(c) < 5}
    runs = [("202608", "202608"), ("202602", "202602"), ("202605", "202605"), ("202508", "202508"), ("202608", "202508"), ("202602", "202502")]
    out: dict = {"runs": [], "confidence": {}}
    levels: dict = {}
    for target, cutoff in runs:
        past = history.before(cutoff)
        same = [t for t in past.terms if t[4:] == target[4:]]
        for group, keep in groups.items():
            actual = {c for c in history.courses if keep(c) and target in history.offered(c)}
            est = {c: past.likely(c, target) for c in past.courses if keep(c)}
            often = {c for c in est if 2 * sum(t in past.offered(c) for t in same) >= len(same)}
            out["runs"].append({"target": target, "known_before": cutoff, "same_season_terms": len(same), "group": group,
                                "estimate": score({c for c, e in est.items() if e["likely"]}, actual),
                                "half_of_past_terms": score(often, actual),
                                "never_seen_before": len(actual - {c for c in past.courses if past.offered(c)})})
            if group == "undergraduate" and target == cutoff == "202608":
                for c, e in est.items():
                    row = levels.setdefault(("likely" if e["likely"] else "unlikely") + ", " + e["confidence"], [0, 0])
                    row[0] += c in actual
                    row[1] += 1
                out["missed_cs"] = sorted(c for c in actual if c.startswith("CS ") and not est.get(c, {"likely": False})["likely"])
                out["wrong_cs"] = sorted(c for c, e in est.items() if c.startswith("CS ") and e["likely"] and c not in actual)
    out["confidence"] = {k: {"offered": a, "courses": b} for k, (a, b) in sorted(levels.items())}
    return out


# --------------------------------------------------------------------------- report

def pct(a, b) -> str:
    return f"{100 * a / b:.1f}% ({a}/{b})" if b else "n/a"


def label(term: str) -> str:
    return {"02": "Spring", "05": "Summer", "08": "Fall"}[term[4:]] + " " + term[:4]


def report(r: dict) -> str:
    base, naive_, back = r["pathways"]["settings"]["base"], r["pathways"]["naive"], r["backtest"]
    s, every = base["stats"], list(r["pathways"]["settings"].values())
    lines = [
        "# Multi-semester pathways: evaluation", "",
        f"20 synthetic students, first term Spring 2027 (timetable updated {r['feed_updated']}); later terms estimated from "
        f"{len(r['history_terms'])} past terms ({label(r['history_terms'][0])} to {label(r['history_terms'][-1])}). "
        "Profiles and degree rules are fictional and simplified; courses, prerequisites and past offerings are real. "
        "Deterministic, no LLM. Generated by `experiments/pathway_evaluation.py`.", "",
        "## 1. Are the pathways valid?", "",
        "Judged by a separate checker that reads the raw timetable, OSCAR's prerequisite tables (CS courses; the feed's trees "
        "elsewhere) and the list of past offerings. The naive planner takes the first listed options in audit order.", "",
        "| | Pathways | Naive planner |", "|---|---|---|",
        f"| No violations | {pct(base['valid'], base['pathways'])} | {pct(naive_['valid'], naive_['pathways'])} |"]
    lines += [f"| Broke: {c} | {base['broken'][c]} | {naive_['broken'][c]} |" for c in CHECKS]
    planted = r["pathways"]["planted_errors"]
    lines += ["", f"- **Does the checker work?** Valid pathways broken on purpose were caught {pct(sum(a for a, _ in planted.values()), sum(b for _, b in planted.values()))} of the time: "
              + ", ".join(f"{k} {a}/{b}" for k, (a, b) in planted.items()) + ".",
              f"- **Every remaining rule planned:** {pct(base['complete'], base['pathways'])} of pathways.",
              f"- **First term includes everything next-semester planning picks:** {base['first_term_agrees']} of {base['students']} students "
              "(\"Fastest finish\" compared with `suggest_courses`; it may add a prerequisite-only course). The others differ because "
              "starting a prerequisite now finishes sooner, and the pathway says so.",
              f"- **Pathways per student:** " + ", ".join(f"{n} pathways for {k} students" for n, k in base["pathways_per_student"].items()) + ".",
              f"- **Time per student:** median {base['ms']['median']} ms, slowest {base['ms']['max']} ms.",
              f"- **Shared-credit conflicts:** {s.get('shared credit', 0)} pairs of planned or earlier courses whose catalog text says credit isn't "
              "allowed for both. BuzzPlan doesn't check this rule.", "",
              "### Other settings", "", "| Setting | Valid | Every rule planned | Median ms |", "|---|---|---|---|"]
    lines += [f"| {n} | {pct(v['valid'], v['pathways'])} | {pct(v['complete'], v['pathways'])} | {v['ms']['median']} |"
              for n, v in r["pathways"]["settings"].items()]
    failures = [(n, f) for n, v in r["pathways"]["settings"].items() for f in v["failures"]]
    if failures:
        lines += ["", "Failures:", ""] + [f"- {n}, {f['profile']} {f['pathway']}: {', '.join(f['checks'])}" for n, f in failures]
    later, seen = s["later courses"], {k.split()[1]: v for k, v in s.items() if k.startswith("confidence ")}
    rate = {k: v["offered"] / v["courses"] for k, v in ((k.split(", ")[1], v) for k, v in back["confidence"].items() if k.startswith("likely"))}
    expected = sum(rate.get(k, 0.5) * n for k, n in seen.items()) / sum(seen.values())
    lines += ["", "### How plausible are the later terms?", "",
              f"{later} course placements come after Spring 2027. BuzzPlan labels them " + ", ".join(f"{k} {seen[k]}" for k in ("high", "medium", "low") if k in seen)
              + f". If those labels are as reliable as they were for Fall 2026 (section 2), about {100 * expected:.0f}% of the courses would be taught "
              f"in the planned term. With {later / base['pathways']:.1f} later courses per pathway, that means **a typical pathway should expect about "
              f"{(1 - expected) * later / base['pathways']:.1f} courses not to be offered as planned**, so pathways need updating every term.", "",
              "### Each student", "", "| Profile | Stage | Pathway | Finishes | Terms | Credits | Most in a term | Unplanned |", "|---|---|---|---|---|---|---|---|"]
    for p in r["pathways"]["profiles"]:
        for w in p["pathways"]:
            lines.append(f"| {p['id']} | {p['stage']} | {w['id']} | {w['finish_label']} | {w['semesters']} | {w['total_credits']:g} | "
                         f"{w['max_credits']:g} | {', '.join(u['requirement'] for u in w['unplanned']) or 'none'} |")
    lines += ["", "## 2. Does the offering estimate work?", "",
              "Each row predicts a term that already happened, using only terms before the cutoff. Truth is a regular for-credit "
              "Atlanta section that term. The estimate's yes or no comes down to whether the course was taught the last time that season "
              "came around; older terms only set its confidence. The comparison counts a course as likely if it was taught in at "
              "least half of the past same-season terms.", "",
              "The 2026 rows are not a clean hold-out. The first version weighted older years more (0.7 instead of 0.5) and did worse than "
              "simply repeating last year. The weight was then changed: it tied for best on 2024-25 terms, but the 2026 results had already been seen.", "",
              "| Predicted | Using terms before | Courses | Precision | Recall | Precision (half of terms) | Recall (half of terms) | Never seen before |",
              "|---|---|---|---|---|---|---|---|"]
    for x in back["runs"]:
        e, b = x["estimate"], x["half_of_past_terms"]
        lines.append(f"| {label(x['target'])} | {label(x['known_before'])} | {x['group']} | {pct(e['correct'], e['predicted'])} | "
                     f"{pct(e['correct'], e['actual'])} | {pct(b['correct'], b['predicted'])} | {pct(b['correct'], b['actual'])} | {x['never_seen_before']} |")
    lines += ["", "\"Never seen before\" courses, such as new special-topics numbers, can't be predicted and count against recall.", "",
              "Confidence labels, checked on undergraduate courses in Fall 2026:", "", "| Estimate | Actually offered |", "|---|---|"]
    lines += [f"| {k} | {pct(v['offered'], v['courses'])} |" for k, v in back["confidence"].items()]
    lines += ["", f"CS courses wrongly predicted for Fall 2026: {', '.join(back['wrong_cs']) or 'none'}. "
              f"Offered but not predicted: {', '.join(back['missed_cs']) or 'none'}.", "",
              "## Limits", "",
              "- A pathway being valid means it obeys the rules checked here, not that it is good advice or that the courses will be offered.",
              "- Later terms have no timetable, so time conflicts and seats can't be checked. The checker tests first-term lecture times, not labs.",
              "- The students are synthetic and the rules simplified. Real audits have rules BuzzPlan can't read; those are listed as unplanned.",
              "- The audit lists remaining rules, not total degree credits, so a complete pathway does not mean the student can graduate.", ""]
    return "\n".join(lines)


def main() -> None:
    src, catalog, history = Source(), Catalog.load(TERM), OfferingHistory.load()
    result = {"feed_updated": catalog.feed_updated, "history_terms": history.terms,
              "pathways": evaluate_pathways(src, catalog, history), "backtest": backtest(history)}
    OUT.mkdir(exist_ok=True)
    (OUT / "pathway_evaluation.json").write_text(json.dumps(result, indent=1) + "\n")
    text = report(result)
    (OUT / "pathway_evaluation.md").write_text(text)
    print(text)


if __name__ == "__main__":
    main()
