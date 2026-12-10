"""Course overviews: exact facts come from code, and unsupported LLM statements are dropped."""
import json

import pytest

from buzzplan import prereq
from buzzplan.check import Catalog
from buzzplan.overview import WORK_UNKNOWN, check_answer, course_facts, course_overview, problems_in, readable

THREADS = [{"id": "data", "name": "Data", "groups": [
    {"name": "Databases", "kind": "required", "count": 1, "courses": ["BB 2000"]},
    {"name": "Extras", "kind": "choice", "count": 2, "courses": ["AA 1000", "CC 3000", "LL 2100"]}]}]


@pytest.fixture
def catalog(feed):
    text = json.dumps(feed)
    for letter in "ABCLOT":
        text = text.replace(f'"{letter} ', f'"{letter}{letter} ')
    feed = json.loads(text)
    feed["courses"]["BB 2000"][3] = ("Relational databases and query languages. Includes a project.Credit not allowed for both "
                                     "BB 2000 and BB 6000.")
    feed["courses"]["LL 2100"][3] = "Circuits and signals."
    feed["courses"]["TT 1000"][3] = ""
    return Catalog(feed)


def answer(**kw):
    return {"summary": "This course covers relational databases.", "background": "You should know the ideas from Intro A.",
            "core_concepts": [{"concept": "relational databases", "quote": "Relational databases"}],
            "work": [{"work": "a project", "quote": "Includes a project"}],
            "careers": [{"area": "Data Engineering", "why": "Uses relational databases."}], "preparation": "Review AA 1000.", **kw}


def sections(o):
    return {s["key"]: s for s in o["sections"]}


def overview(catalog, code="BB 2000", **kw):
    return course_overview(catalog, code, threads=THREADS, **kw)


def test_facts_written_by_code(catalog, fake_client, tmp_path):
    o = overview(catalog, client=fake_client([answer()]), cache_dir=tmp_path)
    s = sections(o)
    assert [s[k]["written_by"] for k in ("prerequisites", "related", "threads", "format")] == ["code"] * 4
    assert s["prerequisites"]["text"] == "AA 1000 (C or better)"
    assert s["threads"]["items"] == [{"text": "Data: required."}]
    related = [i["text"] for i in s["related"]["items"]]
    assert related == ["One of several ways to qualify for: CC 3000 Third C.", "Credit not allowed for both BB 2000 and BB 6000."]
    assert s["format"]["text"] == "3 credits, meets as lecture."


def test_llm_sections_kept_when_supported(catalog, fake_client, tmp_path):
    client = fake_client([answer()])
    o = overview(catalog, client=client, cache_dir=tmp_path)
    s = sections(o)
    assert o["source"] == "fake-model" and o["removed"] == [] and "catalog description" in o["label"]
    assert s["core_concepts"]["items"] == [{"text": "relational databases", "quote": "Relational databases"}]
    assert s["work"]["items"][0]["text"] == "a project" and s["work"]["text"] == ""
    assert s["careers"]["items"][0]["text"] == "Data engineering" and "doesn't list careers" in s["careers"]["note"]
    sent = client.calls[0][1][1]["content"]
    assert "BB 6000" not in sent and "CC 3000" not in sent  # only what the LLM is allowed to write about


@pytest.mark.parametrize("sentence, reason", [
    ("There are weekly homework assignments.", "homework"), ("You take two exams.", "exams"), ("You write Python code.", "python"),
    ("It leads to CC 3000.", "CC 3000"), ("You use PostgreSQL.", "postgresql"), ("You work in teams.", "teamwork"),
    ("It is a challenging course.", "difficulty"), ("You will get a job at Oracle.", "jobs"), ("You learn the Codd model.", "Codd"),
    ("Projects are 40% of the grade.", "percentage"), ("You finish with a presentation.", "presentations"),
])
def test_unsupported_sentences_are_dropped(catalog, sentence, reason):
    facts = course_facts(catalog, "BB 2000", THREADS)
    assert any(reason in p for p in problems_in(sentence, facts))
    checked, removed = check_answer(answer(summary="It covers relational databases. " + sentence), facts)
    assert checked["summary"] == "It covers relational databases." and len(removed) == 1


