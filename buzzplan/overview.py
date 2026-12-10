"""Student-friendly course overviews, written from catalog data only.

The project has no syllabi, so the risk is an overview that sounds right and is made up. To limit that:
1. Code gathers the facts: description, credits, section types, prerequisites, later courses and threads.
2. Code writes the sections that must be exact: prerequisites, related courses, threads and class format.
3. The LLM explains the rest, and must copy the words of the description that support each concept or type of work.
4. A grounding check drops anything it can't support: quotes that aren't in the description, courses that aren't in the
   facts, and mentions of projects, exams, languages or tools the description doesn't make. What it drops is listed
   under ``removed``.
Without an LLM (or if it fails), the overview uses the catalog's own sentences.

The raw LLM answer is cached in ``data/cache/overviews`` and checked again every time it's read.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Mapping, Optional, Sequence

from . import prereq
from .check import Catalog
from .interests import TOPICS
from .llm import LLMClient
from .sources import DATA
from .threads import CODE_RE, OUTCOME_RE, _and, _hits, _plain, _word, course_info, ignore_folder, load_thread_data, load_threads

PROMPT_VERSION = "v2"
CACHE_DIR = DATA / "cache" / "overviews"
MAX_LISTED = 12
LABEL_LLM = ("Written by AI from the Georgia Tech catalog description, then checked by code. Not from a syllabus: details "
             "vary by instructor and term.")
LABEL_RULES = "Taken from the Georgia Tech catalog description. Not from a syllabus: details vary by instructor and term."
WORK_UNKNOWN = "The catalog doesn't say what the assignments, projects or exams are. Check the syllabus or ask the instructor."

# Claims a catalog description may or may not support. The same pattern must match the facts for a sentence to stay.
WORK_CLAIMS = {
    "projects": r"\bprojects?\b|\bcapstone\b", "exams": r"\bexams?\b|\bexaminations?\b|\bmidterms?\b|\bfinals\b|\bquiz(?:zes)?\b|\btests\b",
    "homework": r"\bhomeworks?\b|\bassignments?\b|\bproblem sets?\b|\bexercises\b", "papers": r"\bessays?\b|\bpapers?\b|\breports?\b|\bwrit(?:e|ing)\b",
    "presentations": r"\bpresentations?\b", "labs": r"\blabs?\b|\blaborator(?:y|ies)\b", "teamwork": r"\bteams?\b|\bteamwork\b|\bgroup (?:work|project)s?\b",
    "hands-on work": r"\bhands[- ]on\b", "case studies": r"\bcase stud(?:y|ies)\b",
}
TOOLS = ("python java javascript typescript c\\+\\+ matlab sql rust golang haskell ocaml scala kotlin swift verilog vhdl html css "
         "pytorch tensorflow keras scikit-learn numpy pandas jupyter unity unreal opengl webgl cuda openmp mpi docker kubernetes "
         "git github linux unix windows android ios arduino raspberry aws azure hadoop spark mysql postgresql mongodb excel figma "
         "react wireshark metasploit arena simulink gephi tableau").split()
DIFFICULTY_RE = re.compile(r"\b(difficult\w*|challenging|rigorous|easy|easier|workload|time[- ]consuming|hours per week|professors?|"
                           r"instructors?|grading|graded)\b", re.I)
KNOWN_NAMES = {"AI", "IT", "CS", "GT", "BS", "UX", "UI", "Georgia", "Tech", "The", "I"}
FILLER = set("the and for with from into that this their its your you are how what which using use used uses such other "
             "including include includes between basic introduction introductory fundamental fundamentals concept concepts "
             "topics topic related understanding various techniques methods principles".split())


# --------------------------------------------------------------------------- facts

def readable(node: object) -> str:
    """A prerequisite expression in plain English: 'CS 1332 (C or better); and one of MATH 3012 (...) or ...'."""
    node = prereq.canonicalize(node)
    if node is None:
        return "None"

    def leaf(n: dict) -> str:
        if n["type"] != "course":
            return n["text"]
        grade = n.get("min_grade")
        out = n["course"]
        if grade == "T":
            return f"transfer credit for {out}"
        if grade and grade != "D":
            out += f" ({grade} or better)" if grade in prereq.GRADE_ORDER else f" ({grade})"
        return out + (" (can be taken at the same time)" if n.get("concurrent") else "")

    def walk(n: dict, top: bool) -> str:
        if n["type"] not in ("and", "or"):
            return leaf(n)
        kids = sorted(n["children"], key=lambda k: (k["type"] in ("and", "or"), k.get("min_grade") == "T"))
        parts = [walk(k, False) for k in kids]
        if n["type"] == "or":
            text = "one of " + ", ".join(parts[:-1]) + " or " + parts[-1] if len(parts) > 2 else " or ".join(parts)
            return text if top or len(parts) > 2 and all(k["type"] == "course" for k in kids) else f"({text})"
        if top:  # "A or B; and one of C, D or E" reads fine without brackets
            return "; and ".join(p[1:-1] if k["type"] == "or" and p.startswith("(") else p for k, p in zip(kids, parts))
        return "(" + " and ".join(parts) + ")"

    text = walk(node, True)
    return text[0].upper() + text[1:]


def unlocks(catalog: Catalog, code: str) -> list[dict]:
    """Courses offered this term that list ``code`` as a prerequisite: required ones first, then those with alternatives."""
    out = []
    for c, expr in catalog.prereqs.items():
        used = prereq.leaves(expr)
        if code in used and c != code:
            others = {o: "A" for o in used if o != code and "X" not in o.split(" ")[-1]}
            # with every alternative taken, is this course still needed? ("X" codes are transfer credit)
            required = prereq.evaluate(expr, others)["status"] == "unmet"
            out.append({"course": c, "title": catalog.title(c), "required": required})
    return sorted(out, key=lambda u: (not u["required"], u["course"].split(" ")[0] != code.split(" ")[0], u["course"]))


def _split_credit_notes(description: str) -> tuple[str, list[str]]:
    """Separate 'Credit not allowed for both...' sentences from what the course is about."""
    description = re.sub(r"(?<=[a-z\)])\.(?=[A-Z])", ". ", description)
    parts = [s.strip() for s in re.split(r"(?<=[.!?])\s+", description) if s.strip()]
    is_note = lambda s: bool(re.search(r"\bcredit\b.*\b(?:not|cannot|may only)\b|\b(?:not|cannot)\b.*\bcredit\b", s, re.I))  # noqa: E731
    return " ".join(s for s in parts if not is_note(s)), [s for s in parts if is_note(s)]


def course_facts(catalog: Catalog, code: str, threads: Optional[Sequence[Mapping]] = None) -> dict:
    """Everything the project knows about a course. Raises ValueError if it knows nothing."""
    code = prereq.normalize_code(code)
    data = load_thread_data()
    threads = load_threads() if threads is None else threads
    info = course_info(catalog, code, data["titles"])
    if not info["title"] and not info["description"]:
        raise ValueError(f"{code} isn't in the catalog data BuzzPlan has.")
    off = catalog.offerings.get(code)
    about, credit_notes = _split_credit_notes(info["description"])
    types = sorted({s.schedule_type for o in off.options for s in o if s.schedule_type}) if off else []
    credits = sorted({o[0].credits for o in off.options}) if off else []
    known = code in catalog.prereqs
    expr = catalog.prereqs.get(code)
    member = [{"id": t["id"], "name": t["name"], "requirement": g["name"], "kind": g["kind"], "count": g["count"],
               "options": len(g["courses"])} for t in threads for g in t["groups"] if code in g["courses"]]
    return {
        "course": code, "title": info["title"], "description": about, "credit_notes": credit_notes,
        "credits": credits, "offered": off is not None, "section_types": types,
        "has_lab": any("Laborator" in t for t in types),
        "prerequisites": {"known": known, "text": readable(expr) if known else None,
                          "courses": [{"course": c, "title": catalog.title(c) or course_info(catalog, c, data["titles"])["title"]}
                                      for c in sorted(prereq.leaves(expr)) if "X" not in c.split(" ")[-1]] if known else []},
        "unlocks": unlocks(catalog, code), "threads": member,
        "every_cs_student": any(code in g["courses"] for g in data["common"]),
        "every_cs_student_note": next((g.get("note", "") for g in data["common"] if code in g["courses"]), ""),
        "every_cs_student_options": next((g["courses"] for g in data["common"] if code in g["courses"]), []),
    }


# --------------------------------------------------------------------------- grounding check

def _facts_text(facts: Mapping) -> str:
    """All words the LLM was given, so a check can tell what it added."""
    pre = facts["prerequisites"]
    return " ".join([facts["course"], facts["title"], facts["description"], " ".join(facts["section_types"]),
                     " ".join(f"{p['course']} {p['title']}" for p in pre["courses"])])


def problems_in(text: str, facts: Mapping) -> list[str]:
    """Why a sentence isn't supported by the facts (empty if no problem is found)."""
    known, about = _facts_text(facts), facts["title"] + " " + facts["description"]
    for p in facts["prerequisites"]["courses"]:  # "digital design laboratory" is a course title, not a claim about labs
        if p["title"]:
            text = re.sub(re.escape(p["title"]), "that course", text, flags=re.I)
    codes = {facts["course"], *(p["course"] for p in facts["prerequisites"]["courses"])}
    found = [f"names {a} {b}, which isn't in the facts" for a, b in CODE_RE.findall(text) if f"{a} {b}" not in codes]
    for claim, pattern in WORK_CLAIMS.items():
        if re.search(pattern, text, re.I) and not re.search(pattern, about, re.I):
            found.append(f"mentions {claim}, which the description doesn't")
    for tool in TOOLS:
        pattern = rf"(?<![\w+]){tool}(?![\w+])"
        if re.search(pattern, text, re.I) and not re.search(pattern, known, re.I):
            found.append(f"names {tool.replace(chr(92), '')}, which the facts don't")
    if OUTCOME_RE.search(text):
        found.append("makes a claim about jobs or hiring")
    if DIFFICULTY_RE.search(text) and not DIFFICULTY_RE.search(about):
        found.append("comments on difficulty, workload or instructors")
    lowered = known.lower()
    for s in re.split(r"(?<=[.!?:])\s+", text):
        for w in re.findall(r"(?<![\w'])[A-Za-z][\w+#]*", s)[1:]:  # names the facts don't contain, such as a product
            if re.search(r"[A-Z]", w) and w not in KNOWN_NAMES and w.lower().rstrip("s") not in lowered and w.lower() not in TOOLS:
                found.append(f"names {w}, which the facts don't")
    if re.search(r"\d+\s*(?:%|percent)", text):
        found.append("gives a percentage")
    return list(dict.fromkeys(found))


