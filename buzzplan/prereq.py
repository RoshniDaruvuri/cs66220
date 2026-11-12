"""Prerequisite expression model shared by extraction, evaluation and Check mode.

A prerequisite expression is a plain JSON-serialisable tree of dicts:

    {"type": "course", "course": "CS 1332", "min_grade": "C", "concurrent": false}
    {"type": "and" | "or", "children": [ ...nodes... ]}
    {"type": "test",  "text": "SAT Mathematics 700"}        # placement / test score
    {"type": "other", "text": "Permission of instructor"}   # anything not a course or test

``None`` means "no prerequisites". Every extractor (each LLM, the RAG baseline,
the hand-labelled reference) writes this same format so they can be compared
with ``canonical_key`` and scored with the functions in ``buzzplan.evaluate``.
"""
from __future__ import annotations

import json
import re
from typing import Any, Iterable, Mapping, Optional

Node = Optional[dict]

# GT letter grades, best first. "T" (transfer) and "S" (satisfactory) are treated
# as satisfying any minimum grade that OSCAR allows them for; a min grade of
# "T" in OSCAR means "transfer credit accepted", so any passing grade works.
GRADE_ORDER = ["A", "B", "C", "D"]
PASSING_SPECIAL = {"T", "S", "P", "V"}

_CODE_RE = re.compile(r"^\s*([A-Za-z]{2,5})[\s\-_]*(\d{4}[A-Za-z]?|\d[Xx]\d{2})\s*$")


def normalize_code(code: str) -> str:
    """'cs1332', 'CS-1332', 'CS  1332' -> 'CS 1332'. Unrecognised input is upper-cased and stripped."""
    m = _CODE_RE.match(str(code))
    if not m:
        return re.sub(r"\s+", " ", str(code)).strip().upper()
    return f"{m.group(1).upper()} {m.group(2).upper()}"


def normalize_grade(grade: Any) -> Optional[str]:
    if grade is None:
        return None
    g = str(grade).strip().upper()
    return g or None


# --------------------------------------------------------------------------- building

def course(code: str, min_grade: Optional[str] = None, concurrent: bool = False) -> dict:
    return {"type": "course", "course": normalize_code(code), "min_grade": normalize_grade(min_grade), "concurrent": bool(concurrent)}


def all_of(*children: Node) -> dict:
    return {"type": "and", "children": list(children)}


def any_of(*children: Node) -> dict:
    return {"type": "or", "children": list(children)}


def from_gt_scheduler(tree: Any) -> Node:
    """Convert a GT Scheduler crawler prerequisite tree (``['or', {'id','grade'}, [...]]``)."""
    if not tree:
        return None
    if isinstance(tree, dict):
        if "id" in tree:
            return course(tree["id"], tree.get("grade"))
        return None
    if isinstance(tree, list) and tree and tree[0] in ("and", "or"):
        return canonicalize({"type": tree[0], "children": [from_gt_scheduler(t) for t in tree[1:]]})
    return None


# --------------------------------------------------------------------------- canonical form

def _clean(node: Any) -> Node:
    """Drop irrelevant keys and coerce loosely-shaped LLM output into a node."""
    if not isinstance(node, Mapping):
        return None
    t = str(node.get("type", "")).lower().strip()
    if t == "course":
        if not node.get("course"):
            return None
        return course(node["course"], node.get("min_grade"), bool(node.get("concurrent")))
    if t in ("and", "or"):
        return {"type": t, "children": [c for c in (_clean(x) for x in node.get("children") or []) if c is not None]}
    if t in ("test", "other"):
        text = re.sub(r"\s+", " ", str(node.get("text") or "")).strip()
        return {"type": t, "text": text} if text else None
    return None


def canonicalize(node: Any) -> Node:
    """Return an equivalent normalised tree so that structurally-equal expressions compare equal.

    * flattens nested groups of the same operator: (A and (B and C)) -> (A and B and C)
    * collapses single-child groups and removes empty ones
    * removes duplicate children and sorts children deterministically
    """
    node = _clean(node)
    if node is None or node["type"] not in ("and", "or"):
        return node
    flat: list = []
    for child in node["children"]:
        child = canonicalize(child)
        if child is None:
            continue
        if child["type"] == node["type"]:
            flat.extend(child["children"])
        else:
            flat.append(child)
    unique = {json.dumps(c, sort_keys=True): c for c in flat}
    children = [unique[k] for k in sorted(unique)]
    if not children:
        return None
    if len(children) == 1:
        return children[0]
    return {"type": node["type"], "children": children}


