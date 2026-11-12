"""Shared prompt sequence for LLM extraction (proposal section 4.1).

Every team member runs these exact prompts on their model so results are comparable:
  1. extract course number, title, credits, description
  2. write prerequisites as a structured AND/OR expression with minimum grades
  3. answer follow-up questions that resolve ambiguous cases
Bump ``PROMPT_VERSION`` whenever the wording changes; it is stored with every extraction.
"""
from __future__ import annotations

import re

PROMPT_VERSION = "v1"

# Common OSCAR subject names -> codes. OSCAR prerequisite tables spell subjects out.
SUBJECT_HINTS = {
    "Computer Science": "CS", "Mathematics": "MATH", "Computer Engineering": "ECE",
    "Electrical & Computer Engr": "ECE", "Physics": "PHYS", "Chemistry": "CHEM", "Biology": "BIOL",
    "English": "ENGL", "Psychology": "PSYC", "Industrial & Systems Engr": "ISYE", "Economics": "ECON",
    "Interactive Computing": "IC", "Computational Sci & Engr": "CSE", "Cybersecurity and Privacy": "SCP",
    "Literature, Media & Comm": "LMC", "Public Policy": "PUBP", "Music": "MUSI", "Industrial Design": "ID",
    "Applied Physiology": "APPH", "Mechanical Engineering": "ME", "Aerospace Engineering": "AE",
    "Biomedical Engineering": "BMED", "Chemical & Biomolecular Engr": "CHBE", "Civil Engineering": "CEE",
    "Earth and Atmospheric Sciences": "EAS", "Materials Science & Engr": "MSE", "Modern Languages": "ML",
    "History, Technology & Society": "HTS", "International Affairs": "INTA", "Philosophy": "PHIL",
    "Management": "MGT", "Architecture": "ARCH", "Building Construction": "BC", "Neuroscience": "NEUR",
    "Computational Media": "CM", "Health Systems": "HS",
}

SYSTEM = """You extract structured course data from Georgia Tech catalog and OSCAR registration text.
Be literal: use only information in the provided text. Never invent prerequisites.

Prerequisite expression format (a tree of nodes):
- {"type":"course","course":"CS 1332","min_grade":"C","concurrent":false,"text":null,"children":[]}
  * course codes are "SUBJ NNNN" using GT subject codes (e.g. "Computer Science" -> "CS", "Mathematics" -> "MATH").
    Keep wildcard numbers such as "1X51" exactly as written.
  * min_grade is the grade shown in the Grade column (A, B, C, D, or T for transfer credit); null if none shown.
  * concurrent is true only if the text says the course may be taken concurrently.
- {"type":"and" or "or","children":[...nodes...], "course":null,"min_grade":null,"concurrent":false,"text":null}
- {"type":"test","text":"<test name> <minimum score>", ...} for placement/test-score alternatives.
- {"type":"other","text":"<condition>", ...} for anything else (e.g. permission of instructor).
Use null for prerequisites when the course has none.

How to read OSCAR prerequisite tables: each row is one requirement. The first column (And/Or) joins the row
to the previous one. "(" and ")" in the second and last columns open and close groups. AND binds tighter than
OR when no parentheses are given. Corequisites and enrollment restrictions (level, major, campus, class)
are NOT prerequisites; report them in their own fields."""

SUBJECT_TABLE = "Subject name -> code hints: " + "; ".join(f"{k} = {v}" for k, v in SUBJECT_HINTS.items())
SYSTEM = SYSTEM + "\n\n" + SUBJECT_TABLE


def step1_prompt(document: str) -> str:
    return f"""Course source text:
<<<
{document}
>>>

Step 1. Extract the course number, title, credit hours and catalog description."""


STEP2_PROMPT = """Step 2. Write this course's prerequisites as a structured AND/OR expression with minimum grades,
following the format in the instructions. Also list corequisite course codes, enrollment restrictions in plain
words, and any phrases you found ambiguous (empty list if none)."""


