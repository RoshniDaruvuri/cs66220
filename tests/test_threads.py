"""Threads: parsing catalog pages, splitting pairs into threads, progress, and keeping the LLM to official data."""
import json

import pytest

from buzzplan import threads as T
from buzzplan.check import Catalog


def row(code, title, cls="even", hours="3", inner=""):
    link = f'<a href="/search/?P=x" title="{code}" class="bubblelink code" onclick="x">{code.replace(" ", "&#160;")}</a>'
    return f'<tr class="{cls}"><td class="codecol">{inner}{link}</td><td>{title} <sup>1</sup></td><td class="hourscol">{hours}</td></tr>'


def header(text):
    return f'<tr class="odd areaheader "><td colspan="2"><span class="courselistcomment areaheader ">{text}</span></td><td class="hourscol"></td></tr>'


def select(text, hours="3"):
    return f'<tr class="odd"><td colspan="2"><span class="courselistcomment">{text}</span> <sup>1</sup></td><td class="hourscol">{hours}</td></tr>'


def option(code, title):
    return row(code, title, hours="", inner='<div style="margin-left:20px;" class="blockindent">')


def table(*rows):
    return '<table class="sc_courselist"><tbody>' + " ".join(rows) + "</tbody></table>"


# Trimmed from the format of catalog.gatech.edu thread-pair pages (accessed 2026-12-10).
PAGE = table(
    header("Concentration"),
    row("CS 2200", "Computer Systems and Networks", hours="4"),
    row("CS 3510", "Design and Analysis of Algorithms"),
    '<tr class="orclass odd"><td class="codecol orclass">or <a href="x" title="CS 3511" class="bubblelink code" onclick="x">CS 3511</a></td>'
    '<td colspan="2"> Design and Analysis of Algorithms, Honors</td></tr>',
    select("Select nine credit hours of the following for Society and Systems:", "9"),
    option("CS 4117", "Introduction to Malware Reverse Engineering"), option("CS 4238", "Computer Systems Security"),
    option("CS 4262", "Network Security"),
    header("Other Required Courses"),
    select("Select one of the following:"),
    option("MATH 3215", "Introduction to Probability and Statistics"),
    '<tr class="orclass even"><td class="codecol orclass">or <div class="blockindent"><a href="x" title="ISYE 2027" class="bubblelink code" '
    'onclick="x">ISYE 2027</a><br/><span class="blockindent">&amp; <a href="x" title="ISYE 3030" class="bubblelink code" onclick="x">ISYE 3030</a>'
    "</span></div></td><td colspan=\"2\"> Probability with Applications</td></tr>",
    select("Free Electives", "4"),
) + ('<dl class="sc_footnotes"><dt><sup>1</sup></dt><dd><p class="noindent">Minimum grade of C required.</p></dd>'
     '<dt><sup>3</sup></dt><dd><p>If <span><a href="x" class="bubblelink code">CS 4262</a></span> is successfully completed, both requirements '
     "are fulfilled.</p></dd></dl>")


def test_parse_requirements_from_saved_html():
    rows = T.parse_requirements(PAGE)
    assert [(r["kind"], r["name"], r["count"], r["courses"]) for r in rows] == [
        ("required", "Computer Systems and Networks", 1, ["CS 2200"]),
        ("required", "Design and Analysis of Algorithms", 1, ["CS 3510", "CS 3511"]),
        ("choice", "Society and Systems", 3, ["CS 4117", "CS 4238", "CS 4262"]),  # nine credit hours = three courses
        ("choice", "Select one of the following", 1, ["MATH 3215"]),
    ]
    assert rows[0]["credits"] == 4 and rows[2]["credits"] == 9
    assert rows[3]["together"] == [["ISYE 2027", "ISYE 3030"]]  # only counts when both are taken
    assert rows[2]["titles"]["CS 4262"] == "Network Security"
    assert T.parse_notes(PAGE) == ["If CS 4262 is successfully completed, both requirements are fulfilled."]


