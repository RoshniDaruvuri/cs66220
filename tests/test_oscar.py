"""Live OSCAR checks: planned courses OSCAR doesn't list are replaced; seats and cancelled sections are reported.
OSCAR itself is faked here, so the tests never touch the network."""
import pytest

from buzzplan.check import Catalog
from buzzplan.oscar import Oscar, OscarUnavailable, offered_status, summarize
from buzzplan.server import App
from buzzplan.suggest import PlanBuilder
from conftest import section

ATL = "Georgia Tech-Atlanta *"


def row(code, crn, seq="A", campus=ATL, seats=5, wait=0, credits=3):
    subject, number = code.split(" ")
    return {"subject": subject, "courseNumber": number, "courseReferenceNumber": crn, "sequenceNumber": seq,
            "campusDescription": campus, "seatsAvailable": seats, "waitAvailable": wait, "creditHours": credits}


@pytest.fixture
def catalog(feed):
    c = feed["courses"]
    c["CS 1000"] = ["Intro", {"A": section("1", 0, "MW"), "B": section("2", 1, "MW")}, None, "desc"]
    c["CS 1050"] = ["Cancelled after the scrape", {"A": section("15", 2, "TR")}, None, "desc"]
    c["CS 1100"] = ["Backup", {"A": section("11", 3, "TR")}, None, "desc"]
    c["CS 6250"] = ["Networks", {"O01": section("40", 4, "", campus=1)}, None, "desc"]
    return Catalog(feed)


class FakeOscar:
    def __init__(self, rows=None, fail=False):
        self.rows, self.fail, self.calls = rows or {}, fail, []

    def __call__(self, term, codes):
        self.calls.append(list(codes))
        if self.fail:
            raise OscarUnavailable("Couldn't reach OSCAR (URLError).")
        return {c: self.rows.get(c, []) for c in codes}


LIVE = {"CS 1000": [row("CS 1000", "1"), row("CS 1000", "2", "B", seats=0, wait=4)],
        "CS 1100": [row("CS 1100", "11", seats=0, wait=2)]}
REQS = [{"name": "Core", "count": 2, "unit": "classes", "courses": ["CS 1000", "CS 1050", "CS 1100"]}]


def test_summarize_statuses(catalog):
    s = lambda code, rows: summarize(catalog, code, rows, "Spring 2027")
    assert s("CS 1000", LIVE["CS 1000"])["label"] == "5 seats open across 2 sections"
    assert s("CS 1100", LIVE["CS 1100"])["label"] == "Full · 2 waitlist spots left"
    assert s("CS 1100", [row("CS 1100", "11", seats=0, wait=0)])["status"] == "closed"
    assert s("CS 1050", [])["status"] == "not_listed"
    online = s("CS 6250", [row("CS 6250", "40", "O01", campus="Online")])
    assert online["status"] == "elsewhere" and "Only offered Online" in online["label"]
    gone = s("CS 1000", [row("CS 1000", "2", "B")])  # CRN 1 was cancelled after the timetable was scraped
    assert gone["cancelled_crns"] == ["1"] and "CRN 1" in gone["note"]
    lab = s("CS 1000", [row("CS 1000", "1", seats=2), row("CS 1000", "9", "A01", seats=40, credits=0)])
    assert lab["seats"] == 2 and lab["sections"] == 1  # lab seats don't count as course seats


def test_plan_replaces_course_oscar_does_not_list(catalog):
    fake = FakeOscar(LIVE)
    r = App(catalog, oscar=Oscar("202702", fetch=fake)).suggest({"requirements": REQS})
    assert [p["course"] for p in r["picks"]] == ["CS 1000", "CS 1100"]
    assert r["oscar"]["ok"] and r["oscar"]["removed"] == {"CS 1050": "Not listed in OSCAR for Spring 2027"}
    assert r["picks"][0]["oscar"]["status"] == "open" and r["picks"][1]["oscar"]["status"] == "full"
    assert fake.calls == [["CS 1000", "CS 1050"], ["CS 1100"]]  # CS 1000 came from the cache the second time