def _content_words(text: str) -> list[str]:
    return [w[:6] for w in re.findall(r"[a-z]{3,}", text.lower()) if w not in FILLER]


def _supported(concept: str, facts: Mapping) -> bool:
    """At least half of a concept's content words come from the title or description."""
    source = {w[:6] for w in re.findall(r"[a-z]{3,}", (facts["title"] + " " + facts["description"]).lower())}
    words = _content_words(concept)
    return not words or sum(w in source for w in words) * 2 >= len(words)


def check_answer(answer: Mapping, facts: Mapping) -> tuple[dict, list[dict]]:
    """Keep what the facts support. Returns (checked answer, [{"section", "text", "reason"}])."""
    removed: list[dict] = []
    description = _plain(facts["description"])

    def drop(section: str, text: str, reason: str) -> None:
        removed.append({"section": section, "text": text, "reason": reason})

    def prose(section: str) -> str:
        keep = []
        for s in re.split(r"(?<=[.!?])\s+", re.sub(r"\s+", " ", str(answer.get(section) or "")).strip()):
            bad = problems_in(s, facts) if s else []
            if bad:
                drop(section, s, "; ".join(bad))
            elif s:
                keep.append(s)
        return " ".join(keep)

    def quoted(section: str, field: str) -> list[dict]:
        keep = []
        for item in answer.get(section) or []:
            text, quote = str(item.get(field) or "").strip(), str(item.get("quote") or "").strip().strip("\"'.")
            if not text:
                continue
            bad = problems_in(text, facts)
            if _plain(quote) not in description and _plain(text) in description:
                quote = text  # the quote was shortened, but the concept itself is word for word
            if len(quote) < 4 or _plain(quote) not in description:
                bad.append("its quote isn't in the description")
            if section == "core_concepts" and not _supported(text, facts):
                bad.append("most of its words aren't in the description")
            if section == "work" and not any(re.search(p, quote, re.I) for p in WORK_CLAIMS.values()):
                bad.append("the quoted words don't describe a type of work")
            if bad:
                drop(section, text, "; ".join(bad))
            else:
                keep.append({"text": text, "quote": quote})
        return keep

    careers = []
    for item in answer.get("careers") or []:
        area, why = str(item.get("area") or "").strip(), str(item.get("why") or "").strip()
        area = area if re.search(r"[A-Z]{2}", area) else area.capitalize()  # "Audio Engineering" isn't a name
        bad = problems_in(area, facts) + problems_in(why, facts)
        if bad:
            drop("careers", f"{area}: {why}", "; ".join(dict.fromkeys(bad)))
        elif area:
            careers.append({"text": area, "why": why})
    return {"summary": prose("summary"), "core_concepts": quoted("core_concepts", "concept"), "background": prose("background"),
            "work": quoted("work", "work"), "careers": careers, "preparation": prose("preparation")}, removed


