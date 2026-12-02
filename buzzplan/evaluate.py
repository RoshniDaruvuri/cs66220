"""Score extraction methods against the hand-labelled reference set (proposal section 6.1).

Reference file: ``data/reference/prereqs.jsonl``, one row per course:
    {"course": "CS 3510", "prerequisites": <expression or null>, "verified": true, "notes": ""}

Metrics per method:
  * exact-match accuracy of the canonical prerequisite expression
  * micro precision / recall / F1 on individual prerequisite courses (with and without min grade)
  * multi-hop: precision / recall of the *transitive* prerequisite set ("what do I need before X?"),
    computed by walking each method's own predicted graph. Errors in one course propagate here.
  * cost / latency per course, from the recorded usage
"""
from __future__ import annotations

import json
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable, Optional

from . import prereq
from .extraction.aggregate import load_extractions
from .sources import load_gt_scheduler, read_jsonl, write_jsonl


def load_reference(path: Path, verified_only: bool = False) -> dict[str, dict]:
    rows = read_jsonl(path)
    return {prereq.normalize_code(r["course"]): r for r in rows if r.get("verified") or not verified_only}


def _prf(tp: int, fp: int, fn: int) -> dict:
    p = tp / (tp + fp) if tp + fp else 1.0
    r = tp / (tp + fn) if tp + fn else 1.0
    f = 2 * p * r / (p + r) if p + r else 0.0
    return {"precision": round(p, 4), "recall": round(r, 4), "f1": round(f, 4)}


def closure(code: str, graph: dict[str, object]) -> set[str]:
    """All courses reachable through prerequisite edges (ignores AND/OR: 'anything that may be needed')."""
    seen: set[str] = set()
    stack = list(prereq.leaves(graph.get(code)))
    while stack:
        c = stack.pop()
        if c in seen:
            continue
        seen.add(c)
        stack.extend(prereq.leaves(graph.get(c)))
    return seen


def score_method(pred: dict[str, dict], ref: dict[str, dict], prices: Optional[tuple[float, float]] = None) -> dict:
    courses = sorted(ref)
    covered = [c for c in courses if c in pred]
    exact = sum(prereq.canonical_key(pred[c]["prerequisites"]) == prereq.canonical_key(ref[c]["prerequisites"]) for c in covered)
    counts = {"code": [0, 0, 0], "grade": [0, 0, 0], "closure": [0, 0, 0]}
    ref_graph = {c: r["prerequisites"] for c, r in ref.items()}
    pred_graph = {c: r["prerequisites"] for c, r in pred.items()}
    mismatches = []
    for c in courses:
        p_expr = pred[c]["prerequisites"] if c in pred else None
        for key, with_grade in (("code", False), ("grade", True)):
            p, r = prereq.leaves(p_expr, with_grade=with_grade), prereq.leaves(ref[c]["prerequisites"], with_grade=with_grade)
            counts[key][0] += len(p & r)
            counts[key][1] += len(p - r)
            counts[key][2] += len(r - p)
        p, r = closure(c, pred_graph), closure(c, ref_graph)
        counts["closure"][0] += len(p & r)
        counts["closure"][1] += len(p - r)
        counts["closure"][2] += len(r - p)
        if c in pred and prereq.canonical_key(p_expr) != prereq.canonical_key(ref[c]["prerequisites"]):
            mismatches.append({"course": c, "predicted": prereq.to_text(p_expr), "reference": prereq.to_text(ref[c]["prerequisites"])})

    usage = {"calls": 0, "input_tokens": 0, "output_tokens": 0, "seconds": 0.0}
    for c in covered:
        for k in usage:
            usage[k] += (pred[c].get("usage") or {}).get(k, 0)
    n = max(len(covered), 1)
    cost = None
    if prices:
        cost = usage["input_tokens"] / 1e6 * prices[0] + usage["output_tokens"] / 1e6 * prices[1]
    return {
        "n_reference": len(courses),
        "n_covered": len(covered),
        "exact_match": round(exact / len(courses), 4) if courses else None,
        "course_prf": _prf(*counts["code"]),
        "course_grade_prf": _prf(*counts["grade"]),
        "multihop_closure_prf": _prf(*counts["closure"]),
        "avg_tokens_in": round(usage["input_tokens"] / n, 1),
        "avg_tokens_out": round(usage["output_tokens"] / n, 1),
        "avg_seconds": round(usage["seconds"] / n, 3),
        "avg_llm_calls": round(usage["calls"] / n, 2),
        "total_cost_usd": round(cost, 4) if cost is not None else None,
        "mismatches": mismatches,
    }