def test_cancelled_sections_are_planned_around(catalog):
    fake = FakeOscar({**LIVE, "CS 1000": [row("CS 1000", "2", "B")], "CS 1050": [row("CS 1050", "15")]})
    r = App(catalog, oscar=Oscar("202702", fetch=fake)).suggest({"requirements": REQS})
    assert r["oscar"]["cancelled_crns"] == ["1"] and [p["course"] for p in r["picks"]] == ["CS 1000", "CS 1050"]
    plan = PlanBuilder(catalog, term="202702", cancelled_crns={"1", "2"})
    assert plan.usable("CS 1000") == [] and plan.usable("CS 1100")


def test_registered_course_missing_from_oscar_is_flagged(catalog):
    fake = FakeOscar(LIVE)
    r = App(catalog, oscar=Oscar("202702", fetch=fake)).suggest(
        {"registered": [{"course": "CS 1050", "term": "Spring 2027"}], "requirements": []})
    assert r["picks"] == [] and "Registered, but OSCAR says: Not listed" in r["unfilled"][0]["reason"]


def test_oscar_down_keeps_the_timetable_plan(catalog):
    r = App(catalog, oscar=Oscar("202702", fetch=FakeOscar(fail=True))).suggest({"requirements": REQS})
    assert [p["course"] for p in r["picks"]] == ["CS 1000", "CS 1050"]
    assert r["oscar"] == {"ok": False, "error": "Couldn't reach OSCAR (URLError).", "removed": {}}


def test_recommend_is_checked_too(catalog):
    r = App(catalog, oscar=Oscar("202702", fetch=FakeOscar(LIVE))).recommend({"requirements": REQS})
    assert [p["course"] for p in r["combos"][0]["courses"]] == ["CS 1000", "CS 1100"] and r["oscar"]["ok"]
    assert list(r["oscar"]["removed"]) == ["CS 1050"]
    one = App(catalog, oscar=Oscar("202702", fetch=FakeOscar(LIVE))).suggest(
        {"requirements": [{"name": "Only", "count": 1, "unit": "classes", "courses": ["CS 1050"]}]})
    assert one["unfilled"][0]["reason"] == "CS 1050: not listed in OSCAR for Spring 2027 (checked live)."


def test_offered_status_from_timetable(catalog):
    s = offered_status(catalog, ["CS 1XXX", "CS 6250", "CS 4235"])
    assert s["CS 1XXX"]["offered"] == ["CS 1000", "CS 1050", "CS 1100"]
    assert s["CS 6250"] == {"offered": [], "elsewhere": {"CS 6250": ["Online"]}}
    assert s["CS 4235"] == {"offered": [], "elsewhere": {}}


def test_live_endpoint(catalog):
    app = App(catalog, oscar=Oscar("202702", fetch=FakeOscar(LIVE)))
    assert app.live({"courses": ["CS 1000"]})["courses"]["CS 1000"]["status"] == "open"
    for bad in ({}, {"courses": "CS 1000"}, {"courses": ["CS 1000"] * 17}):
        with pytest.raises(ValueError):
            app.live(bad)
    with pytest.raises(OscarUnavailable):
        App(catalog).live({"courses": ["CS 1000"]})
    with pytest.raises(ValueError):
        app.offered({"patterns": "CS 1000"})


def test_closed_course_is_replaced_unless_registered(catalog):
    closed = {**LIVE, "CS 1050": [row("CS 1050", "15", seats=0, wait=0)]}
    r = App(catalog, oscar=Oscar("202702", fetch=FakeOscar(closed))).suggest({"requirements": REQS})
    assert [p["course"] for p in r["picks"]] == ["CS 1000", "CS 1100"]
    assert r["oscar"]["removed"] == {"CS 1050": "Full, and the waitlist is full"}
    kept = App(catalog, oscar=Oscar("202702", fetch=FakeOscar(closed))).suggest(
        {"registered": [{"course": "CS 1050", "term": "Spring 2027"}]})
    assert kept["picks"][0]["course"] == "CS 1050" and kept["picks"][0]["oscar"]["status"] == "closed"