# --------------------------------------------------------------------------- the LLM

SYSTEM = """You explain Georgia Tech courses to undergraduates who don't know the jargon yet. You get FACTS about one \
course: its catalog description, class format and prerequisite courses. There is no syllabus. Write only what FACTS support.
Return:
- summary: 1 to 2 plain sentences on what the course is about.
- core_concepts: 2 to 6 concepts the description names. concept: a short plain phrase that keeps the description's own \
key terms. quote: the exact words of the description it comes from.
- background: 1 to 2 sentences on the technical background a student is expected to have, based only on \
prerequisite_rule and the titles in prerequisites. Where the rule says "or" or "one of", only one is needed, so never \
imply a student needs them all. Return an empty string if there are no prerequisites.
- work: types of work the description states outright, such as "Includes a project". quote: the exact words. Return an \
empty list if the description doesn't say; that is the usual case. A topic is not an assignment.
- careers: 2 to 3 areas of work where these concepts are used, in sentence case. why: at most 15 words, tied to a \
concept above.
- preparation: 1 to 2 sentences on what to review first, based only on the prerequisites. Name the topics to review, not \
this course's own topics. Return an empty string if there are no prerequisites.
Rules: never mention exams, homework, projects, programming languages, software tools, products or companies unless \
FACTS do. Never mention difficulty, workload, instructors, hiring or salaries. Don't name any course that isn't in FACTS. \
Address the student as "you"."""


