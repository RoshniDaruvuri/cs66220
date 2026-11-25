"""Parse a DegreeWorks audit (PDF or the audit page's copied text) into planning data.

Deterministic, line-based parsing of Ellucian DegreeWorks output as Georgia Tech renders it. The result
keeps only planning facts: degree, catalog year, courses (grade, credits, term, which requirement they
count toward), "Still needed" requirements and advisor notes. The student's name, ID and GPA, and the
names of advisors and staff, are dropped and never returned.

Anything the parser can't turn into a clean rule is kept with ``parsed: false`` so the UI can ask the
student to check it instead of silently guessing.
"""
from __future__ import annotations

import io
import re
from datetime import datetime
from typing import Optional

TERM_ORDER = {"Spring": 1, "Summer": 2, "Fall": 3}
NOT_COUNTED = {"W", "F", "U", "I", "WD", "NR", "X"}

_TERM = r"(?:Spring|Summer|Fall) \d{4}"
# "<label?> CS 6515 Intro to Grad Algorithms IP (3) Fall 2026 (R)?"
_COURSE_ROW = re.compile(
    rf"^(?P<label>.*?)\s*\b(?P<subj>[A-Z]{{2,5}}) (?P<num>\d{{4}}[A-Z]?)\s+(?P<title>.+?)\s+"
    rf"(?P<grade>IP|[A-Z]{{1,2}}[+-]?)\s+(?P<credits>\(?\d+(?:\.\d+)?\)?)\s+(?P<term>{_TERM})(?P<rep>\s+\(R\))?\s*$")
_STILL = re.compile(r"^(?P<label>.*?)\s*Still needed:\s*(?P<rest>.*)$")
_RULE = re.compile(r"^(?P<count>\d+(?:\.\d+)?)\s+(?P<unit>Class(?:es)?|Credits?)\s+in\s+(?P<list>.+)$", re.I)
_BLOCK = re.compile(r"^(?P<name>.+?)\s+(?P<status>INCOMPLETE|IN-PROGRESS|COMPLETE)\s*$")
_SECTION = re.compile(r"^(Fall Through|In-progress and Preregistered|Insufficient|Over the Limit|Not Counted|"
                      r"Exceptions|Notes|Legend|Disclaimer)\b", re.I)
_DATE_TAIL = re.compile(r"\s*\b\d{2}/\d{2}/\d{4}\b.*$")
_CODE_IN_TEXT = re.compile(r"\b([A-Z]{2,5})\s+(\d{4}[A-Z]?)\b")
_HEADER_NOISE = re.compile(r"^(Course Title Grade Credits Term|Catalog year:|Credits required:|Blocks included|"
                           r"Type Description|Description Created on|Remove Course and/or|Change the Limit|"
                           r"Exception by:|Georgia Tech\b)", re.I)


def extract_text(pdf_bytes: bytes) -> str:
    """Text of a DegreeWorks PDF. Requires ``pypdf``."""
    try:
        from pypdf import PdfReader
    except ImportError as e:  # pragma: no cover - environment dependent
        raise RuntimeError("Reading PDFs needs pypdf: pip install -r requirements.txt") from e
    if not pdf_bytes.startswith(b"%PDF"):
        raise ValueError("That file isn't a PDF.")
    reader = PdfReader(io.BytesIO(pdf_bytes))
    return "\n".join(page.extract_text() or "" for page in reader.pages)


def term_key(term: str) -> tuple[int, int]:
    season, year = term.split()
    return int(year), TERM_ORDER.get(season, 0)


def parse_course_list(text: str) -> tuple[list[str], bool]:
    """'CS 7641 or CSE 6740' -> (['CS 7641', 'CSE 6740'], True). Subjects carry over ('CS 6250 or 6262').

    '@' is DegreeWorks' wildcard ('CS 6@' = any CS 6000-level course); it's kept as 'CS 6XXX'.
    Returns ok=False when the text has clauses this parser doesn't model (and, except, with, ...).
    """
    text = re.sub(r"[^\x20-\x7E]", " ", text)  # icons that survive copy-paste
    ok = not re.search(r"\b(and|except|with|but not|minimum|attribute)\b|\(", text, re.I)
    clean = re.split(r"\b(?:except|with)\b", text, flags=re.I)[0]
    courses, subj = [], None
    for tok in re.findall(r"[A-Z]{2,5}|\d{1,4}[A-Z]?@?|@|\d{4}[A-Z]?", clean):
        if re.fullmatch(r"[A-Z]{2,5}", tok):
            subj = tok
        elif subj:
            num = tok.rstrip("@")
            if tok.endswith("@") or tok == "@":
                num = (num + "XXXX")[:4]
            elif len(num) < 4:
                continue
            courses.append(f"{subj} {num}")
    courses = list(dict.fromkeys(courses))
    return courses, ok and bool(courses)


