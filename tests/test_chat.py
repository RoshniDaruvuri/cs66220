"""Chat: the LLM only proposes; code decides what is allowed and reports what happened."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from buzzplan.chat import check_times, search_text
from buzzplan.check import Catalog
from buzzplan.server import App
from buzzplan.suggest import PlanBuilder

DIST = Path(__file__).resolve().parent.parent / "dist"
REQS = [{"name": "Intro", "count": 1, "unit": "classes", "courses": ["AA 1000"]},
        {"name": "Second", "count": 1, "unit": "classes", "courses": ["BB 2000", "CC 3000"]},
        {"name": "Labs", "count": 1, "unit": "classes", "courses": ["LL 2100"]}]


@pytest.fixture
def catalog(feed):
    """The shared fake term, with two-letter subjects so course codes are recognized in text."""
    text = json.dumps(feed)
    for letter in "ABCLOT":
        text = text.replace(f'"{letter} ', f'"{letter}{letter} ')
    return Catalog(json.loads(text))


def body(message, **kw):
    return {"messages": [{"role": "user", "content": message}], "requirements": REQS, "completed": ["AA 1000"],
            "plan": [{"course": "BB 2000", "section": "A", "meetings": [{"days": [0, 2], "start": 480, "end": 555}]}],
            "prefs": {"earliest": 480, "latest": 1080, "freeDay": -1, "gapWeight": "balanced"}, **kw}


def turn(*actions, reply="Trying that."):
    empty = dict.fromkeys(("course", "with_course", "earliest", "latest", "avoid_day", "free_day", "pace", "subjects", "goals", "credits"))
    return {"reply": reply, "actions": [{**empty, **a} for a in actions]}


def kept(answer):
    return [{k: v for k, v in a.items() if v is not None} for a in answer["actions"]]


def test_llm_actions_are_normalized(catalog, fake_client):
    client = fake_client([turn({"type": "move_course", "course": "bb2000", "earliest": "09:30"})])
    r = App(catalog, client).chat(body("swap the 8am class"))
    assert kept(r) == [{"type": "move_course", "course": "BB 2000", "earliest": 570}] and r["source"] == "fake-model"


def test_llm_cannot_add_what_the_student_cannot_take(catalog, fake_client):
    tries = {"CC 3000": {}, "AA 1000": {}, "OO 1000": {}, "ZZ 9999": {}, "LL 2100": {"notes": ["Student may not take LL 2100."]}}
    expected = {"CC 3000": "prerequisites not met", "AA 1000": "already completed", "OO 1000": "only offered Online",
                "ZZ 9999": "not offered", "LL 2100": "advisor note"}
    for course, extra in tries.items():
        completed = [] if course == "CC 3000" else ["AA 1000"]
        plan = [] if course == "CC 3000" else body("")["plan"]
        client = fake_client([turn({"type": "add_course", "course": course})])
        r = App(catalog, client).chat(body("add it", completed=completed, plan=plan, **extra))
        assert not r["actions"] and expected[course] in r["problems"][0], course


def test_llm_cannot_touch_courses_outside_the_plan(catalog, fake_client):
    client = fake_client([turn({"type": "remove_course", "course": "LL 2100"}, {"type": "launch_rocket"})])
    r = App(catalog, client).chat(body("drop it"))
    assert not r["actions"] and r["problems"] == ["LL 2100 isn't in your plan."]


def test_reply_naming_an_unknown_course_is_flagged(catalog, fake_client):
    r = App(catalog, fake_client([turn(reply="Take QQ 4321, it is great.")])).chat(body("what should I take?"))
    assert "QQ 4321" in r["problems"][0]
    r = App(catalog, fake_client([turn(reply="LL 2100 fills Labs.")])).chat(body("what should I take?"))
    assert not r["problems"]


def test_facts_sent_to_the_llm(catalog, fake_client):
    client = fake_client([turn()])
    App(catalog, client).chat(body("is LL 2100 a good idea?", completed={"AA 1000": "D"}, plan=[
        {"course": "AA 1000", "section": "A", "meetings": [{"days": [1, 3], "start": 660, "end": 735}]}]))
    sent = client.calls[0][1][1]["content"]
    facts = json.loads(sent.split("\n", 1)[1])
    lab = facts["courses_mentioned"][0]
    assert lab["status"] == "eligible" and lab["fills_requirement"] == ["Labs"]
    assert lab["schedule"] == "fits if AA 1000 is dropped or moved"
    assert lab["section_times"] == ["TueThu 11:00-12:15 + Fri 15:00-17:50"]
    assert '"D"' not in sent  # grades stay on the server


def test_falls_back_to_rules_when_the_llm_fails(catalog, fake_client):
    class Broken(fake_client):
        def chat_json(self, *a):
            raise RuntimeError("no quota")
    r = App(catalog, Broken()).chat(body("drop BB 2000"))
    assert kept(r) == [{"type": "remove_course", "course": "BB 2000"}] and "no quota" in r["llm_error"]


@pytest.mark.parametrize("message, expected", [
    ("swap the 8am class", {"type": "move_course", "course": "BB 2000", "earliest": 540}),
    ("move BB 2000 to the afternoon", {"type": "move_course", "course": "BB 2000", "earliest": 720}),
    ("No classes before 10", {"type": "set_preferences", "earliest": 600}),
    ("done by 3:30pm and nothing before 9", {"type": "set_preferences", "earliest": 540, "latest": 930}),
    ("nothing after 4", {"type": "set_preferences", "latest": 960}),
    ("keep Fridays free", {"type": "set_preferences", "free_day": 4}),
    ("replace BB 2000 with LL 2100", {"type": "replace_course", "course": "BB 2000", "with_course": "LL 2100"}),
])
def test_rules_understand_common_requests(catalog, message, expected):
    assert kept(App(catalog).chat(body(message))) == [expected]


def test_rules_explain_and_ask(catalog):
    app = App(catalog)
    assert "It fills Labs" in app.chat(body("why LL 2100?"))["reply"]
    assert "None of your classes start around 3 PM" in app.chat(body("swap the 3pm class"))["reply"]
    assert "Try" in app.chat(body("hello"))["reply"]


def test_suggested_prompts_work_without_an_llm(catalog):
    app = App(catalog)
    assert kept(app.chat(body("Swap my earliest class"))) == [{"type": "move_course", "course": "BB 2000", "earliest": 540}]
    assert kept(app.chat(body("No classes before 10 AM"))) == [{"type": "set_preferences", "earliest": 600}]
    assert app.chat(body("Why is each course in my plan?"))["reply"] == "BB 2000 fills Second."
    catalog.offerings["LL 2100"].description = "Neural networks and machine learning."
    assert app.chat(body("Which courses fit machine learning?"))["reply"] == "Courses you could take that match: LL 2100 (Lab course)."


def test_bad_requests(catalog):
    app = App(catalog)
    for bad in ({"messages": []}, {"messages": [{"role": "system", "content": "x"}]}, {"messages": [{"role": "user", "content": "x" * 1001}]},
                {"plan": ["BB 2000"]}, {"plan": [{"course": "BB 2000", "meetings": [{"days": ["Mon"], "start": 1, "end": 2}]}]}, {"prefs": []}):
        with pytest.raises(ValueError):
            app.chat({**body("hi"), **bad})


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node.js to run the browser scheduler")
def test_place_course_keeps_other_classes_where_they_are():
    script = """
    require(process.argv[1]); const P = globalThis.BuzzPlanner;
    const sec = (course, label, start) => ({id: course + label, courseId: course, code: course, label, credits: 3, meetings: [{days: [0], start, end: start + 50}]});
    const A = ['a', 'b', 'c'].map((l, i) => sec('A1', l, 480 + 120 * i)), B = [sec('B1', 'a', 600)];
    P.setCourses([{id: 'A1', code: 'A1', sections: A}, {id: 'B1', code: 'B1', sections: B}]);
    const prefs = {earliest: 480, latest: 1080, buffer: 10}, ids = r => r && r.map(s => s.id);
    console.log(JSON.stringify([
      ids(P.placeCourse(B, 'A1', prefs, s => s.meetings[0].start > 480)),        // b clashes with B1, so c
      ids(P.placeCourse(B, 'A1', prefs, s => s.id === 'A1b')),                     // only acceptable section clashes
      P.generate(['A1', 'B1'], {...prefs, allow: {A1: s => s.id === 'A1c'}}).map(r => ids(r.sections))]));
    """
    out = subprocess.run(["node", "-e", script, str(DIST / "planner.js")], capture_output=True, text=True, check=True).stdout
    assert json.loads(out) == [["B1a", "A1c"], None, [["A1c", "B1a"]]]


# --------------------------------------------------------------------------- topic search and time claims

def facts_for(client):
    return json.loads(client.calls[-1][1][1]["content"].split("\n", 1)[1])


def ask(app, *messages, **kw):
    return app.chat({**body(""), "messages": [{"role": "user", "content": m} for m in messages], **kw})


def test_matching_courses_carry_a_source_and_reply_sources(catalog, fake_client):
    catalog.offerings["LL 2100"].description = "Neural networks and machine learning."
    client = fake_client([turn(reply="LL 2100 covers machine learning.")])
    r = App(catalog, client).chat(body("any ML classes?"))
    found = facts_for(client)["matching_courses"]
    assert [(f["course"], f["source"]) for f in found] == [("LL 2100", "GT catalog, Spring 2027")] and "machine learning" in found[0]["matched"]
    assert r["sources"] == [{"course": "LL 2100", "title": "Lab course", "source": "GT catalog, Spring 2027"}]


def test_search_text_follows_the_conversation():
    say = lambda *texts: search_text([{"role": "user", "content": t} for t in texts])
    assert say("robotics classes?", "what about something more hands-on?") == "robotics classes? | what about something more hands-on?"
    assert say("robotics classes?", "what about databases?") == "what about databases?"
    assert say("swap the 8am class") == ""


def test_unavailable_matches_are_kept_apart(catalog, fake_client):
    catalog.offerings["CC 3000"].description = "Robotics."
    client = fake_client([turn()])
    ask(App(catalog, client), "robotics?", completed=[], plan=[])
    facts = facts_for(client)
    assert facts["matching_courses"] == [] and facts["on_topic_but_unavailable"][0]["course"] == "CC 3000"
    assert "prerequisites not met" in facts["on_topic_but_unavailable"][0]["status"]


def test_a_course_listed_twice_is_offered_under_the_code_that_counts(fake_client):
    client = fake_client([turn()])
    req = [{"name": "Electives", "count": 6, "unit": "credits", "courses": ["CS 4XXX"]}]
    ask(App(Catalog.load("202702"), client), "an information security policy class", requirements=req, plan=[], completed=[])
    facts = facts_for(client)
    found = {f["course"]: f for f in facts["matching_courses"]}
    assert "PUBP 4725" not in found and found["CS 4725"]["same_course_as"] == ["PUBP 4725"]


def test_adding_a_course_at_a_time_it_never_meets_is_refused(catalog, fake_client):
    client = fake_client([turn({"type": "add_course", "course": "LL 2100", "earliest": "13:00"}, reply="Trying LL 2100, which starts after 1pm.")])
    r = App(catalog, client).chat(body("add a lab after 1"))
    assert not r["actions"] and r["problems"] == ["LL 2100 has no section that starts at 1 PM or later. "
                                                  "It meets Tue/Thu 11 AM-12:15 PM and Fri 3 PM-5:50 PM."]


@pytest.mark.parametrize("reply, kept_reply, wrong", [
    ("Try BB 2000. It starts at 10am.", "Try BB 2000.", ["BB 2000"]),
    ("BB 2000 starts at 8:00 AM.", "BB 2000 starts at 8:00 AM.", []),
    ("BB 2000 starts after 9:30 a.m. and fills Second.", "", ["BB 2000"]),
    ("BB 2000 does not start after 10am.", "BB 2000 does not start after 10am.", []),
    ("BB 2000 ends by 9:15 AM.", "BB 2000 ends by 9:15 AM.", []),
    ("You want to replace BB 2000 with a lab that starts after 10am.", "You want to replace BB 2000 with a lab that starts after 10am.", []),
    ("No time is mentioned for BB 2000.", "No time is mentioned for BB 2000.", []),
])
def test_false_statements_about_times_are_removed(catalog, reply, kept_reply, wrong):
    assert check_times(reply, PlanBuilder(catalog, term="202702")) == (kept_reply, wrong)


def test_rules_say_so_when_no_course_matches(catalog):
    assert "found no Spring 2027 undergraduate course" in App(catalog).chat(body("any pottery classes?"))["reply"]