def canonical_key(node: Any) -> str:
    """Stable string key for exact-match comparison / majority voting."""
    return json.dumps(canonicalize(node), sort_keys=True)


# --------------------------------------------------------------------------- inspection

def leaves(node: Any, *, with_grade: bool = False) -> set:
    """Set of course codes (or ``(code, grade)`` pairs) mentioned anywhere in the expression."""
    node = _clean(node)
    out: set = set()
    if node is None:
        return out
    if node["type"] == "course":
        out.add((node["course"], node["min_grade"]) if with_grade else node["course"])
    elif node["type"] in ("and", "or"):
        for c in node["children"]:
            out |= leaves(c, with_grade=with_grade)
    return out


def to_text(node: Any) -> str:
    node = canonicalize(node)
    if node is None:
        return "none"
    return _text(node, top=True)


def _text(node: dict, top: bool = False) -> str:
    t = node["type"]
    if t == "course":
        s = node["course"]
        if node.get("min_grade"):
            s += f" (min {node['min_grade']})"
        if node.get("concurrent"):
            s += " [may be concurrent]"
        return s
    if t in ("test", "other"):
        return node["text"]
    inner = f" {t.upper()} ".join(_text(c) for c in node["children"])
    return inner if top else f"({inner})"


# --------------------------------------------------------------------------- evaluation

def grade_meets(earned: Optional[str], minimum: Optional[str]) -> Optional[bool]:
    """True/False, or None if the earned grade is unknown (caller decides how to treat it)."""
    minimum = normalize_grade(minimum)
    earned = normalize_grade(earned)
    if earned is None:
        return None
    if earned in PASSING_SPECIAL:
        return True
    if earned not in GRADE_ORDER:  # F, U, W, I, ...
        return False
    if minimum is None or minimum in PASSING_SPECIAL or minimum not in GRADE_ORDER:
        return True
    return GRADE_ORDER.index(earned) <= GRADE_ORDER.index(minimum)


def evaluate(node: Any, completed: Mapping[str, Optional[str]], concurrent: Iterable[str] = ()) -> dict:
    """Evaluate an expression against a student's record.

    ``completed`` maps course code -> earned grade (``None`` = grade not provided, assumed passing
    but reported). ``concurrent`` is the set of courses in the same plan, which satisfy leaves
    marked ``concurrent``.

    Returns ``{"status": "met" | "unmet" | "unknown", "missing": [...], "assumptions": [...]}``.
    ``unknown`` means the result hinges on something code cannot verify (a test score, instructor
    permission, ...).
    """
    done = {normalize_code(k): normalize_grade(v) for k, v in completed.items()}
    conc = {normalize_code(c) for c in concurrent}
    assumptions: list[str] = []
    status = _eval(canonicalize(node), done, conc, assumptions)
    missing = [] if status == "met" else _missing(canonicalize(node), done, conc)
    return {"status": status, "missing": missing, "assumptions": sorted(set(assumptions))}


def _eval(node: Node, done: dict, conc: set, assumptions: list) -> str:
    if node is None:
        return "met"
    t = node["type"]
    if t == "course":
        code = node["course"]
        # OSCAR uses wildcard numbers like "MATH 1X51" for transfer/AP equivalents.
        if "X" in code.split(" ")[-1]:
            pattern = re.compile("^" + code.replace("X", r"\d") + "$")
            match = next((c for c in done if pattern.match(c)), None)
            if match is None:
                return "unmet"
            code = match
        if code in done:
            ok = grade_meets(done[code], node.get("min_grade"))
            if ok is None:
                if node.get("min_grade") and node["min_grade"] in GRADE_ORDER:
                    assumptions.append(f"Assumed your grade in {code} meets the minimum {node['min_grade']}.")
                return "met"
            return "met" if ok else "unmet"
        if node.get("concurrent") and code in conc:
            return "met"
        return "unmet"
    if t in ("test", "other"):
        return "unknown"
    results = [_eval(c, done, conc, assumptions) for c in node["children"]]
    if t == "and":
        if "unmet" in results:
            return "unmet"
        return "unknown" if "unknown" in results else "met"
    if "met" in results:
        return "met"
    return "unknown" if "unknown" in results else "unmet"


def _missing(node: Node, done: dict, conc: set) -> list[str]:
    """Human-readable list of the unmet parts of an expression (top-level AND terms)."""
    if node is None:
        return []
    terms = node["children"] if node["type"] == "and" else [node]
    return [_text(t, top=True) for t in terms if _eval(t, done, conc, []) != "met"]
