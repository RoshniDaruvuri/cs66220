"""DegreeWorks audit parsing. The audit below is fictional; it mirrors the layout pypdf extracts from GT audits."""
import json
import threading
import urllib.request

import pytest

from buzzplan.audit import parse_audit, parse_course_list, planning_record
from buzzplan.check import Catalog, check_plan
from buzzplan.server import App, make_handler

AUDIT = """Georgia Tech Burdell, George - 900000000
Georgia Tech
Student name Burdell, George
Student ID 900000000
Degree BS in Computer Science
Audit date 10/01/2026  9:15 AM
Degree progress
Overall GPA
3.50
Level Undergraduate Semester   Classification Junior   Major Computer Science   Program BSCS   Concentration Intelligence and
Devices   College College of Computing
BSCS - Degree Requirements INCOMPLETE
Credits required: 122 Credits applied:  80 Catalog year:  2025-2026 GPA: 3.50
Major Requirements Still needed: See BSCS - Major Requirements section
BSCS - Major Requirements INCOMPLETE
Catalog year:  2025-2026 GPA: 3.50
Course Title Grade Credits Term Repeated
Core
Programming CS 1331 Intro-Object Orient Prog A 3 Fall 2024
CS 1332 Data Struct & Algorithms B 3 Spring 2025
Systems CS 2110 Computer Organiz&Program IP (4) Fall 2026
Theory Still needed: 1 Class in CS 3510 or 3511
Electives Still needed: 6 Credits in CS 4@ or
CSE 4@
Lab Science Still needed: 1 Class in PHYS 2211 and 2212
Fall Through Credits applied: 3 Classes applied: 1
Course Title Grade Credits Term Repeated
MUSI 1000 Music Elective IP (3) Spring 2027
In-progress and Preregistered Credits applied: 7 Classes applied: 2
Course Title Grade Credits Term Repeated
CS 2110 Computer Organiz&Program IP (4) Fall 2026
MUSI 1000 Music Elective IP (3) Spring 2027
Exceptions
Type Description Created on Created by
Remove Course and/or
Change the Limit
CS 3511 applied here 09/14/2026 Doe, Jane MSCS - OTHER Requirements Yes
Notes
Description Created on Created by
Student should take CS 3511 instead of CS 3510.,,,-Jane Doe 08/01/2026 Doe, Jane
Legend
Complete Not complete
"""


@pytest.fixture
def parsed():
    return parse_audit(AUDIT)


def test_header_and_privacy(parsed):
    assert parsed["audit"] == {"degree": "BS in Computer Science", "audit_date": "2026-10-01",
                               "catalog_year": "2025-2026", "major": "Computer Science",
                               "concentration": "Intelligence and Devices"}
    blob = json.dumps(parsed)
    for secret in ("Burdell", "900000000", "3.50", "Jane", "Doe"):
        assert secret not in blob


def test_courses_and_status(parsed):
    by = {c["course"]: c for c in parsed["courses"]}
    assert by["CS 1331"]["status"] == "completed" and by["CS 1331"]["grade"] == "A"
    assert by["CS 1332"]["counts_toward"] == ["BSCS - Major Requirements: Programming"]
    assert by["CS 2110"]["status"] == "in_progress" and by["CS 2110"]["credits"] == 4
    assert by["MUSI 1000"]["status"] == "registered" and by["MUSI 1000"]["fall_through"]
    assert len(by) == 4  # the in-progress summary list doesn't duplicate rows


def test_requirements(parsed):
    reqs = {r["name"]: r for r in parsed["requirements"]}
    assert set(reqs) == {"Theory", "Electives", "Lab Science"}  # "See ... section" is skipped
    assert reqs["Theory"]["courses"] == ["CS 3510", "CS 3511"] and reqs["Theory"]["count"] == 1
    assert reqs["Electives"]["unit"] == "credits" and reqs["Electives"]["courses"] == ["CS 4XXX", "CSE 4XXX"]
    assert reqs["Lab Science"]["parsed"] is False and reqs["Lab Science"]["warnings"]  # "and" isn't modelled


def test_notes_and_conflict_warning(parsed):
    assert parsed["notes"] == ["Student should take CS 3511 instead of CS 3510."]
    theory = next(r for r in parsed["requirements"] if r["name"] == "Theory")
    assert "advisor note" in theory["warnings"][0]
    assert parsed["warnings"] == ["MUSI 1000 doesn't count toward any requirement (Fall Through)."]


def test_planning_record(parsed):
    rec = planning_record(parsed)
    assert rec["completed"] == {"CS 1331": "A", "CS 1332": "B"}
    assert rec["in_progress"] == ["CS 2110"] and rec["registered"] == ["MUSI 1000"]


def test_course_list_subject_carryover():
    assert parse_course_list("CS 6250 or 6262 or CSE 6220") == (["CS 6250", "CS 6262", "CSE 6220"], True)
    assert parse_course_list("CS 4@ except CS 4699")[1] is False


def test_in_progress_counts_toward_prereqs(feed):
    r = check_plan(Catalog(feed), ["B 2000"], completed=[], in_progress=["A 1000"])
    b = r["courses"][0]
    assert b["prereq_status"] == "met" and any("taking it now" in n for n in b["notes"])
    r = check_plan(Catalog(feed), ["A 1000"], in_progress=["A 1000"])
    assert any("taking this now" in n for n in r["courses"][0]["notes"])


