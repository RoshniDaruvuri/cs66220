"""Extraction runner, aggregation, evaluation and follow-up triggers, with a scripted fake LLM."""
import json

from buzzplan import prereq as p
from buzzplan.evaluate import closure, evaluate_files, format_table, score_method
from buzzplan.extraction import extract, prompts
from buzzplan.extraction.aggregate import load_extractions, majority_vote, summarize

DOC_TEXT = """=== GT Catalog entry (x) ===
CS 3510. Design and Analysis of Algorithms. 3 Credit Hours.
Basic techniques.

=== OSCAR registration requirements, term 202702 ===
Catalog Prerequisites
And/Or |  | Test | Score | Subject | Course Number | Level | Grade |
 | ( |  |  | Computer Science | 2050 | Undergraduate Semester | C |
Or |  |  |  | Mathematics | 2106 | Undergraduate Semester | C | )
And |  |  |  | Computer Science | 1332 | Undergraduate Semester | C |

Corequisites
No corequisite course information available."""

DOC = {"course": "CS 3510", "text": DOC_TEXT}


def node(t, course=None, grade=None, children=()):
    return {"type": t, "course": course, "min_grade": grade, "concurrent": False, "text": None, "children": list(children)}


REF = p.all_of(p.any_of(p.course("CS 2050", "C"), p.course("MATH 2106", "C")), p.course("CS 1332", "C"))
LLM_EXPR = node("and", children=[node("or", children=[node("course", "CS 2050", "C"), node("course", "MATH 2106", "C")]),
                                 node("course", "CS 1332", "C")])
STEP1 = {"course": "CS 3510", "title": "Design and Analysis of Algorithms", "credit_hours": "3", "description": "Basic techniques."}
STEP2 = {"prerequisites": LLM_EXPR, "corequisites": [], "restrictions": [], "ambiguities": []}


def test_followup_triggers():
    qs = prompts.followup_questions(DOC_TEXT, STEP2)
    assert any("mixes And and Or" in q for q in qs)
    assert not any("returned no prerequisites" in q for q in qs)
    assert any("returned no prerequisites" in q for q in prompts.followup_questions(DOC_TEXT, {**STEP2, "prerequisites": None}))
    assert prompts.followup_questions("no table here", {"prerequisites": None, "ambiguities": []}) == []


def test_extract_course_runs_three_steps(fake_client):
    step3 = {"answers": [{"question": "q", "answer": "a"}], "prerequisites": LLM_EXPR, "corequisites": []}
    client = fake_client([STEP1, STEP2, step3])
    row = extract.extract_course(client, DOC)
    assert [c[0] for c in client.calls] == ["course_info", "prerequisites", "followup"]
    assert p.canonical_key(row["prerequisites"]) == p.canonical_key(REF)
    assert row["followup"]["changed"] is False
    assert row["usage"]["calls"] == 3 and row["usage"]["input_tokens"] == 300
    # the conversation is carried forward: step 3 sees step 1 and step 2 answers
    assert len(client.calls[2][1]) == 6


def test_run_resumes_and_records_errors(tmp_path, fake_client):
    out = tmp_path / "m.jsonl"

    class Boom(fake_client):
        def chat_json(self, *a):
            raise RuntimeError("rate limited")

    extract.run(Boom(), [DOC], out, log=lambda *_: None)
    assert json.loads(out.read_text())["error"].startswith("RuntimeError")
    step3 = {"answers": [], "prerequisites": LLM_EXPR, "corequisites": []}
    extract.run(fake_client([STEP1, STEP2, step3]), [DOC], out, method="m", log=lambda *_: None)
    rows = load_extractions([out])
    assert set(rows) == {"m"} and "CS 3510" in rows["m"]
    # a third run skips the already-extracted course (no queued responses needed)
    extract.run(fake_client([]), [DOC], out, log=lambda *_: None)


def _rows(method, expr):
    return {"course": "CS 3510", "method": method, "prerequisites": expr}


def test_majority_vote_and_tiebreak():
    good, bad = REF, p.course("CS 1332", "C")
    by_method = {"a": {"CS 3510": _rows("a", good)}, "b": {"CS 3510": _rows("b", good)}, "c": {"CS 3510": _rows("c", bad)}}
    [row] = majority_vote(by_method)
    assert p.canonical_key(row["prerequisites"]) == p.canonical_key(good)
    assert row["confidence"] == round(2 / 3, 3) and not row["tie"]
    [tie] = majority_vote({"a": by_method["a"], "c": by_method["c"]})
    assert tie["tie"] is True
    assert p.canonical_key(tie["prerequisites"]) == p.canonical_key(good)  # shares more leaves with the others


def test_summarizer_maps_anonymous_labels(fake_client):
    by_method = {"gpt": {"CS 3510": _rows("gpt", REF)}, "llama": {"CS 3510": _rows("llama", None)}}
    res = {"candidate_scores": [{"candidate": "A", "confidence": 0.9, "issues": ""}, {"candidate": "Candidate B", "confidence": 0.1, "issues": "empty"}],
           "prerequisites": LLM_EXPR, "confidence": 0.9, "rationale": "A matches the table."}
    client = fake_client([res])
    [row] = summarize(client, by_method, {"CS 3510": DOC}, log=lambda *_: None)
    assert set(row["candidate_scores"]) == {"gpt", "llama"}
    assert "gpt" not in client.calls[0][1][1]["content"]  # model names hidden from the reviewer
    assert row["usage"]["calls"] == 1


def test_score_method_and_multihop():
    ref = {"CS 3510": {"prerequisites": REF}, "CS 1332": {"prerequisites": p.course("CS 1331", "C")}}
    perfect = {c: {"prerequisites": r["prerequisites"]} for c, r in ref.items()}
    s = score_method(perfect, ref)
    assert s["exact_match"] == 1.0 and s["multihop_closure_prf"]["recall"] == 1.0
    # dropping CS 1331 from CS 1332 also breaks the transitive answer for CS 3510
    broken = {**perfect, "CS 1332": {"prerequisites": None}}
    s = score_method(broken, ref)
    assert s["exact_match"] == 0.5
    assert s["multihop_closure_prf"]["recall"] < 1.0
    assert closure("CS 3510", {c: r["prerequisites"] for c, r in ref.items()}) == {"CS 2050", "MATH 2106", "CS 1332", "CS 1331"}


def test_evaluate_files_end_to_end(tmp_path):
    ref = tmp_path / "ref.jsonl"
    ref.write_text(json.dumps({"course": "CS 3510", "prerequisites": REF, "verified": True}) + "\n")
    pred = tmp_path / "model.jsonl"
    pred.write_text(json.dumps({"course": "cs3510", "method": "model", "prerequisites": LLM_EXPR,
                                "usage": {"calls": 3, "input_tokens": 1000, "output_tokens": 200, "seconds": 2}}) + "\n")
    res = evaluate_files([pred], ref, prices={"model": (1.0, 4.0)})
    assert res["model"]["exact_match"] == 1.0
    assert res["model"]["total_cost_usd"] == round(1000 / 1e6 + 200 * 4 / 1e6, 4)
    assert "model" in format_table(res)
