from buzzplan import prereq as p
from buzzplan.tier2 import complete_plan, graph_analysis, match_requirements


def test_complete_preserves_alternatives_and_reports_gaps():
    graph = {"CS 3000": p.all_of(p.course("CS 2000"), p.any_of(p.course("CS 2100"), p.course("CS 2200"))),
             "CS 2000": None, "CS 2100": p.course("CS 1000")}
    result = complete_plan(graph, ["CS 3000"], ["CS 2000", "CS 2200"])
    by_code = {c["course"]: c for c in result["courses"]}
    assert by_code["CS 3000"]["status"] == "eligible"
    assert "CS 2200" in result["missing_data"]
    assert result["expressions"]["CS 3000"].count("OR") == 1


def test_graph_cycle_terminates():
    result = graph_analysis({"CS 1000": p.course("CS 2000"), "CS 2000": p.course("CS 1000")}, ["CS 1000"])
    assert result["cycles"] == [["CS 1000", "CS 2000", "CS 1000"]]


def test_group_deduplicates_and_validates_count():
    rules = {"name": "sample", "groups": [{"name": "choice", "count": 2, "courses": ["CS 1000", "CS 2000", "CS 3000"]}]}
    group = match_requirements(rules, ["CS1000", "CS 1000"], ["CS2000", "CS2000"])["groups"][0]
    assert group["completed"] == ["CS 1000"]
    assert group["planned"] == ["CS 2000"]
    assert group["remaining"] == 0