def test_supported_sentences_are_not_flagged(catalog):
    facts = course_facts(catalog, "BB 2000", THREADS)
    for s in ("It includes a project on query languages.", "You should know AA 1000 first.", "AI uses relational databases."):
        assert problems_in(s, facts) == []


def test_invented_concepts_and_work_are_dropped(catalog):
    facts = course_facts(catalog, "BB 2000", THREADS)
    checked, removed = check_answer(answer(
        core_concepts=[{"concept": "query languages", "quote": "databases ... query languages"},  # sloppy quote, real words
                       {"concept": "transaction logging", "quote": "Relational databases"}, {"concept": "indexes", "quote": "B-tree indexes"}],
        work=[{"work": "reading about databases", "quote": "Relational databases"}]), facts)
    assert [c["text"] for c in checked["core_concepts"]] == ["query languages"] and checked["work"] == []
    assert [r["section"] for r in removed] == ["core_concepts", "core_concepts", "work"]


def test_work_is_unknown_unless_the_catalog_says(catalog, fake_client, tmp_path):
    o = overview(catalog, "LL 2100", client=fake_client([answer(
        work=[{"work": "lab reports", "quote": "Circuits and signals"}], core_concepts=[])]), cache_dir=tmp_path)
    work = sections(o)["work"]
    assert work["text"] == WORK_UNKNOWN and work["written_by"] == "code"
    assert [i["text"] for i in work["items"]] == ["Has scheduled lab sections, according to the timetable."]
    assert sections(o)["core_concepts"]["written_by"] == "catalog"  # nothing survived, so the catalog's own words
    assert sections(o)["background"]["text"] == "The catalog lists no prerequisites."  # the LLM's text is ignored here


def test_rules_version(catalog, fake_client):
    o = overview(catalog)
    s = sections(o)
    assert o["source"] == "rules" and o["summary"] == "Relational databases and query languages."
    assert [i["text"] for i in s["core_concepts"]["items"]] == ["Relational databases and query languages"]
    assert s["work"]["items"][0]["text"] == "Includes a project"
    assert "Intro A (AA 1000)" in s["background"]["text"]
    json.dumps(o)
    broken = overview(catalog, client=fake_client([]), cache_dir="/nonexistent")
    assert broken["source"] == "rules" and broken["llm_error"]


def test_no_description_means_no_llm_call(catalog, fake_client):
    client = fake_client([])
    o = overview(catalog, "TT 1000", client=client)
    assert client.calls == [] and "no description" in sections(o)["core_concepts"]["text"]


def test_unknown_prerequisites_are_not_called_none(catalog):
    """A course that isn't offered has no prerequisite data, which isn't the same as having no prerequisites."""
    s = sections(course_overview(catalog, "CS 4460"))
    assert s["prerequisites"]["text"].startswith("Not known") and "no prerequisite data" in s["background"]["text"]
    with pytest.raises(ValueError):
        course_overview(catalog, "QQ 9999")


def test_cache(catalog, fake_client, tmp_path):
    client = fake_client([answer(), answer()])
    assert overview(catalog, client=client, cache_dir=tmp_path)["cached"] is False
    again = overview(catalog, client=client, cache_dir=tmp_path)
    assert again["cached"] is True and len(client.calls) == 1 and again["source"] == "fake-model"
    overview(catalog, client=client, cache_dir=tmp_path, term="202708")
    assert len(client.calls) == 2
    next(tmp_path.glob("*202702*")).write_text("{broken")
    client.json_responses.append(answer())
    assert overview(catalog, client=client, cache_dir=tmp_path)["cached"] is False


def test_readable_prerequisites():
    c = prereq.course
    assert readable(None) == "None"
    assert readable(prereq.all_of(c("CS 1332", "C"), prereq.any_of(c("MATH 1554", "D"), c("MATH 1X54", "T")))) == \
        "CS 1332 (C or better); and MATH 1554 or transfer credit for MATH 1X54"
    assert readable(prereq.any_of(c("AA 1"), c("BB 1"), prereq.all_of(c("CC 1"), c("DD 1")))) == "One of AA 1, BB 1 or (CC 1 and DD 1)"
