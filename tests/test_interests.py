"""Interest-based combos: the LLM only chooses among eligible courses, and code re-checks every pick."""
import json

import pytest

from buzzplan.check import Catalog
from buzzplan.interests import clean_interests, keyword_scores, recommend
from buzzplan.server import App


@pytest.fixture
def feed2(feed):
    """The test feed plus two electives with descriptions to match interests against."""
    def course(title, desc, period, days, crn):
        return [title, {"A": [crn, [[period, days, "Room 1", 0, ["Prof (P)"], 0, -1, -1]], 3, 0, 0, [], -1, "", [[], []]]}, None, desc]
    feed["courses"]["CS 4235"] = course("Intro to Info Security", "Network security, cryptography and attacks.", 2, "TR", "20")
    feed["courses"]["CS 4460"] = course("Info Visualization", "Visual design for data and user interaction.", 3, "TR", "21")
    feed["courses"]["CS 4100"] = course("Intro to Databases", "Relational databases and SQL.", 1, "TR", "22")
    return feed


REQS = [{"name": "Intro", "count": 1, "unit": "classes", "courses": ["A 1000"]},
        {"name": "Electives", "count": 6, "unit": "credits", "courses": ["CS 4XXX"]}]
SECURITY = {"goals": ["Security engineer"], "subjects": ["Security & privacy"], "notes": "network defense"}


def test_clean_interests_validates():
    assert clean_interests(None) == {"goals": [], "subjects": [], "notes": ""}
    assert clean_interests({"subjects": ["Robotics"], "notes": "  a\n b "})["notes"] == "a b"
    for bad in ("x", {"goals": "AI"}, {"subjects": ["x" * 61]}, {"notes": 3}):
        with pytest.raises(ValueError):
            clean_interests(bad)


def test_keyword_scores(feed2):
    scores, why = keyword_scores(Catalog(feed2), ["CS 4235", "CS 4460"], SECURITY)
    assert scores["CS 4235"] > scores.get("CS 4460", 0) and "Security & privacy" in why["CS 4235"]


def test_no_interests_gives_fastest_progress_only(feed2):
    r = recommend(Catalog(feed2), None, None, term="202702", requirements=REQS, target_credits=9)
    assert [c["title"] for c in r["combos"]] == ["Fastest degree progress"] and r["source"] == "rules"


def test_keyword_fallback_without_llm(feed2):
    r = recommend(Catalog(feed2), SECURITY, None, term="202702", requirements=REQS, target_credits=6)
    first = r["combos"][0]
    assert first["title"] == "Closest to your interests" and first["courses"][0]["course"] == "CS 4235"
    assert first["courses"][0]["why"] == "Matches Security & privacy, Security engineer"
    assert r["combos"][-1]["title"] == "Fastest degree progress"
    assert [p["course"] for p in r["combos"][-1]["courses"]] == ["A 1000", "CS 4100"]


def test_llm_combo_is_rechecked(feed2, fake_client):
    answer = {"combos": [
        {"title": "Security first", "summary": "Builds toward security engineering.", "courses": [
            {"course": "CS 4235", "requirement": "Electives", "why": "Cryptography and network attacks match your goal."},
            {"course": "CS 9999", "requirement": "Electives", "why": "Invented."},
            {"course": "C 3000", "requirement": "Electives", "why": "Not in any requirement."}]},
        {"title": "Security and data", "summary": "Mixes security with visualization.", "courses": [
            {"course": "CS 4235", "requirement": "Electives", "why": "Security."},
            {"course": "CS 4460", "requirement": "Electives", "why": "Data visualization."}]}]}
    client = fake_client(json_responses=[answer])
    r = recommend(Catalog(feed2), SECURITY, client, term="202702", requirements=REQS, completed={"B 2000": "A"},
                  target_credits=9)
    assert r["source"] == "fake-model"
    assert [c["title"] for c in r["combos"]] == ["Security first", "Security and data"]  # fastest == combo 1, merged
    sec = r["combos"][0]
    assert "also the fastest path" in sec["summary"]
    picks = {p["course"]: p for p in sec["courses"]}
    assert picks["CS 4235"]["why"].startswith("Cryptography") and picks["CS 4235"]["requirement"] == "Electives"
    assert {d["course"] for d in sec["dropped"]} == {"CS 9999", "C 3000"}
    assert set(picks) == {"CS 4235", "CS 4100", "A 1000"} and sec["credits"] == 9  # topped up to the target
    assert picks["A 1000"]["why"] == "Added to reach your credit target"
    assert {p["course"] for p in r["combos"][1]["courses"]} == {"CS 4235", "CS 4460", "A 1000"}
    # the prompt carries interests and public course data, never grades
    prompt = client.calls[0][1][1]["content"]
    assert "network defense" in prompt and '"A"' not in prompt and "B 2000" not in prompt
    assert '"courses_needed": 3' in prompt  # 9 target credits, nothing registered


def test_llm_failure_falls_back(feed2, fake_client):
    class Broken(fake_client):
        def chat_json(self, *a):
            raise RuntimeError("quota")
    r = recommend(Catalog(feed2), SECURITY, Broken(), term="202702", requirements=REQS, target_credits=6)
    assert r["source"] == "rules" and "quota" in r["llm_error"] and r["combos"][0]["title"] == "Closest to your interests"


def test_recommend_endpoint(feed2, fake_client):
    app = App(Catalog(feed2), None)
    r = app.recommend({"requirements": REQS, "interests": SECURITY, "target_credits": 6})
    assert r["combos"][0]["courses"][0]["course"] == "CS 4235"
    with pytest.raises(ValueError):
        app.recommend({"interests": {"goals": "x"}})
    assert json.dumps(r)  # JSON-serializable for the HTTP layer
