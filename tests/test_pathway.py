import json

import pytest

from buzzplan import prereq
from buzzplan.check import Block, Catalog
from buzzplan.history import OfferingHistory
from buzzplan.pathway import plan_pathways
from buzzplan.suggest import suggest_courses
from conftest import CAMPUSES, PERIODS, section

TYPES = ["Lecture*", "Supervised Laboratory*", "Directed Study*"]
FALLS, SPRINGS, SUMMERS = ["202408", "202508", "202608"], ["202402", "202502", "202602"], ["202405", "202505", "202605"]
BOTH = sorted(FALLS + SPRINGS)
C = lambda code, grade="C": {"id": code, "grade": grade}

# code: (past terms, prerequisite tree, credits, in the Spring 2027 timetable)
COURSES = {
    "QA 1000": (BOTH, None, 3, True),
    "QA 2000": (BOTH, C("QA 1000"), 3, True),
    "QA 3000": (BOTH, C("QA 2000"), 3, True),
    "QA 3500": (FALLS, C("QA 1000"), 3, False),           # fall only
    "QA 3600": (SUMMERS, None, 3, False),                # summer only
    "QA 3700": (["202402"], None, 3, False),             # dropped
    "QA 4100": (BOTH, None, 3, True),
    "QA 4200": (BOTH, None, 3, True),
    "QA 4300": (BOTH, C("QA 2900"), 3, True),             # needs a course no rule asks for
    "QA 2900": (BOTH, None, 3, True),
    "QA 4400": (FALLS, None, 3, False),
    "QA 4800": ([], None, 3, True),                      # new this spring
}


def course(code, offered, tree, credits, i):
    return [f"Title {code}", {"A": section(str(100 + i), i % 4, "MW" if i % 2 else "TR", credits)}, tree, ""]


@pytest.fixture
def catalog():
    feed = {"version": 3, "updatedAt": "x", "caches": {"periods": PERIODS, "campuses": CAMPUSES, "scheduleTypes": TYPES},
            "courses": {c: course(c, o, t, cr, i) for i, (c, (o, t, cr, now)) in enumerate(COURSES.items()) if now}}
    feed["courses"]["QA 4699"] = ["Research", {"A": section("999", 4, "", 3, stype=2)}, None, ""]
    return Catalog(feed)


@pytest.fixture
def history():
    rows = {c: {"regular": o, "title": f"Title {c}", "credits": cr, "prereqs": t, "details_from": o[-1]}
            for c, (o, t, cr, _) in COURSES.items() if o}
    rows["QA 4699"] = {"regular": [], "directed": BOTH, "title": "Research", "credits": 3}
    return OfferingHistory({"terms": sorted(FALLS + SPRINGS + SUMMERS), "courses": rows})


@pytest.fixture
def plan(catalog, history):
    return lambda reqs, **kw: plan_pathways(catalog, history, **{"completed": {}, "requirements": reqs, **kw})


def need(*courses, count=1, unit="classes", name=None):
    return {"name": name or courses[0], "count": count, "unit": unit, "courses": list(courses)}


def when(pathway):
    return {x["course"]: t["term"] for t in pathway["terms"] for x in t["courses"]}


def row(pathway, code):
    return next(x for t in pathway["terms"] for x in t["courses"] if x["course"] == code)


def test_prerequisites_are_spread_over_terms(plan):
    out = plan([need("QA 3000"), need("QA 2000"), need("QA 1000")])
    best = out["pathways"][0]
    assert when(best) == {"QA 1000": "202702", "QA 2000": "202708", "QA 3000": "202802"}
    assert best["complete"] and best["finish_label"] == "Spring 2028" and best["total_credits"] == 9
    assert [r["courses"] for r in best["risks"] if r["kind"] == "long_chain"] == [["QA 1000", "QA 2000", "QA 3000"]]
    json.dumps(out)


def test_first_term_matches_next_semester_planning(plan, catalog):
    reqs = [need("QA 1000"), need("QA 4100"), need("QA 4XXX", count=6, unit="credits")]
    expected = [p["course"] for p in suggest_courses(
        catalog, term="202702", requirements=reqs, available=[c for c in catalog.offerings if c != "QA 4699"])["picks"]]
    first = plan(reqs)["pathways"][0]["terms"][0]
    assert [x["course"] for x in first["courses"]] == expected and first["timetable"] == "published"


def test_prerequisite_only_courses_are_pulled_in_labelled_and_counted(plan):
    best = plan([need("QA 4300")])["pathways"][0]
    extra = row(best, "QA 2900")
    assert (extra["kind"], extra["reason"], extra["requirement"]) == ("prerequisite", "Prerequisite for QA 4300", None)
    assert best["total_credits"] == 6 and best["extra_prerequisite_credits"] == 3
    assert when(best)["QA 2900"] < when(best)["QA 4300"]


def test_prerequisite_that_fits_an_elective_rule_counts_toward_it(plan):
    best = plan([need("QA 4300"), need("QA 2XXX", name="Lower elective")])["pathways"][0]
    assert row(best, "QA 2900")["requirement"] == "Lower elective" and best["extra_prerequisite_credits"] == 0