def test_thread_index_survives_a_wrong_link():
    """One of the catalog's two links for a pair can point at a page that doesn't exist."""
    page = ('<h3>Media</h3><p>Where computing meets <b>design</b>.</p><ul><li><a href="/programs/a-b-computer-science-bs/">Theory &amp; Media</a></li>'
            '<li><a href="/programs/a-c-computer-science-bs/">People &amp; Media</a></li></ul>'
            '<h3>People</h3><p>Users.</p><ul><li><a href="/programs/wrong-computer-science-bs/">Media &amp; People</a></li>'
            '<li><a href="/programs/b-c-computer-science-bs/">Theory &amp; People</a></li></ul>'
            '<h3>Theory</h3><p>Proofs.</p><ul><li><a href="/programs/a-b-computer-science-bs/">Media &amp; Theory</a></li>'
            '<li><a href="/programs/b-c-computer-science-bs/">People &amp; Theory</a></li></ul><h2>Next</h2>')
    descriptions, pairs = T.parse_thread_index(page)
    assert descriptions == {"Media": "Where computing meets design.", "People": "Users.", "Theory": "Proofs."}
    assert len(pairs) == 3 and len(pairs["Media", "People"]) == 2 and len(pairs["Media", "Theory"]) == 1


def req(name, *courses, count=1, kind="choice", section="Concentration"):
    return {"section": section, "kind": kind, "name": name, "count": count, "credits": 3 * count, "courses": list(courses),
            "together": [], "titles": {c: name for c in courses}}


def pages():
    shared = req("Intro", "CS 1331", kind="required", section="Field of Study")
    a, b, c = req("Alpha group", "CS 4001", "CS 4002", "CS 4003", count=2), req("Beta", "CS 3001", kind="required"), req("Gamma", "CS 3002", kind="required")
    both = req("Systems", "CS 2200", kind="required")  # needed by Alpha and Beta, not by Gamma
    return {"ab": {"threads": ["Alpha", "Beta"], "rows": [shared, a, b, both], "notes": []},
            "ac": {"threads": ["Alpha", "Gamma"], "rows": [shared, {**a, "courses": ["CS 4001", "CS 4002"], "count": 1}, c, both], "notes": ["n"]},
            "bc": {"threads": ["Beta", "Gamma"], "rows": [shared, b, c, both, req("Odd", "CS 4999")], "notes": []}}


def test_pairs_are_split_into_threads():
    d = T.derive_threads({"Alpha": "", "Beta": "", "Gamma": ""}, pages())
    groups = {t["name"]: {g["name"]: g for g in t["groups"]} for t in d["threads"]}
    assert set(groups["Alpha"]) == {"Alpha group", "Systems"} and set(groups["Beta"]) == {"Beta", "Systems"}
    assert [g["name"] for g in d["common"]] == ["Intro"]
    # on every page, so Gamma gets it too, but marked as unconfirmed
    assert groups["Gamma"]["Systems"]["confirmed"] is False and "doesn't show" in groups["Gamma"]["Systems"]["note"]
    assert groups["Gamma"]["Gamma"]["confirmed"] is True
    by_url = {p["url"]: p for p in d["pairs"]}
    assert by_url["bc"]["extra"] == [{"name": "Odd", "count": 1, "courses": ["CS 4999"]}]
    assert by_url["ac"]["notes"] == ["n"]
    assert [x["group"] for p in d["pairs"] for x in p["differences"]] == ["Alpha group"]  # the one page that words it differently


def test_verify_reports_courses_missing_from_a_page():
    d = T.derive_threads({"Alpha": "", "Beta": "", "Gamma": ""}, pages())
    text = {u: " ".join(c for r in p["rows"] for c in r["courses"]) for u, p in pages().items()}
    text["ab"] = text["ab"].replace("CS 3001", "")
    assert T.verify(d, text) == ["CS 3001 (beta: Beta) not on ab"]