def evaluate_files(paths: Iterable[Path], reference_path: Path, verified_only: bool = False,
                   prices: Optional[dict[str, tuple[float, float]]] = None) -> dict[str, dict]:
    ref = load_reference(reference_path, verified_only)
    by_method = load_extractions(paths)
    return {m: score_method(rows, ref, (prices or {}).get(m)) for m, rows in sorted(by_method.items())}


def format_table(results: dict[str, dict]) -> str:
    head = f"{'method':<34}{'n':>5}{'exact':>8}{'P':>7}{'R':>7}{'P+gr':>7}{'R+gr':>7}{'hopP':>7}{'hopR':>7}{'tok/c':>8}{'s/c':>7}{'$':>8}"
    lines = [head, "-" * len(head)]
    for m, r in results.items():
        lines.append(
            f"{m[:33]:<34}{r['n_covered']:>5}{r['exact_match']:>8.3f}"
            f"{r['course_prf']['precision']:>7.3f}{r['course_prf']['recall']:>7.3f}"
            f"{r['course_grade_prf']['precision']:>7.3f}{r['course_grade_prf']['recall']:>7.3f}"
            f"{r['multihop_closure_prf']['precision']:>7.3f}{r['multihop_closure_prf']['recall']:>7.3f}"
            f"{r['avg_tokens_in'] + r['avg_tokens_out']:>8.0f}{r['avg_seconds']:>7.2f}"
            f"{(r['total_cost_usd'] if r['total_cost_usd'] is not None else float('nan')):>8.3f}"
        )
    return "\n".join(lines)


def bootstrap_reference(courses: Iterable[str], out_path: Path, term: str = "202702") -> int:
    """Draft reference rows from GT Scheduler's prerequisite trees, marked ``verified: false``.

    This is a starting point for hand-labelling only. Check each row against OSCAR, fix it, and set
    ``verified: true``. Note that GT Scheduler drops test-score and non-course alternatives."""
    feed = load_gt_scheduler(term)["courses"]
    existing = {}
    if Path(out_path).exists():
        existing = {prereq.normalize_code(r["course"]): r for r in read_jsonl(out_path)}
    rows = []
    for code in courses:
        code = prereq.normalize_code(code)
        if code in existing:
            rows.append(existing[code])
            continue
        raw = feed.get(code)
        rows.append({"course": code, "prerequisites": prereq.from_gt_scheduler(raw[2]) if raw else None,
                     "verified": False, "notes": "draft from GT Scheduler" if raw else "not in GT Scheduler feed; label by hand"})
    write_jsonl(Path(out_path), rows)
    return len(rows)