def _schema() -> dict:
    text = {"type": "string"}

    def obj(**props) -> dict:
        return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}

    def items(**props) -> dict:
        return {"type": "array", "items": obj(**props)}
    return obj(summary=text, core_concepts=items(concept=text, quote=text), background=text, work=items(work=text, quote=text),
               careers=items(area=text, why=text), preparation=text)


def _prompt(facts: Mapping) -> list[dict]:
    payload = {"course": facts["course"], "title": facts["title"], "description": facts["description"],
               "class_format": facts["section_types"],
               "prerequisite_rule": facts["prerequisites"]["text"] or "unknown", "prerequisites": facts["prerequisites"]["courses"]}
    return [{"role": "system", "content": SYSTEM}, {"role": "user", "content": "FACTS (JSON):\n" + json.dumps(payload, indent=1)}]


def _cached_answer(facts: Mapping, client: LLMClient, folder: Path, term: str) -> tuple[dict, bool]:
    """The raw LLM answer, from disk if this course, term, model, prompt and set of facts were seen before."""
    messages = _prompt(facts)
    digest = hashlib.sha256(json.dumps(messages).encode()).hexdigest()[:10]
    model = re.sub(r"[^\w.\-]+", "_", client.name)
    path = folder / f"{facts['course'].replace(' ', '_')}_{term}_{model}_{PROMPT_VERSION}_{digest}.json"
    if path.exists():
        try:
            return json.loads(path.read_text()), True
        except ValueError:
            pass  # a damaged file is rewritten below
    answer = client.chat_json(messages, _schema(), "course_overview")
    if not isinstance(answer, dict):
        raise ValueError("the answer wasn't an object")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        if folder == CACHE_DIR:
            ignore_folder(folder.parent)
        path.write_text(json.dumps(answer, indent=1))
    except OSError:
        pass  # a read-only disk only costs a repeat call
    return answer, False


