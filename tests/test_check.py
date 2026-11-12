import pytest

from buzzplan import prereq as p
from buzzplan.check import Block, Catalog, check_plan, fallback_summary, parse_block, summarize, summary_payload


@pytest.fixture
def cat(feed):
    return Catalog(feed)


def statuses(result):
    return {c["course"]: c["status"] for c in result["courses"]}


def test_online_only_sections_excluded_on_atlanta(cat, feed):
    assert "O 1000" not in cat.offerings
    assert "O 1000" in Catalog(feed, campus=None).offerings


def test_valid_plan(cat):
    r = check_plan(cat, ["A 1000"], [])
    assert r["verdict"] == "valid"
    assert r["credits"] == 3
    assert r["schedules"]


def test_missing_prereq_and_low_grade(cat):
    r = check_plan(cat, ["B 2000"], {"A 1000": "D"})
    assert r["verdict"] == "invalid"
    reasons = " ".join(r["courses"][0]["reasons"])
    assert "Missing prerequisites" in reasons and "A 1000 (D)" in reasons
    assert check_plan(cat, ["B 2000"], {"A 1000": "B"})["verdict"] == "valid"


def test_or_prereq(cat):
    assert check_plan(cat, ["C 3000"], ["A 1000"])["verdict"] == "valid"  # grade unknown -> assumed, reported
    assert check_plan(cat, ["C 3000"], {"A 1000": "F"})["verdict"] == "invalid"


def test_not_offered(cat):
    r = check_plan(cat, ["ZZ 9999"])
    assert statuses(r)["ZZ 9999"] == "invalid"
    assert "Not offered" in r["courses"][0]["reasons"][0]


def test_time_conflict_in_every_combination(cat):
    # B 2000 and C 3000 both only meet MW 08:00
    r = check_plan(cat, ["B 2000", "C 3000"], {"A 1000": "A"})
    assert r["verdict"] == "invalid"
    assert r["issues"] == ["B 2000 and C 3000 conflict in every section combination."]
    assert set(statuses(r).values()) == {"invalid"}


def test_section_choice_avoids_conflict(cat):
    # A 1000 has a 09:30 section, so it can sit next to B 2000 at 08:00
    r = check_plan(cat, ["A 1000", "B 2000"], {"A 1000": "A"})
    picked = {s["course"]: s["section"] for s in r["schedules"][0]["sections"]}
    assert picked == {"A 1000": "B", "B 2000": "A"}


def test_blocked_times(cat):
    r = check_plan(cat, ["B 2000"], {"A 1000": "A"}, blocked=[parse_block("MW 0800-0900")])
    assert r["verdict"] == "invalid"
    assert "blocked" in r["courses"][0]["reasons"][0]
    assert check_plan(cat, ["A 1000"], blocked=[parse_block("MW 0800-0900")])["verdict"] == "valid"


def test_credit_limit(cat):
    r = check_plan(cat, ["A 1000", "L 2100"], credit_limit=6)
    assert r["verdict"] == "invalid"
    assert any("over your limit" in i for i in r["issues"])
    assert check_plan(cat, ["A 1000", "L 2100"], credit_limit=7)["verdict"] == "valid"


def test_linked_lab_is_scheduled_and_self_conflicting_lab_skipped(cat):
    r = check_plan(cat, ["L 2100"])
    labels = [s["section"] for s in r["schedules"][0]["sections"]]
    assert labels == ["A", "A01"]  # A02 clashes with its own lecture
    assert r["credits"] == 4
    assert any("linked" in a for a in r["assumptions"])
    # blocking Friday removes the only workable lab
    assert check_plan(cat, ["L 2100"], blocked=[parse_block("F")])["verdict"] == "invalid"


def test_tba_sections_dont_conflict(cat):
    assert check_plan(cat, ["T 1000", "B 2000"], {"A 1000": "A"})["verdict"] == "valid"


def test_custom_prereq_graph_and_needs_review(feed):
    graph = {"A 1000": {"type": "other", "text": "Permission of instructor"}}
    cat = Catalog(feed, graph, "my_method")
    r = check_plan(cat, ["A 1000", "L 2100"])
    assert statuses(r) == {"A 1000": "needs_review", "L 2100": "needs_review"}  # L 2100 not in this graph
    assert r["verdict"] == "needs_review"
    assert r["prereq_source"] == "my_method"


def test_parse_block():
    assert parse_block("F") == Block((4,))
    assert parse_block("Fri") == Block((4,))
    assert parse_block("TR 8:00-9:30") == Block((1, 3), 480, 570)
    with pytest.raises(ValueError):
        parse_block("X 0800-0900")


def test_summaries(cat, fake_client):
    r = check_plan(cat, ["B 2000"], {})
    assert "B 2000" in fallback_summary(r)
    payload = summary_payload(r)
    assert payload["courses"][0]["status"] == "invalid"
    client = fake_client(text="You need A 1000 first.")
    assert summarize(client, r) == "You need A 1000 first."
    assert '"verdict": "invalid"' in client.calls[0][1][1]["content"]


def test_concurrent_prereq_satisfied_by_plan(feed):
    cat = Catalog(feed, {"B 2000": p.course("A 1000", concurrent=True), "A 1000": None}, "m")
    assert check_plan(cat, ["A 1000", "B 2000"])["verdict"] == "valid"