def test_saved_thread_data_is_consistent():
    data = T.load_thread_data()
    assert len(data["threads"]) == 9 and len(data["pairs"]) == 36 and data["accessed"]
    for t in data["threads"]:
        assert t["description"] and t["groups"] and len(t["sources"]) == 9  # program page + eight pair pages
        for g in t["groups"]:
            assert 1 <= g["count"] <= len(g["courses"]) and len(set(g["courses"])) == len(g["courses"])
    ids = {t["id"] for t in data["threads"]}
    assert {frozenset(p["threads"]) for p in data["pairs"]} == {frozenset((a, b)) for a in ids for b in ids if a != b}


def test_saved_threads_agree_with_the_existing_pair_file():
    old = json.loads((T.DATA / "thread_groups.json").read_text())
    groups = {g["name"]: g for t in T.load_threads() if t["id"] in ("artificial-intelligence", "cybersecurity-privacy") for g in t["groups"]}
    for g in old["groups"]:
        assert set(groups[g["name"]]["courses"]) == set(g["courses"]) and groups[g["name"]]["count"] == g["count"]


# --------------------------------------------------------------------------- recommending

DATA = {
    "accessed": "2026-12-10", "titles": {"ZZ 9000": "Unoffered Robots"}, "common": [],
    "threads": [
        {"id": "robots", "name": "Robots", "description": "Machines that move.", "sources": ["u"], "groups": [
            {"name": "Base", "kind": "required", "count": 1, "credits": 3, "courses": ["AA 1000"]},
            {"name": "Pick two", "kind": "choice", "count": 2, "credits": 6, "courses": ["AA 1000", "BB 2000", "ZZ 9000"]},
            {"name": "Pick one", "kind": "choice", "count": 1, "credits": 3, "courses": ["BB 2000"]}]},
        {"id": "books", "name": "Books", "description": "Reading.", "sources": ["u"], "groups": [
            {"name": "Core", "kind": "required", "count": 1, "credits": 3, "courses": ["CC 3000"]}]},
        {"id": "maps", "name": "Maps", "description": "Places.", "sources": ["u"], "groups": [
            {"name": "Core", "kind": "required", "count": 1, "credits": 3, "courses": ["LL 2100"]}]}],
    "pairs": [{"threads": ["books", "robots"], "url": "pair-url", "notes": ["counts twice"], "differences": [], "extra": []}],
}


@pytest.fixture
def catalog(feed):
    text = json.dumps(feed)
    for letter in "ABCLOT":
        text = text.replace(f'"{letter} ', f'"{letter}{letter} ')
    feed = json.loads(text)
    feed["courses"]["AA 1000"][3] = "Robot motion and kinematics. Includes a project."
    feed["courses"]["BB 2000"][3] = "Sensors for autonomous machines."
    feed["courses"]["CC 3000"][3] = "Novels and poems."
    return Catalog(feed)


def recommend(catalog, goal="I want to design robots", **kw):
    return T.recommend_threads(catalog, kw.pop("interests", None), goal_text=goal, data=DATA, **kw)


def pick(thread, *courses, fit="You like robots."):
    return {"thread": thread, "fit": fit, "courses": [{"course": c, "concept": q, "why": w} for c, q, w in courses]}


def test_progress_counts_each_course_once(catalog):
    robots = DATA["threads"][0]
    p = T.thread_progress(catalog, robots, {"AA 1000": "A"}, ["BB 2000"])
    assert (p["completed"], p["in_progress"], p["left"], p["total"]) == (1, 1, 2, 4)
    assert sum(len(g["completed"]) + len(g["in_progress"]) for g in p["groups"]) == 2
    assert {"course": "ZZ 9000", "offered": False} in p["groups"][1]["options"]
    low = T.thread_progress(catalog, robots, {"AA 1000": "D"})
    assert low["completed"] == 0 and low["below_c"] == ["AA 1000"]
    assert any(o["course"] == "AA 1000" for o in low["groups"][0]["options"])  # can still be retaken


def test_progress_moves_a_course_to_make_room():
    groups = [{"courses": ["X", "Y"], "count": 1}, {"courses": ["X"], "count": 1}]
    assert T._assign(groups, ["X", "Y"]) == {"X": 1, "Y": 0}


