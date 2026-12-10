import json

import pytest

from buzzplan import history
from buzzplan.history import OfferingHistory, derive

TERMS = ["202308", "202402", "202405", "202408", "202502", "202505", "202508", "202602", "202605", "202608"]


def rows(**offered):
    """course_code=[terms] with underscores for spaces."""
    return OfferingHistory({"terms": TERMS, "courses": {
        c.replace("_", " "): {"regular": ts, "title": c, "credits": 3, "details_from": ts[-1]} for c, ts in offered.items()}})


def raw_section(credits=3, kind=0, campus=0):
    return ["1", [], credits, kind, campus, [], -1, "", [[], []]]


def feed(courses):
    return {"version": 3, "updatedAt": "x", "courses": courses,
            "caches": {"campuses": ["Georgia Tech-Atlanta *", "Online"], "scheduleTypes": ["Lecture*", "Directed Study*"]}}


def test_derive_keeps_only_regular_for_credit_atlanta_classes():
    data = derive({"202608": feed({
        "CS 1000": ["R&amp;D", {"A": raw_section(), "A01": raw_section(credits=0)}, {"id": "CS 900", "grade": "C"}],
        "CS 4699": ["Research", {"A": raw_section(kind=1)}, []],
        "CS 2000": ["Online", {"A": raw_section(campus=1)}, []],
        "CS 3000": ["Zero credit", {"A": raw_section(credits=0)}, []],
    })})
    assert set(data["courses"]) == {"CS 1000", "CS 4699"}
    row = data["courses"]["CS 1000"]
    assert (row["title"], row["credits"], row["regular"], row["details_from"]) == ("R&D", 3, ["202608"], "202608")
    assert data["courses"]["CS 4699"]["regular"] == [] and data["courses"]["CS 4699"]["directed"] == ["202608"]
    hist = OfferingHistory(data)
    assert hist.directed_only("CS 4699") and not hist.directed_only("CS 1000")
    assert hist.pattern("CS 4699")["label"] == "Only directed study or similar on record"


def test_derive_rejects_unknown_feed_versions():
    with pytest.raises(ValueError):
        derive({"202608": {**feed({}), "version": 4}})


@pytest.mark.parametrize("terms,label", [
    (["202308", "202402", "202408", "202502", "202508", "202602", "202608"], "Offered every spring and fall"),
    (TERMS, "Offered every spring and fall, and most summers"),
    (["202308", "202408", "202508", "202608"], "Usually fall only"),
    (["202402", "202502", "202602"], "Usually spring only"),
    (["202405", "202505", "202605"], "Usually summer only"),
    (["202308", "202402", "202408"], "Not offered since Fall 2024"),
    (["202608"], "Offered once, in Fall 2026"),
    (["202308", "202408", "202508", "202602", "202608"], "Usually fall, sometimes spring"),
])
def test_labels(terms, label):
    assert rows(XY_1000=terms).pattern("XY 1000")["label"] == label


def test_pattern_counts_and_unknown_course():
    hist = rows(XY_1000=["202308", "202602"])
    p = hist.pattern("xy1000")
    assert (p["spring"], p["summer"], p["fall"], p["last_offered"]) == ([1, 3], [0, 3], [1, 4], "202602")
    assert hist.pattern("XY 9999")["label"] == "No record" and hist.pattern("XY 9999")["last_offered"] is None


def test_likely_uses_the_same_season_and_says_it_is_an_estimate():
    hist = rows(XY_1000=["202308", "202408", "202508", "202608"])
    fall, spring = hist.likely("XY 1000", "202708"), hist.likely("XY 1000", "202802")
    assert fall["likely"] and fall["confidence"] == "high" and (fall["offered"], fall["total"]) == (4, 4)
    assert not spring["likely"] and spring["confidence"] == "high"
    assert "Estimate from past terms" in fall["text"] and 0 < spring["probability"] < fall["probability"] < 1


def test_likely_weights_recent_terms_more():
    hist = rows(NEW_1=["202508", "202608"], OLD_1=["202308", "202408"])
    assert hist.likely("NEW 1", "202708")["likely"] and not hist.likely("OLD 1", "202708")["likely"]


def test_likely_is_unknown_without_a_record():
    est = rows(XY_1000=["202608"]).likely("XY 9999", "202708")
    assert est["confidence"] == "unknown" and est["probability"] is None and not est["likely"]


def test_before_hides_later_terms():
    past = rows(XY_1000=["202408", "202608"], YZ_1000=["202608"]).before("202608")
    assert "202608" not in past.terms and past.offered("XY 1000") == ["202408"] and past.offered("YZ 1000") == []
    assert past.likely("YZ 1000", "202608")["confidence"] == "unknown"


def test_missing_prerequisites_are_unknown_not_none():
    hist = rows(XY_1000=["202608"])
    assert hist.prereqs("XY 1000") == (True, None)
    assert hist.prereqs("XY 9999") == (False, None)


def test_build_downloads_each_term_once(tmp_path, monkeypatch):
    (tmp_path / "raw").mkdir()
    (tmp_path / "raw" / "202608.json").write_text(json.dumps(feed({"CS 1000": ["T", {"A": raw_section()}, []]})))
    monkeypatch.setattr(history.urllib.request, "urlopen", lambda *a, **k: pytest.fail("cached term was downloaded again"))
    history.build(["202608"], tmp_path / "raw", tmp_path / "out" / "h.json")
    hist = OfferingHistory.load(tmp_path / "out" / "h.json")
    assert hist.terms == ["202608"] and hist.offered("CS 1000") == ["202608"]


def test_load_without_a_file_names_the_build_command(tmp_path):
    with pytest.raises(FileNotFoundError, match="--build"):
        OfferingHistory.load(tmp_path / "none.json")


def test_bundled_file_is_readable():
    hist = OfferingHistory.load()
    assert hist.terms[-1] == "202608" and len(hist.courses) > 3000
    assert hist.pattern("CS 3510")["label"].startswith("Offered every spring and fall")