def test_seasonal_course_waits_for_its_season(plan):
    best = plan([need("QA 3500")], completed={"QA 1000": "B"})["pathways"][0]
    assert when(best) == {"QA 3500": "202708"}
    assert [r["kind"] for r in best["risks"]] == ["one_season"] and "recently taught in fall only" in best["risks"][0]["text"]
    assert row(best, "QA 3500")["label"] == "Usually fall only" and "Estimate" in row(best, "QA 3500")["offering"]["text"]


def test_summer_only_course_needs_summers(plan):
    out = plan([need("QA 3600"), need("QA 4100")])
    short = out["pathways"][0]["unplanned"]
    assert short[0]["requirement"] == "QA 3600" and "include summer terms" in short[0]["reason"]
    best = plan([need("QA 3600")], summers=True)["pathways"][0]
    assert best["complete"] and when(best) == {"QA 3600": "202705"}


def test_unplannable_rules_are_explained(plan):
    out = plan([need("QA 4100"), need("QA 3700"), need("QA 4699"), need("QA 9999"), {"name": "Odd rule", "courses": []}])
    best = out["pathways"][0]
    why = {u["requirement"]: u["reason"] for u in best["unplanned"]}
    assert "ot offered since Spring 2024" in why["QA 3700"] and "directed study" in why["QA 4699"]
    assert "past terms on record" in why["QA 9999"] and "advisor" in why["Odd rule"]
    assert not best["complete"] and "incomplete" in {r["kind"] for r in best["risks"]}


def test_nothing_plannable_returns_a_message(plan):
    assert plan([])["message"] and plan([])["pathways"] == []
    out = plan([need("QA 9999")])
    assert out["pathways"] == [] and "QA 9999" in out["message"]


def test_free_electives_skip_directed_study(plan):
    for p in plan([need("QA 4XXX", count=12, unit="credits")])["pathways"]:
        assert "QA 4699" not in when(p) and p["complete"]


def test_each_course_fills_one_requirement(plan):
    best = plan([need("QA 4100", "QA 4200", name="Pick one"), need("QA 4XXX", count=3, name="Electives")])["pathways"][0]
    rows = [x for t in best["terms"] for x in t["courses"]]
    assert len({x["course"] for x in rows}) == 4
    assert sorted(x["requirement"] for x in rows) == ["Electives"] * 3 + ["Pick one"]


def test_advisor_note_is_respected_even_for_prerequisites(plan):
    out = plan([need("QA 4300"), need("QA 4100", "QA 4200")], notes=["Student may not take QA 2900 or QA 4100."])
    best = out["pathways"][0]
    assert set(when(best)) == {"QA 4200"}
    assert "prerequisites can't be planned" in best["unplanned"][0]["reason"] and "QA 2900" in best["unplanned"][0]["reason"]


def test_low_grade_is_repeated_and_said_so(plan):
    best = plan([need("QA 2000")], completed={"QA 1000": "D"})["pathways"][0]
    again = row(best, "QA 1000")
    assert again["repeat"] and "Repeat" in again["notes"][0] and again["prerequisite_for"] == ["QA 2000"]
    assert when(best)["QA 1000"] < when(best)["QA 2000"]


def test_good_grades_and_in_progress_courses_are_not_repeated(plan):
    for kw in ({"completed": {"QA 1000": "C"}}, {"in_progress": ["QA 1000"]}):
        best = plan([need("QA 2000")], **kw)["pathways"][0]
        assert when(best) == {"QA 2000": "202702"}
    assert "Assumes you pass QA 1000 this term." in best["assumptions"]


def test_credit_target_and_limit(plan):
    reqs = [need(c) for c in ("QA 1000", "QA 4100", "QA 4200", "QA 2900", "QA 4400")]
    for p in plan(reqs, credits_per_term=6, credit_limit=7)["pathways"]:
        assert p["max_credits"] <= 7 and p["complete"]


def test_registered_courses_stay_put(plan):
    regs = [{"course": "QA 4100", "term": "Spring 2027"}, {"course": "QA 4400", "term": "Fall 2027"}]
    for p in plan([need("QA 1000")], registered=regs)["pathways"]:
        assert when(p)["QA 4100"] == "202702" and when(p)["QA 4400"] == "202708"
        assert row(p, "QA 4400")["kind"] == "registered"


def test_registered_course_missing_from_the_timetable_is_a_warning(plan):
    best = plan([need("QA 4100"), need("QA 3500")], registered=[{"course": "QA 1000", "term": "Spring 2027"}],
                unavailable={"QA 1000": "Not listed."})["pathways"][0]
    assert "QA 1000" in best["warnings"][0] and when(best)["QA 3500"] == "202708"  # still counts as a prerequisite


def test_blocked_times_apply_to_the_first_term_only(plan):
    best = plan([need("QA 1000")], blocked=[Block((0, 1, 2, 3, 4))])["pathways"][0]
    assert best["terms"][0]["courses"] == [] and when(best) == {"QA 1000": "202708"}