def test_keyword_mode_explains_the_match(catalog):
    r = recommend(catalog)
    assert r["source"] == "rules" and r["threads"][0]["id"] == "robots" and r["threads"][0]["why_source"] == "rules"
    c = {c["course"]: c for c in r["threads"][0]["courses"]}
    assert c["AA 1000"]["concept"] == "Robot motion and kinematics." and '"robot"' in c["AA 1000"]["why"]
    assert c["ZZ 9000"]["offered"] is False and c["ZZ 9000"]["concept"] == ""
    assert "job outcomes" in r["disclaimer"] and r["threads"][0]["offered"] == ["AA 1000", "BB 2000"]
    json.dumps(r)


def test_goal_without_a_match_falls_back_to_progress(catalog):
    r = recommend(catalog, "zzz", completed=["CC 3000"])
    assert r["threads"][0]["id"] == "books" and "None of the words" in r["message"]
    assert "Add a goal" in recommend(catalog, "")["message"]


def test_llm_answer_is_checked(catalog, fake_client):
    client = fake_client([{"threads": [
        pick("robots", ("AA 1000", "robot motion and kinematics", "Moves things."), ("CC 3000", "Novels", "Wrong thread."),
             ("BB 2000", "quantum sensors", "Essential for robots. You will get hired."), ("ZZ 9000", "robots", "Invented."),
             fit="Robots need motion, which is essential for this. Employers love this thread. Take CS 9999 too."),
        pick("wizardry"), pick("robots"), pick("books")],
        "pair": {"first": "robots", "second": "books", "why": "Both. Salaries are high."}}])
    r = recommend(catalog, client=client)
    top = r["threads"][0]
    assert r["source"] == "fake-model" and [t["id"] for t in r["threads"]] == ["robots", "books"]
    assert top["why"] == "Robots need motion, which is useful for this."
    got = {c["course"]: c for c in top["courses"]}
    assert got["AA 1000"]["concept"] == "robot motion and kinematics"
    assert got["BB 2000"]["concept"] == "Sensors for autonomous machines." and got["BB 2000"]["why"] == "useful for robots."
    assert got["ZZ 9000"]["concept"] == "" and got["ZZ 9000"]["why"] == T.NO_DESCRIPTION
    assert "CC 3000" not in got
    reasons = [x["reason"] for x in r["rejected"]]
    assert reasons.count("unsupported claim") == 4 and "not an official thread" in reasons and "repeated" in reasons
    assert "not a course in this thread" in reasons and "quote isn't in the catalog description" in reasons
    pair = r["suggested_pair"]
    assert pair["why"] == "Both." and pair["url"] == "pair-url" and pair["notes"] == ["counts twice"]


def test_llm_never_sees_the_students_record(catalog, fake_client):
    client = fake_client([{"threads": [pick("robots")], "pair": {"first": "robots", "second": "robots", "why": ""}}])
    r = recommend(catalog, client=client, completed={"CC 3000": "F"}, in_progress=["LL 2100"])
    sent = client.calls[0][1][1]["content"]
    assert "completed" not in sent and "in_progress" not in sent and '"F"' not in sent
    assert r["suggested_pair"]["threads"][0] == "robots"  # an impossible pair is replaced by the top two
    assert len(set(r["suggested_pair"]["threads"])) == 2


def test_llm_failure_uses_keywords(catalog, fake_client):
    r = recommend(catalog, client=fake_client([]))
    assert r["source"] == "rules" and "IndexError" in r["llm_error"] and r["threads"][0]["id"] == "robots"
    r = recommend(catalog, client=fake_client([{"threads": [pick("wizardry")], "pair": {}}]))
    assert r["source"] == "rules" and r["threads"][0]["id"] == "robots"


def test_no_goal_means_no_llm_call(catalog, fake_client):
    client = fake_client([])
    assert recommend(catalog, "", client=client)["source"] == "rules" and client.calls == []


def test_bad_input(catalog):
    with pytest.raises(ValueError):
        recommend(catalog, goal=None)
    with pytest.raises(ValueError):
        recommend(catalog, interests={"goals": "x"})