# --------------------------------------------------------------------------- sections

def _rule_answer(facts: Mapping) -> dict:
    """The catalog's own sentences, arranged into the same sections."""
    parts = [s.strip() for s in re.split(r"(?<=[.;])\s+", facts["description"]) if s.strip()]
    work = [s for s in parts if any(re.search(p, s, re.I) for p in WORK_CLAIMS.values())]
    topics = [s for s in parts if s not in work or len(s.split()) > 8]  # "Includes a project." isn't a concept
    text = facts["title"] + " " + facts["description"]
    areas = [{"text": t, "why": "The catalog entry mentions " + _and(dict.fromkeys(f'"{_word(w, text)}"' for w in words if _hits(w, text))) + "."}
             for t, words in TOPICS.items() if sum(_hits(w, text) for w in words) >= 2 or _hits(words[0], text)]
    pre = facts["prerequisites"]
    named = [f"{p['title']} ({p['course']})" if p["title"] else p["course"] for p in pre["courses"]]
    one = pre["known"] and len(named) > 1 and " or " in (pre["text"] or "")
    return {"summary": parts[0] if parts else "", "core_concepts": [{"text": s.rstrip(".;"), "quote": s} for s in topics],
            "background": (f"Expects material from {'some of these courses (see Prerequisites for the exact rule): ' if one else ''}"
                           f"{', '.join(named[:6])}{' and others' if len(named) > 6 else ''}."
                           if named else "The catalog lists no prerequisites." if pre["known"] else ""),
            "work": [{"text": s.rstrip(".;"), "quote": s} for s in work], "careers": areas[:3], "preparation": ""}


def _list_courses(items: Sequence[Mapping], limit: int = MAX_LISTED) -> str:
    shown = ", ".join(f"{i['course']} {i['title']}".strip() for i in items[:limit])
    return shown + (f" and {len(items) - limit} more" if len(items) > limit else "")


def _code_sections(facts: Mapping) -> dict[str, dict]:
    code, pre = facts["course"], facts["prerequisites"]
    required = [u for u in facts["unlocks"] if u["required"]]
    optional = [u for u in facts["unlocks"] if not u["required"]]
    related = []
    if required:
        related.append(f"Required before: {_list_courses(required)}.")
    if optional:
        related.append(f"One of several ways to qualify for: {_list_courses(optional)}.")
    if not facts["unlocks"]:
        related.append("No course offered this term lists it as a prerequisite.")
    related += facts["credit_notes"]
    threads = []
    for t in facts["threads"]:
        if t["kind"] == "required":
            threads.append(f"{t['name']}: required" + (f" (or {t['options'] - 1} alternative{'s' if t['options'] > 2 else ''})" if t["options"] > 1 else "") + ".")
        else:
            threads.append(f"{t['name']}: one of {t['options']} options for {t['requirement']} (choose {t['count']}).")
    if {t["id"] for t in facts["threads"] if t["kind"] == "required"} >= {t["id"] for t in load_thread_data()["threads"]}:
        threads = ["Listed on every thread-pair page, so it counts whichever threads you pick."]
    if facts["every_cs_student"]:
        others = [c for c in facts["every_cs_student_options"] if c != code]
        threads.insert(0, "Counts toward the BS in Computer Science whichever threads you pick"
                       + (f". It's one option alongside {_and(others)}." if others else ".")
                       + (" " + facts["every_cs_student_note"] if facts["every_cs_student_note"] else ""))
    credits = facts["credits"]
    fmt = []
    if credits:
        fmt.append(f"{credits[0]:g} credits" if len(credits) == 1 else f"{credits[0]:g} to {credits[-1]:g} credits")
    if facts["section_types"]:
        fmt.append("meets as " + _and(t.lower() for t in facts["section_types"]))
    return {
        "format": {"text": (", ".join(fmt) + ".").capitalize() if fmt else "Not offered this term, so there's no class format to show.", "items": []},
        "prerequisites": {"text": (pre["text"] if pre["text"] != "None" else "None listed.") if pre["known"]
                          else "Not known: BuzzPlan only has prerequisites for courses offered this term. Check OSCAR.", "items": []},
        "related": {"text": "", "items": related},
        "threads": {"text": "" if threads else "Not listed in any CS thread requirement.", "items": threads},
    }