def followup_questions(document: str, step2: dict) -> list[str]:
    """Deterministic triggers for the step-3 follow-up questions. Empty list => skip step 3."""
    text = document.lower()
    qs: list[str] = []
    prereq_section = document.split("=== OSCAR", 1)[-1].split("Corequisites", 1)[0]
    rows = [r for r in prereq_section.splitlines() if r.count("|") >= 6 and "Course Number" not in r]
    if rows and step2.get("prerequisites") is None:
        qs.append("The OSCAR table lists prerequisite rows, but you returned no prerequisites. Re-read the table: what are the prerequisites?")
    has_and = any(r.strip().lower().startswith("and") for r in rows)
    has_or = any(r.strip().lower().startswith("or") for r in rows)
    if has_and and has_or:
        qs.append("The table mixes And and Or rows. Walk through the parentheses row by row and confirm the grouping of your expression is correct.")
    # columns: And/Or | ( | Test | Score | Subject | Course Number | Level | Grade | )
    if any(len(cells := r.split("|")) > 3 and cells[2].strip() for r in rows):
        qs.append("Some rows are test scores rather than courses. Did you represent each one as a 'test' node in the right group?")
    if "concurren" in text:
        qs.append("The text mentions concurrent enrollment. Which prerequisite courses may be taken concurrently? Set concurrent=true only for those.")
    if "corequisite" in text and "no corequisite" not in text:
        qs.append("This course has corequisites. Make sure they are listed as corequisites and not inside the prerequisite expression unless the text says they can also be satisfied in advance.")
    if re.search(r"permission|consent of|approval of", text):
        qs.append("The text mentions permission/consent. Represent it as an 'other' node; is it an alternative (OR) to the course prerequisites or an additional requirement (AND)?")
    if any(re.search(r"\|\s*\d[Xx]\d{2}\s*\|", r) for r in rows):
        qs.append("A course number contains 'X' (a wildcard used for transfer/AP equivalents). Keep it exactly as written; what minimum grade applies to it?")
    if step2.get("ambiguities"):
        qs.append("You flagged these ambiguities: " + "; ".join(step2["ambiguities"]) + ". Resolve each one using only the source text.")
    return qs


def step3_prompt(questions: list[str]) -> str:
    numbered = "\n".join(f"{i + 1}. {q}" for i, q in enumerate(questions))
    return f"""Step 3. Answer these follow-up questions, then give your final prerequisite expression
(identical to step 2 if nothing changes).
{numbered}"""


# --------------------------------------------------------------------------- JSON schemas (strict)

NODE_DEF = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": ["course", "and", "or", "test", "other"]},
        "course": {"type": ["string", "null"]},
        "min_grade": {"type": ["string", "null"]},
        "concurrent": {"type": "boolean"},
        "text": {"type": ["string", "null"]},
        "children": {"type": "array", "items": {"$ref": "#/$defs/node"}},
    },
    "required": ["type", "course", "min_grade", "concurrent", "text", "children"],
    "additionalProperties": False,
}

_NULLABLE_NODE = {"anyOf": [{"$ref": "#/$defs/node"}, {"type": "null"}]}


def _schema(properties: dict) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
        "$defs": {"node": NODE_DEF},
    }


STEP1_SCHEMA = {
    "type": "object",
    "properties": {
        "course": {"type": "string"},
        "title": {"type": "string"},
        "credit_hours": {"type": "string"},
        "description": {"type": "string"},
    },
    "required": ["course", "title", "credit_hours", "description"],
    "additionalProperties": False,
}

STEP2_SCHEMA = _schema({
    "prerequisites": _NULLABLE_NODE,
    "corequisites": {"type": "array", "items": {"type": "string"}},
    "restrictions": {"type": "array", "items": {"type": "string"}},
    "ambiguities": {"type": "array", "items": {"type": "string"}},
})

STEP3_SCHEMA = _schema({
    "answers": {"type": "array", "items": {
        "type": "object",
        "properties": {"question": {"type": "string"}, "answer": {"type": "string"}},
        "required": ["question", "answer"], "additionalProperties": False,
    }},
    "prerequisites": _NULLABLE_NODE,
    "corequisites": {"type": "array", "items": {"type": "string"}},
})

# Summarizer (proposal: reviews all models' outputs, scores each, writes a final answer)
SUMMARIZER_SYSTEM = SYSTEM + """

You are now acting as a reviewer. Several independent extractors produced prerequisite expressions for the
same course. Check each candidate against the source text, give each a confidence between 0 and 1 that it is
exactly correct, then write the final correct expression (which may differ from every candidate)."""

SUMMARIZER_SCHEMA = _schema({
    "candidate_scores": {"type": "array", "items": {
        "type": "object",
        "properties": {"candidate": {"type": "string"}, "confidence": {"type": "number"}, "issues": {"type": "string"}},
        "required": ["candidate", "confidence", "issues"], "additionalProperties": False,
    }},
    "prerequisites": _NULLABLE_NODE,
    "confidence": {"type": "number"},
    "rationale": {"type": "string"},
})