def _note_text(lines: list[str]) -> str:
    text = _DATE_TAIL.sub("", " ".join(lines))
    return re.sub(r"[,\s]*-\s*[A-Z][a-z]+(?: [A-Z][a-z]+)+\s*$", "", text).strip(" ,")  # trailing "-First Last" signature


def parse_audit(text: str) -> dict:
    raw = [l.rstrip() for l in text.replace("\r", "").split("\n")]
    flat = re.sub(r"\s+", " ", " ".join(raw))
    info = {
        "degree": _grab(r"\bDegree (.+?)(?: Audit date| Degree progress|$)", flat),
        "audit_date": _date(_grab(r"Audit date (\d{2}/\d{2}/\d{4})", flat)),
        "catalog_year": _grab(r"Catalog year: (\d{4}-\d{4})", flat),
        "major": _grab(r"\bMajor (.+?) (?:Program|Concentration|College|Minor)\b", flat),
        "concentration": _grab(r"\bConcentration (.+?) (?:College|Minor)\b", flat),
    }

    courses: dict[str, dict] = {}
    requirements: list[dict] = []
    notes: list[str] = []
    block = section = label = group = None
    pending_note: list[str] = []
    in_notes = False

    for i, line in enumerate(raw):
        s = re.sub(r"\s+", " ", line).strip()
        if not s:
            continue
        sec = _SECTION.match(s)
        if sec:
            section = sec.group(1).lower()
            in_notes = section == "notes"
            label = None
            if section in ("legend", "disclaimer"):
                if pending_note:
                    notes.append(_note_text(pending_note))
                    pending_note = []
                in_notes = False
            continue
        if in_notes:
            if _HEADER_NOISE.match(s):
                continue
            pending_note.append(s)
            if _DATE_TAIL.search(s):  # a note ends with "MM/DD/YYYY <staff name>"
                notes.append(_note_text(pending_note))
                pending_note = []
            continue
        if section in ("exceptions",):
            continue
        m = _BLOCK.match(s)
        if m and "Still needed" not in s:
            block, section, label, group = m.group("name").strip(), None, None, None
            continue
        if _HEADER_NOISE.match(s):
            continue

        m = _STILL.match(s)
        if m:
            lab = m.group("label").strip() or label or block or "Requirement"
            rest = m.group("rest").strip()
            # wrapped lists continue on the next line(s)
            j = i + 1
            while j < len(raw) and re.match(r"^\s*(or|and|,|[A-Z]{2,5} \d|\d{4})", raw[j]) and not _COURSE_ROW.match(raw[j].strip()):
                rest += " " + raw[j].strip()
                j += 1
            if re.match(r"^See\b", rest, re.I):
                continue  # points at another block, which is parsed on its own
            requirements.append(_requirement(lab, block, rest, group))
            continue

        m = _COURSE_ROW.match(s)
        if m:
            if m.group("label").strip():
                label = m.group("label").strip()
            code = f"{m.group('subj')} {m.group('num')}"
            grade = m.group("grade")
            credits = float(m.group("credits").strip("()"))
            c = courses.setdefault(code, {"course": code, "title": m.group("title").strip(), "grade": grade,
                                          "credits": credits, "term": m.group("term"),
                                          "repeated": bool(m.group("rep")), "counts_toward": [],
                                          "fall_through": False})
            if section == "fall through":
                c["fall_through"] = True
            elif section is None and block:
                where = f"{block}: {label}" if label else block
                if where not in c["counts_toward"]:
                    c["counts_toward"].append(where)
            continue
        if section is None and block and not _CODE_IN_TEXT.search(s):
            label = group = s  # a heading such as "Intelligence Thread" or "Course Option"

    if pending_note:
        notes.append(_note_text(pending_note))
    names = [r["name"] for r in requirements]
    for r in requirements:  # two "Core" rules under different threads: say which is which
        if names.count(r["name"]) > 1 and r["group"] and r["group"] != r["name"]:
            r["name"] = f"{r['name']} ({r['group']})"
    notes = [n for n in notes if n]

    _assign_status(courses)
    warnings = _cross_check(requirements, notes, courses)
    return {"audit": info, "courses": sorted(courses.values(), key=lambda c: (term_key(c["term"]), c["course"])),
            "requirements": requirements, "notes": notes, "warnings": warnings,
            "omitted": ["student name", "student ID", "GPA", "advisor and staff names"]}


