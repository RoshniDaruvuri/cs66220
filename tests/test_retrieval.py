"""Topic search: finds courses in students' words, stays quiet when nothing fits, and is safe to share."""
import threading

import pytest

from buzzplan import retrieval
from buzzplan.check import Catalog
from buzzplan.retrieval import Retriever, has_topic, retriever_for, stem


@pytest.fixture(scope="module")
def catalog():
    return Catalog.load("202702")


@pytest.fixture(scope="module")
def search(catalog):
    retriever = Retriever(catalog)
    return lambda query, **kw: [h["course"] for h in retriever.search(query, **kw)]


def test_learning_alone_is_not_machine_learning(search):
    """The old keyword search returned Korean and Spanish service-learning courses here."""
    found = search("which courses fit machine learning?")
    assert "CS 4641" in found and not {"KOR 4150", "SPAN 4150"} & set(found)


@pytest.mark.parametrize("query, course", [
    ("any NLP classes?", "CS 4650"), ("HCI electives", "CS 3751"), ("OS", "CS 3210"), ("AI", "CS 3600"), ("robots", "ME 4451"),
    ("making computers understand human language", "CS 4650"), ("how to stop hackers", "CS 4262"), ("databases", "CS 4400"),
])
def test_students_words_find_the_catalogs(search, query, course):
    assert course in search(query)


@pytest.mark.parametrize("query", ["underwater basket weaving", "veterinary care for horses", "", "???", "swap the 8am class", "CS 3510"])
def test_returns_nothing_when_nothing_matches(search, query):
    assert search(query) == []


def test_results_say_why_and_respect_k(catalog):
    hits = Retriever(catalog).search("machine learning", k=3)
    assert len(hits) == 3 and set(hits[0]) == {"course", "score", "matched"}
    assert hits[0]["score"] >= hits[1]["score"] >= hits[2]["score"] and "learning" in hits[0]["matched"]


def test_allowed_filters_without_filling_up_with_weak_matches(search):
    assert search("machine learning", allowed={"CS 4641", "KOR 4150"}) == ["CS 4641"]
    assert search("machine learning", allowed=lambda c: c == "KOR 4150") == []


def test_boost_reorders_but_never_adds(search):
    plain = search("cybersecurity", k=20)
    assert search("cybersecurity", boost={"CS 4725": 10, "KOR 4150": 10}, k=20)[0] == "CS 4725" != plain[0]
    assert set(search("cybersecurity", boost={"KOR 4150": 10}, k=20)) == set(plain)


def test_same_course_under_two_departments(catalog):
    r = Retriever(catalog)
    assert r.same_course("CS 4725") == ["PUBP 4725"] and r.same_course("PSYC 3751") == ["CS 3751"]
    assert r.same_course("CS 4641") == [] and r.same_course("SPAN 4500") == []  # seminars in different languages


def test_undergraduate_courses_only(catalog):
    assert all("1000" <= c.split(" ")[1][:4] < "5000" for c in Retriever(catalog).docs)


def test_stemming_joins_forms_but_not_lookalikes():
    assert stem("robots") == stem("robotic") == stem("robotics")
    assert stem("biology") == stem("biological") and stem("securities") != stem("security")
    assert stem("physics") != stem("physical") and stem("stories") != stem("stores")


def test_has_topic():
    assert has_topic("robotics classes") and not has_topic("what about something more hands-on?") and not has_topic("no classes before 10")


def test_one_index_per_catalog_even_with_many_threads(catalog, monkeypatch):
    built, results = [], []
    original = Retriever.__init__
    monkeypatch.setattr(Retriever, "__init__", lambda self, *a, **kw: (built.append(1), original(self, *a, **kw))[1])
    monkeypatch.setattr(retrieval, "_cache", type(retrieval._cache)())
    threads = [threading.Thread(target=lambda: results.append(retriever_for(catalog).search("databases"))) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(built) == 1 and len(results) == 12 and all(r == results[0] for r in results)
