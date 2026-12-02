"""The answer key for extraction is parsed from OSCAR's prerequisite table; these cover its grouping rules."""
import pytest

from buzzplan import prereq
from buzzplan.evaluate import parse_oscar_prereq_table


def table(*rows):
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f'<table class="basePreqTable"><thead><tr><th>And/Or</th></tr></thead><tbody>{body}</tbody></table>'


def row(joiner, subject, number, grade="C", opens="", closes="", test="", score=""):
    return [joiner, opens, test, score, subject, number, "Undergraduate Semester", grade, closes]


def text(page):
    return prereq.to_text(parse_oscar_prereq_table(page))


def test_and_binds_tighter_than_or():
    # CS 2200 in Spring 2027: CS 2110 or (ECE 2020 and ECE 2035)
    page = table(row("", "Computer Science", "2110"), row("Or", "Electrical &amp; Computer Engr", "2020", opens="("),
                 row("And", "Electrical &amp; Computer Engr", "2035", closes=")"))
    expected = prereq.any_of(prereq.course("CS 2110", "C"),
                             prereq.all_of(prereq.course("ECE 2020", "C"), prereq.course("ECE 2035", "C")))
    assert prereq.canonical_key(parse_oscar_prereq_table(page)) == prereq.canonical_key(expected)
    no_parens = table(row("", "Computer Science", "1331"), row("Or", "Computer Science", "1322"),
                      row("And", "Mathematics", "1554", grade="D"))
    assert text(no_parens) == "(CS 1322 (min C) AND MATH 1554 (min D)) OR CS 1331 (min C)"


def test_rows_that_only_open_or_close_a_group():
    # CS 4476 groups "(CS 2110 or CS 2261) or (ECE 2020 and ECE 2035)" with a row holding only "(" and one only ")"
    page = table(row("", "Mathematics", "1554", grade="D"), ["And", "(", "", "", "", "", "", "", ""],
                 row("", "Computer Science", "2110", opens="("), row("Or", "Computer Science", "2261", closes=")"),
                 row("Or", "Electrical &amp; Computer Engr", "2020", opens="("),
                 row("And", "Electrical &amp; Computer Engr", "2035", closes=")"), ["", "", "", "", "", "", "", "", ")"])
    expr = parse_oscar_prereq_table(page)
    assert expr["type"] == "and" and prereq.leaves(expr) == {"MATH 1554", "CS 2110", "CS 2261", "ECE 2020", "ECE 2035"}


def test_tests_wildcards_and_empty_tables():
    page = table(row("", "", "", grade="", test="SAT Mathematics", score="700"), row("Or", "Mathematics", "1X51", grade="T"))
    assert text(page) == "MATH 1X51 (min T) OR SAT Mathematics 700"
    assert parse_oscar_prereq_table("<h3>Catalog Prerequisites</h3>No prerequisite information available.") is None


def test_refuses_what_it_cannot_read_exactly():
    for bad in (table(row("", "Underwater Basketry", "1000")),
                table(row("", "Computer Science", "1331"), row("", "Computer Science", "1332")),  # no And/Or
                table(row("", "Computer Science", "1331", opens="("))):  # unbalanced
        with pytest.raises(ValueError):
            parse_oscar_prereq_table(bad)