def test_concurrent_prerequisites_can_share_a_term(catalog, history):
    catalog.prereqs["QA 4200"] = prereq.course("QA 4400", None, concurrent=True)
    best = plan_pathways(catalog, history, completed={}, requirements=[need("QA 4200"), need("QA 4400")])["pathways"][0]
    assert when(best) == {"QA 4200": "202708", "QA 4400": "202708"}


def test_unconfirmed_prerequisites_are_flagged_not_assumed(catalog, history):
    catalog.prereqs["QA 4200"] = {"type": "other", "text": "Permission of instructor"}
    best = plan_pathways(catalog, history, completed={}, requirements=[need("QA 4200")])["pathways"][0]
    assert row(best, "QA 4200")["prerequisites"]["status"] == "unknown"
    assert "check_prerequisites" in {r["kind"] for r in best["risks"]}


def test_new_course_is_a_weak_estimate(plan):
    best = plan([need("QA 4800")], blocked=[Block((0, 1, 2, 3, 4))])["pathways"][0]
    assert when(best) == {"QA 4800": "202802"} and row(best, "QA 4800")["offering"]["confidence"] == "low"
    assert "no_recent_offering" in {r["kind"] for r in best["risks"]}


def test_pathways_differ_and_explain_the_tradeoff(plan):
    reqs = [need(c) for c in ("QA 1000", "QA 2000", "QA 3000", "QA 2900", "QA 3500", "QA 4300", "QA 4100", "QA 4200", "QA 4400")]
    out = plan(reqs, credits_per_term=9)["pathways"]
    assert 2 <= len(out) <= 3 and len({p["title"] for p in out}) == len(out)
    assert len({json.dumps(when(p), sort_keys=True) for p in out}) == len(out)
    fast, light = out[0], next(p for p in out if p["id"] == "lighter")
    assert light["max_credits"] < fast["max_credits"] and fast["finish_term"] <= light["finish_term"]
    assert all(p["tradeoff"].count(". ") == 0 and "graduate" not in p["tradeoff"] for p in out)


def test_interest_pathway_prefers_matching_courses(plan, history):
    history.courses["QA 4400"]["title"] = "Network Security"
    out = plan([need("QA 4100", "QA 4200", "QA 4400", name="Pick")], interests={"subjects": ["Security & privacy"]})
    match = next(p for p in out["pathways"] if p["id"] == "interest")
    assert match["interest_matches"] >= 1 and "Security" in next(
        x for t in match["terms"] for x in t["courses"] if x["course"] == "QA 4400")["interest"]


def test_interest_fill_does_not_starve_a_narrow_rule(plan, catalog):
    for c in ("QA 4100", "QA 4200"):
        catalog.offerings[c].title = "Network Security"
    catalog.offerings["QA 4800"].title = "Network Security Cyber Malware Privacy"
    out = plan([need("QA 4XXX", count=9, unit="credits", name="Electives"), need("QA 4100", "QA 4200", name="Pick")],
               interests={"subjects": ["Security & privacy"]})
    assert all(p["complete"] for p in out["pathways"])


def test_graduation_goal(plan):
    reqs = [need("QA 3000"), need("QA 2000"), need("QA 1000")]
    ok, late = plan(reqs, graduation_term="Spring 2028"), plan(reqs, graduation_term="202708")
    assert ok["pathways"][0]["meets_graduation_term"] is True and ok["message"] is None
    assert late["pathways"][0]["meets_graduation_term"] is False and "Fall 2027" in late["message"]
    assert plan(reqs)["pathways"][0]["meets_graduation_term"] is None


@pytest.mark.parametrize("bad", [{"graduation_term": "someday"}, {"graduation_term": "202602"}, {"first_term": "2027"},
                                 {"credits_per_term": 20}, {"credits_per_term": 0}])
def test_bad_arguments(plan, bad):
    with pytest.raises(ValueError):
        plan([need("QA 1000")], **bad)


def test_prerequisite_cycles_do_not_hang(catalog, history):
    catalog.prereqs["QA 1000"] = prereq.course("QA 2000", "C")
    out = plan_pathways(catalog, history, completed={}, requirements=[need("QA 2000"), need("QA 4100")])
    assert out["pathways"][0]["unplanned"][0]["requirement"] == "QA 2000"


def test_starting_a_prerequisite_early_is_explained(plan):
    reqs = [need("QA 4300"), need("QA 4100"), need("QA 1000")]
    best = plan(reqs, credits_per_term=6, credit_limit=6)["pathways"][0]
    assert best["finish_term"] == "202708" and when(best)["QA 2900"] == "202702"
    assert "QA 2900" in best["first_term_note"] and "finishes sooner" in best["first_term_note"]
    assert plan([need("QA 4100")])["pathways"][0]["first_term_note"] is None


def test_dropped_course_is_never_scheduled(plan):
    best = plan([need("QA 3700", "QA 4100", name="Pick")])["pathways"][0]
    assert set(when(best)) == {"QA 4100"}
