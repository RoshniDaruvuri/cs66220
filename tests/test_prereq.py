from buzzplan import prereq as p


def test_normalize_code():
    assert p.normalize_code("cs1332") == "CS 1332"
    assert p.normalize_code("CS-1332") == "CS 1332"
    assert p.normalize_code("math 1x51") == "MATH 1X51"


def test_canonicalize_flattens_dedupes_and_sorts():
    a, b, c = p.course("CS 1"), p.course("CS 2"), p.course("CS 3")
    nested = p.all_of(a, p.all_of(c, b), a)
    assert p.canonicalize(nested) == p.canonicalize(p.all_of(b, c, a))
    assert p.canonicalize(p.any_of(a)) == a
    assert p.canonicalize(p.any_of()) is None


def test_canonical_key_ignores_llm_noise():
    llm = {"type": "or", "course": None, "min_grade": None, "concurrent": False, "text": None, "children": [
        {"type": "course", "course": "cs1332", "min_grade": "c", "concurrent": False, "text": None, "children": []},
        {"type": "course", "course": "MATH 3012", "min_grade": "D", "concurrent": False, "text": None, "children": []},
    ]}
    ref = p.any_of(p.course("MATH 3012", "D"), p.course("CS 1332", "C"))
    assert p.canonical_key(llm) == p.canonical_key(ref)


def test_from_gt_scheduler():
    tree = ["or", ["and", {"id": "CS 2050", "grade": "C"}, {"id": "CS 1332", "grade": "C"}], {"id": "MATH 3012", "grade": "D"}]
    expr = p.from_gt_scheduler(tree)
    assert p.leaves(expr) == {"CS 2050", "CS 1332", "MATH 3012"}
    assert p.from_gt_scheduler([]) is None


def test_grade_meets():
    assert p.grade_meets("B", "C") is True
    assert p.grade_meets("D", "C") is False
    assert p.grade_meets("F", None) is False
    assert p.grade_meets("T", "A") is True
    assert p.grade_meets(None, "C") is None


def test_evaluate_and_or_grades():
    expr = p.all_of(p.any_of(p.course("CS 2050", "C"), p.course("MATH 2106", "C")), p.course("CS 1332", "C"))
    assert p.evaluate(expr, {"CS 2050": "B", "CS 1332": "A"})["status"] == "met"
    res = p.evaluate(expr, {"CS 2050": "D", "CS 1332": "A"})
    assert res["status"] == "unmet"
    assert res["missing"] == ["CS 2050 (min C) OR MATH 2106 (min C)"]
    assert p.evaluate(None, {})["status"] == "met"


def test_evaluate_unknown_grade_is_assumed_and_reported():
    res = p.evaluate(p.course("CS 1332", "C"), {"CS 1332": None})
    assert res["status"] == "met"
    assert res["assumptions"]
    # 'T' minimum means transfer accepted; no assumption needed about a letter grade
    assert p.evaluate(p.course("CS 1332", "T"), {"CS 1332": None})["assumptions"] == []


def test_evaluate_concurrent_and_wildcards_and_other():
    conc = p.course("MATH 1552", concurrent=True)
    assert p.evaluate(conc, {}, concurrent=["MATH 1552"])["status"] == "met"
    assert p.evaluate(p.course("MATH 1552"), {}, concurrent=["MATH 1552"])["status"] == "unmet"
    assert p.evaluate(p.course("MATH 1X51", "T"), {"MATH 1551": "B"})["status"] == "met"
    perm = p.any_of(p.course("CS 1332"), {"type": "other", "text": "Permission of instructor"})
    assert p.evaluate(perm, {})["status"] == "unknown"
    assert p.evaluate(perm, {"CS 1332": "A"})["status"] == "met"