def course_overview(catalog: Catalog, code: str, *, client: Optional[LLMClient] = None,
                    threads: Optional[Sequence[Mapping]] = None, cache_dir: Optional[Path] = None, term: str = "202702") -> dict:
    """A student-friendly overview of one course, as ordered sections. Raises ValueError for an unknown course.

    Each section has ``written_by``: "code", "catalog" (the catalog's own sentences) or the model's name.
    """
    facts = course_facts(catalog, code, threads)
    answer, removed, source, cached, error = None, [], "rules", False, None
    if client is not None and facts["description"]:
        try:
            raw, cached = _cached_answer(facts, client, Path(cache_dir) if cache_dir else CACHE_DIR, term)
            answer, removed = check_answer(raw, facts)
            source = client.name
        except Exception as e:  # the catalog's own sentences still work
            error, removed, cached = f"{type(e).__name__}: {e}", [], False
            answer = None
    rules = _rule_answer(facts)
    if answer and not facts["prerequisites"]["courses"]:  # nothing to base these on: code says so instead
        answer["background"] = answer["preparation"] = ""
    answer = answer or rules
    written = _code_sections(facts)

    def section(key: str, title: str, text: str = "", items: Sequence = (), by: str = "code", note: str = "") -> dict:
        items = [i if isinstance(i, dict) else {"text": i} for i in items]
        return {"key": key, "title": title, "text": text, "items": items, "written_by": by, **({"note": note} if note else {})}

    by = source if source != "rules" else "catalog"
    prepare = ("Review the prerequisite courses listed above." if facts["prerequisites"]["courses"] else
               "The catalog lists no prerequisites to review." if facts["prerequisites"]["known"] else
               "Find the prerequisites in OSCAR and review those courses first.")
    concepts, concepts_by = (answer["core_concepts"], by) if answer["core_concepts"] else (rules["core_concepts"], "catalog")
    background, background_by = (answer["background"], by if source != "rules" else "code") if answer["background"] else (rules["background"], "code")
    work = list(answer["work"])
    if facts["has_lab"]:
        work.append({"text": "Has scheduled lab sections, according to the timetable."})
    sections = [
        section("core_concepts", "What you'll learn", "" if concepts else "The catalog has no description for this course.", concepts, concepts_by),
        section("background", "Background it expects", background or "BuzzPlan has no prerequisite data for this course because it isn't offered this term.", by=background_by if background else "code"),
        section("work", "Type of work", "" if answer["work"] else WORK_UNKNOWN, work, by if answer["work"] else "code"),
        section("format", "Class format", written["format"]["text"]),
        section("prerequisites", "Prerequisites", written["prerequisites"]["text"]),
        section("preparation", "How to prepare", answer["preparation"] or prepare, by=by if answer["preparation"] else "code"),
        section("related", "Related courses", items=written["related"]["items"]),
        section("careers", "Where it's used", "" if answer["careers"] else "BuzzPlan has nothing specific to suggest here.", answer["careers"],
                by if answer["careers"] and source != "rules" else "code",
                note="Ideas based on the concepts above. The catalog doesn't list careers." if answer["careers"] else ""),
        section("threads", "How it counts toward threads", written["threads"]["text"], written["threads"]["items"]),
    ]
    out = {"course": facts["course"], "title": facts["title"], "offered": facts["offered"], "credits": facts["credits"],
           "summary": answer["summary"] or rules["summary"], "sections": sections, "source": source,
           "label": LABEL_LLM if source != "rules" else LABEL_RULES, "cached": cached, "removed": removed,
           "facts": {"description": facts["description"], "prerequisites": facts["prerequisites"], "has_lab": facts["has_lab"],
                     "unlocks": facts["unlocks"], "threads": facts["threads"]}}
    if error:
        out["llm_error"] = error
    return out
