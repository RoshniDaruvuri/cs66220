"""Lectures are planned together with their lab or recitation, in the browser scheduler and on the server."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from buzzplan.check import Catalog, parse_block
from buzzplan.server import App
from buzzplan.suggest import suggest_courses
from conftest import make_feed, section

PLANNER = Path(__file__).resolve().parent.parent / "dist" / "planner.js"
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js to run the browser scheduler")


def in_browser(feed, expression):
    script = ("require(process.argv[1]); const P = globalThis.BuzzPlanner;"
              "const term = P.normalizeLiveTerm(JSON.parse(require('fs').readFileSync(0, 'utf8')), '202702'); P.setCourses(term.courses);"
              "const units = code => term.courses.find(c => c.code === code).sections.map(s => s.label);"
              "const plan = (ids, prefs) => P.generate(ids, {latest: 1260, ...prefs}).map(p => p.sections.map(s => s.label));"
              f"console.log(JSON.stringify({expression}));")
    out = subprocess.run(["node", "-e", script, str(PLANNER)], input=json.dumps(feed), capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def lab(crn, period, days, stype=1):
    return section(crn, period, days, credits=0, stype=stype)


@needs_node
def test_lecture_is_planned_with_its_lab():
    assert in_browser(make_feed(), "units('L 2100')") == ["A + A01", "A + A02"]
    assert in_browser(make_feed(), "plan(['L2100'])") == [["A + A01"]]  # A02 overlaps its own lecture
    assert in_browser(make_feed(), "P.generate(['L2100'], {latest: 1260})[0].sections[0].crns") == ["5", "6"]
    assert in_browser(make_feed(), "plan(['L2100'], {freeDay: 4})") == []  # the only lab that works is on Friday


@needs_node
def test_labs_are_never_paired_by_guessing():
    feed = make_feed()
    feed["courses"]["P 2211"] = ["Physics", {"A": section("20", 0, "MW"), "B": section("21", 1, "MW"), "W01": lab("22", 5, "F")}, None, ""]
    feed["courses"]["Q 1000"] = ["Mixed", {"A": section("23", 0, "MW"), "A01": lab("24", 5, "F"), "B": section("25", 1, "MW")}, None, ""]
    assert in_browser(feed, "units('P 2211')") == []              # two lectures, and no lab shares a letter
    assert in_browser(feed, "units('Q 1000')") == ["A + A01"]     # B has no lab of its own
    assert in_browser(feed, "term.courses.find(c => c.code === 'P 2211').needsComponentReview") is True


@needs_node
def test_untimed_labs():
    feed = make_feed()
    feed["caches"]["scheduleTypes"].append("Unsupervised Laboratory*")
    feed["courses"]["U 4117"] = ["Own time", {"A": section("30", 0, "MW", credits=4), "AL": lab("31", 4, "", stype=2)}, None, ""]
    feed["courses"]["V 2110"] = ["Not set yet", {"A": section("32", 0, "MW", credits=4), "A01": lab("33", 4, "")}, None, ""]
    assert in_browser(feed, "units('U 4117')") == ["A + AL"]
    assert in_browser(feed, "units('V 2110')") == []


@needs_node
def test_labs_at_the_same_time_count_as_one_option():
    feed = make_feed()
    feed["courses"]["L 2100"][1]["A03"] = lab("40", 5, "F")  # same time as A01
    assert in_browser(feed, "plan(['L2100'])") == [["A + A01"]]


def needs(course):
    return [{"name": "Rule", "count": 1, "unit": "classes", "courses": [course]}]


def test_server_picks_only_what_the_calendar_can_place(feed):
    run = lambda **kw: suggest_courses(Catalog(feed), term="202702", requirements=needs("L 2100"), **kw)
    assert [p["course"] for p in run(available={"L 2100": [["5", "6"]]})["picks"]] == ["L 2100"]
    assert not run(available={"L 2100": [["5", "99"]]})["picks"]
    assert not run(available={"A 1000": [["1"]]})["picks"]


def test_travel_buffer_counts_when_picking_courses(feed):
    feed["courses"]["N 1000"] = ["Next door", {"A": section("50", 3, "TR")}, None, ""]  # starts 15 min after L 2100 ends
    reqs = needs("L 2100") + [{"name": "Other", "count": 1, "unit": "classes", "courses": ["N 1000"]}]
    count = lambda buffer: len(suggest_courses(Catalog(feed), term="202702", requirements=reqs, buffer=buffer)["picks"])
    assert count(10) == 2 and count(20) == 1


def test_reason_names_the_time_to_free_up(feed):
    r = suggest_courses(Catalog(feed), term="202702", requirements=needs("L 2100"), blocked=[parse_block("F")])
    assert "also needs F 3:00pm-5:50pm" in r["unfilled"][0]["reason"]


def test_time_clash_is_not_reported_as_credit_target(feed):
    reqs = needs("L 2100") + [{"name": "Other", "count": 1, "unit": "classes", "courses": ["A 1000"]}]
    r = suggest_courses(Catalog(feed), term="202702", requirements=reqs, target_credits=3, blocked=[parse_block("F")])
    assert [p["course"] for p in r["picks"]] == ["A 1000"]
    assert "no section fits your available times" in r["unfilled"][0]["reason"]


def test_endpoint_accepts_sections(feed):
    app = App(Catalog(feed))
    body = {"requirements": needs("L 2100"), "available": {"L 2100": [["5", "6"]]}, "buffer": 10}
    assert app.suggest(body)["picks"]
    for bad in ({"L 2100": "5"}, {"L 2100": [[5]]}, {"L 2100": ["5"]}):
        with pytest.raises(ValueError):
            app.suggest({**body, "available": bad})