class _PrereqRows(HTMLParser):
    """Cells of each <tbody> row in OSCAR's "Catalog Prerequisites" table."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._body = False
        self._cell: Optional[list[str]] = None

    def handle_starttag(self, tag, attrs):
        if tag == "tbody":
            self._body = True
        elif tag == "tr" and self._body:
            self.rows.append([])
        elif tag == "td" and self._body:
            self._cell = []

    def handle_endtag(self, tag):
        if tag == "tbody":
            self._body = False
        elif tag == "td" and self._cell is not None:
            self.rows[-1].append(" ".join("".join(self._cell).split()))
            self._cell = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


# Subject names seen in OSCAR tables but not in the extraction prompt's hint list (the prompt is left unchanged
# so results stay comparable across runs).
_MORE_SUBJECTS = {"Civil and Environmental Engr": "CEE", "Serve, Learn, Sustain": "SLS"}


def parse_oscar_prereq_table(page: str) -> object:
    """OSCAR's prerequisite table -> expression. Rows are joined by their And/Or column, "(" and ")" group,
    and AND binds tighter than OR (Banner's rule). Raises ValueError on anything it can't read exactly."""
    from .extraction.prompts import SUBJECT_HINTS
    subjects = {**SUBJECT_HINTS, **_MORE_SUBJECTS}
    p = _PrereqRows()
    p.feed(page)  # HTMLParser decodes &amp; etc.
    tokens: list = []
    for i, row in enumerate(p.rows):
        if len(row) != 9:
            raise ValueError(f"unexpected prerequisite row: {row}")
        joiner, opens, test, score, subject, number, _level, grade, closes = row
        if joiner:
            if joiner.lower() not in ("and", "or"):
                raise ValueError(f"row {i} has an unknown joiner: {row}")
            tokens.append(joiner.lower())
        elif tokens and tokens[-1] != "(" and (opens or test or subject):
            raise ValueError(f"row {i} has no And/Or: {row}")
        tokens += ["("] * opens.count("(")
        if test:
            tokens.append({"type": "test", "text": f"{test} {score}".strip()})
        elif subject:
            if subject not in subjects:
                raise ValueError(f"unknown subject name {subject!r}")
            tokens.append(prereq.course(f"{subjects[subject]} {number}", grade or None))
        tokens += [")"] * closes.count(")")  # rows holding only "(" or ")" group the rows around them
    if not tokens:
        return None
    # shunting-yard: operands and and/or with precedence and > or
    out: list = []
    ops: list[str] = []
    prec = {"or": 1, "and": 2}

    def reduce():
        op = ops.pop()
        if len(out) < 2:
            raise ValueError("malformed prerequisite table")
        b, a = out.pop(), out.pop()
        out.append({"type": op, "children": [a, b]})
    for t in tokens:
        if isinstance(t, dict):
            out.append(t)
        elif t == "(":
            ops.append(t)
        elif t == ")":
            while ops and ops[-1] != "(":
                reduce()
            if not ops:
                raise ValueError("unbalanced parentheses")
            ops.pop()
        else:
            while ops and ops[-1] != "(" and prec[ops[-1]] >= prec[t]:
                reduce()
            ops.append(t)
    while ops:
        if ops[-1] == "(":
            raise ValueError("unbalanced parentheses")
        reduce()
    if len(out) != 1:
        raise ValueError("malformed prerequisite table")
    return prereq.canonicalize(out[0])


def oscar_reference(courses: Iterable[str], out_path: Path, term: str = "202702") -> dict:
    """Reference rows parsed from OSCAR's official prerequisite tables (cached under data/raw/oscar).

    ``verified`` stays false: spot-check rows by hand, especially where GT Scheduler disagrees, then set it true."""
    from .sources import RAW, load_oscar_requisites
    feed = load_gt_scheduler(term)["courses"]
    rows, stats = [], {"courses": 0, "unparsed": [], "differs_from_gt_scheduler": []}
    for code in courses:
        code = prereq.normalize_code(code)
        load_oscar_requisites(code, term)  # make sure the page is cached
        subject, number = code.split(" ")
        page = (RAW / "oscar" / term / f"{subject}{number}_prerequisites.html").read_text()
        try:
            expr, note = parse_oscar_prereq_table(page), "parsed from OSCAR prerequisite table"
        except ValueError as e:
            expr, note = None, f"COULD NOT PARSE ({e}); label by hand"
            stats["unparsed"].append(code)
        gt = prereq.from_gt_scheduler(feed[code][2]) if code in feed else None
        if prereq.canonical_key(gt) != prereq.canonical_key(expr):
            stats["differs_from_gt_scheduler"].append(code)
        rows.append({"course": code, "prerequisites": expr, "verified": False, "source": f"oscar:{term}", "notes": note})
        stats["courses"] += 1
    write_jsonl(Path(out_path), rows)
    return stats


def gt_scheduler_as_method(courses: Iterable[str], term: str = "202702") -> list[dict]:
    """GT Scheduler's own trees as an extra baseline row set (structured scrape, no LLM)."""
    feed = load_gt_scheduler(term)["courses"]
    return [{"course": prereq.normalize_code(c), "method": "gt_scheduler", "prerequisites": prereq.from_gt_scheduler(feed[prereq.normalize_code(c)][2])}
            for c in courses if prereq.normalize_code(c) in feed]


if __name__ == "__main__":  # pragma: no cover
    import sys
    print(json.dumps(evaluate_files(sys.argv[2:], Path(sys.argv[1])), indent=2))
