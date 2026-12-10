"""Server endpoints and chat answers for pathways, threads, course overviews and past offerings."""
import pytest

from buzzplan.check import Catalog
from buzzplan.server import App
from buzzplan.sources import load_gt_scheduler

REQS = [{"name": "Theory", "count": 1, "unit": "classes", "courses": ["CS 3510"]},
        {"name": "AI", "count": 1, "unit": "classes", "courses": ["CS 3600"]}]
STUDENT = {"completed": {"CS 1301": "A", "CS 1331": "A", "CS 1332": "B", "CS 2050": "A", "CS 2110": "B"}, "requirements": REQS}


@pytest.fixture(scope="module")
def app():
    return App(Catalog(load_gt_scheduler("202702")))


def test_pathways(app):
    r = app.pathways({**STUDENT, "target_credits": 6, "graduation_term": "Fall 2027"})
    first = r["pathways"][0]
    assert first["complete"] and first["meets_graduation_term"] and first["terms"][0]["label"] == "Spring 2027"
    assert {c["course"] for t in first["terms"] for c in t["courses"]} >= {"CS 3510", "CS 3600"}
    for bad in ({"graduation_term": 2028}, {"graduation_term": "someday"}, {"requirements": "all"}):
        with pytest.raises(ValueError):
            app.pathways({**STUDENT, **bad})


@pytest.mark.parametrize("goal, best", [
    ("low-level systems engineering at a company such as NVIDIA", "Systems and Architecture"),  # the proposal's example
    ("secure computers against attacks", "Cybersecurity and Privacy"),
    ("make video games", "Media"),
])
def test_threads_without_an_llm(app, goal, best):
    r = app.threads({"goal_text": goal, "completed": STUDENT["completed"]})
    assert r["source"] == "rules" and r["threads"][0]["name"] == best
    assert r["threads"][0]["progress"]["completed"] >= 1  # CS 2110 counts


def test_threads_rejects_bad_input(app):
    for bad in ({"goal_text": 5}, {"completed": "CS 1332"}, {"interests": []}):
        with pytest.raises(ValueError):
            app.threads(bad)


def test_overview(app):
    r = app.overview({"course": "cs 3510"})
    text = {s["key"]: s["text"] + " ".join(i["text"] for i in s["items"]) for s in r["sections"]}
    assert "CS 1332" in text["prerequisites"] and r["past_offerings"]
    assert "syllabus" in r["label"]
    for bad in ({}, {"course": "ZZ 9999"}, {"course": "x" * 50}):
        with pytest.raises(ValueError):
            app.overview(bad)


def ask(app, message):
    return app.chat({**STUDENT, "messages": [{"role": "user", "content": message}], "plan": [], "prefs": {}})


def test_chat_uses_threads_and_past_offerings(app, fake_client):
    assert ask(app, "which thread fits hardware and processors?")["reply"].startswith("Systems and Architecture looks closest.")
    assert "Past terms:" in ask(app, "why CS 4460?")["reply"] or "CS 4460" in ask(app, "why CS 4460?")["reply"]
    client = fake_client([{"reply": "Ok.", "actions": []}])
    ask(App(app.catalog, client), "which specialization suits robotics, and is CS 4460 in it?")
    facts = client.calls[0][1][1]["content"]
    assert "Embedded Devices" in facts and '"past_offerings"' in facts and '"official"' in facts