def test_audit_endpoint(feed, tmp_path, monkeypatch):
    from http.server import ThreadingHTTPServer
    monkeypatch.setenv("BUZZPLAN_QUIET", "1")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(Catalog(feed), None, dist=tmp_path)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/api/audit"
    try:
        req = urllib.request.Request(url, json.dumps({"text": AUDIT}).encode(), {"Content-Type": "application/json"})
        body = json.loads(urllib.request.urlopen(req).read())
        assert len(body["courses"]) == 4
        req = urllib.request.Request(url, json.dumps({"text": "hello"}).encode(), {"Content-Type": "application/json"})
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        assert e.value.code == 400
    finally:
        httpd.shutdown()


# --------------------------------------------------------------------------- planning from an audit
from buzzplan.suggest import restricted_courses, suggest_courses, term_label  # noqa: E402


def test_restricted_courses_only_from_restrictive_notes():
    notes = ["Student cannot take CS 7641, CSE 6740/ISYE 6740, or 7637 for this degree.", "CS 4365 to Options"]
    assert set(restricted_courses(notes)) == {"CS 7641", "CSE 6740", "ISYE 6740", "ISYE 7637"}
    assert term_label("202702") == "Spring 2027" and term_label("202608") == "Fall 2026"


def _suggest(feed, **kw):
    kw.setdefault("term", "202702")
    return suggest_courses(Catalog(feed), **kw)


def test_suggest_fills_requirements_and_explains_gaps(feed):
    reqs = [{"name": "Intro", "count": 1, "unit": "classes", "courses": ["A 1000"]},
            {"name": "Chain", "count": 1, "unit": "classes", "courses": ["C 3000"]},
            {"name": "Labs", "count": 4, "unit": "credits", "courses": ["L 2XXX"]},
            {"name": "Online", "count": 1, "unit": "classes", "courses": ["O 1000"]}]
    r = _suggest(feed, requirements=reqs)
    assert [p["course"] for p in r["picks"]] == ["A 1000", "L 2100"]  # A 1000 first: it unlocks C 3000
    why = {u["requirement"]: u["reason"] for u in r["unfilled"]}
    assert "prerequisites not met" in why["Chain"] and "only offered Online" in why["Online"]


def test_suggest_uses_in_progress_and_skips_taken(feed):
    reqs = [{"name": "Next", "count": 1, "unit": "classes", "courses": ["A 1000", "B 2000"]}]
    r = _suggest(feed, requirements=reqs, in_progress=["A 1000"])
    assert [p["course"] for p in r["picks"]] == ["B 2000"]
    assert "A 1000" in r["picks"][0]["note"]


def test_suggest_keeps_registered_and_respects_conflicts_and_notes(feed):
    # B 2000 only meets MW 08:00, so C 3000 (also only MW 08:00) can never fit next to it.
    feed["courses"]["CS 2100"] = feed["courses"]["L 2100"]  # notes name real-style (2-5 letter) subjects
    reqs = [{"name": "Any", "count": 3, "unit": "classes", "courses": ["A 1000", "C 3000", "CS 2100"]}]
    r = _suggest(feed, completed={"A 1000": "A", "B 2000": "B"}, requirements=reqs,
                 registered=[{"course": "B 2000", "term": "Spring 2027"}], notes=["Student may not take CS 2100."])
    picks = [p["course"] for p in r["picks"]]
    assert picks == ["B 2000"] and r["picks"][0]["reason"] == "Already registered for Spring 2027"
    reason = r["unfilled"][0]["reason"]
    assert "C 3000: conflicts" in reason and "CS 2100: ruled out by an advisor note" in reason


def test_suggest_stops_at_credit_target(feed):
    reqs = [{"name": "Many", "count": 3, "unit": "classes", "courses": ["A 1000", "L 2100", "T 1000"]}]
    r = _suggest(feed, requirements=reqs, target_credits=3)
    assert len(r["picks"]) == 1 and r["unfilled"][0]["reason"].startswith("Partly planned (1 of 3 classes). Credit target")


def test_suggest_explains_courses_the_calendar_cannot_schedule(feed):
    reqs = [{"name": "Lab", "count": 1, "unit": "classes", "courses": ["L 2100"]}]
    r = _suggest(feed, requirements=reqs, available=["A 1000"])  # the browser couldn't schedule L 2100
    assert not r["picks"] and "the calendar can't schedule" in r["unfilled"][0]["reason"]


def test_suggest_endpoint_validates(feed):
    app = App(Catalog(feed), None)
    assert app.suggest({"requirements": [{"name": "x", "count": 1, "courses": ["A 1000"]}]})["picks"]
    for bad in ({"registered": ["A 1000"]}, {"target_credits": 0}, {"available": "A 1000"}):
        with pytest.raises(ValueError):
            app.suggest(bad)


def test_registered_course_kept_even_outside_preferred_times(feed):
    from buzzplan.check import parse_block
    r = _suggest(feed, registered=[{"course": "B 2000", "term": "Spring 2027"}], blocked=[parse_block("MW 0800-0930")])
    assert [p["course"] for p in r["picks"]] == ["B 2000"] and r["picks"][0]["outside_preferences"]