def _requirement(label: str, block: Optional[str], rest: str, group: Optional[str] = None) -> dict:
    req = {"name": label, "block": block, "group": group, "text": rest, "count": None, "unit": None, "courses": [],
           "parsed": False, "warnings": []}
    m = _RULE.match(rest)
    if m:
        courses, ok = parse_course_list(m.group("list"))
        req.update(count=float(m.group("count")), unit="credits" if m.group("unit").lower().startswith("credit") else "classes",
                   courses=courses, parsed=ok)
        if req["count"].is_integer():
            req["count"] = int(req["count"])
    if not req["parsed"]:
        req["warnings"].append("BuzzPlan couldn't fully read this rule. Check the wording in DegreeWorks.")
    return req


def _assign_status(courses: dict) -> None:
    ip_terms = sorted({c["term"] for c in courses.values() if c["grade"] == "IP"}, key=term_key)
    current = ip_terms[0] if ip_terms else None
    for c in courses.values():
        g = c["grade"]
        if g == "IP":
            c["status"] = "in_progress" if c["term"] == current else "registered"
        elif g in NOT_COUNTED:
            c["status"] = "not_counted"
        else:
            c["status"] = "completed"


def _cross_check(requirements: list[dict], notes: list[str], courses: dict) -> list[str]:
    """Flag the cases a student most needs to see: a note that restricts a course the audit still asks for
    (attached to that requirement), and courses that count toward nothing (returned as top-level warnings)."""
    warnings = []
    noted = {c: n for n in notes for c in codes_in_text(n)}
    for r in requirements:
        hits = [c for c in r["courses"] if c in noted]
        if hits:
            msg = (f"An advisor note mentions {', '.join(hits)}, which this requirement lists as options. "
                   "Ask your advisor which course to take.")
            r["warnings"].append(msg)  # shown on the requirement itself, not repeated at the top
    for c in courses.values():
        if c["fall_through"]:
            warnings.append(f"{c['course']} doesn't count toward any requirement (Fall Through).")
    return warnings


def codes_in_text(text: str) -> list[str]:
    """Course codes in free text, carrying the subject over: 'CS 7641, CSE 6740/ISYE 6740, or 7637'."""
    out, subj = [], None
    for tok in re.findall(r"\b[A-Z]{2,5}\b|\b\d{4}[A-Z]?\b", text):
        if re.fullmatch(r"[A-Z]{2,5}", tok):
            subj = tok
        elif subj:
            out.append(f"{subj} {tok}")
    return list(dict.fromkeys(out))


def _grab(pattern: str, text: str) -> Optional[str]:
    m = re.search(pattern, text)
    return m.group(1).strip() if m else None


def _date(mdy: Optional[str]) -> Optional[str]:
    return datetime.strptime(mdy, "%m/%d/%Y").date().isoformat() if mdy else None


def planning_record(parsed: dict) -> dict:
    """Compact lists the planner uses directly."""
    by = lambda st: [c["course"] for c in parsed["courses"] if c["status"] == st]
    return {"completed": {c["course"]: c["grade"] for c in parsed["courses"] if c["status"] == "completed"},
            "in_progress": by("in_progress"), "registered": by("registered"),
            "still_needed": [{"name": r["name"], "count": r["count"], "unit": r["unit"], "courses": r["courses"]}
                             for r in parsed["requirements"]]}

