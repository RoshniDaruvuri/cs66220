"""Check mode (proposal 4.3): deterministic plan validation, plus an LLM-written summary.

Code decides validity; the LLM only explains the result. Checks:
  * prerequisites: the student's completed courses satisfy each course's prerequisite expression
  * availability: the course has sections in the target term (Atlanta campus by default)
  * schedule: some combination of sections has no time conflicts and avoids blocked times
  * credit limit: the plan's credit hours are within the student's limit

Section data comes from the GT Scheduler crawler feed (a structured scrape of OSCAR). The
prerequisite graph comes from any extraction / aggregation / reference JSONL, falling back to
GT Scheduler's own prerequisite trees.
"""
from __future__ import annotations

import html
import json
import re
from dataclasses import asdict, dataclass, field
from itertools import product
from pathlib import Path
from typing import Iterable, Mapping, Optional, Sequence

from . import prereq
from .llm import LLMClient

DAY_LETTERS = "MTWRFSU"
DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
ATLANTA = "Georgia Tech-Atlanta *"
MAX_SEARCH_NODES = 200_000


# --------------------------------------------------------------------------- data model

@dataclass(frozen=True)
class Meeting:
    days: tuple[int, ...]
    start: Optional[int]  # minutes after midnight; None = time TBA / asynchronous
    end: Optional[int]
    location: str = ""

    @property
    def timed(self) -> bool:
        return self.start is not None and bool(self.days)

    def overlaps(self, other: "Meeting", buffer: int = 0) -> bool:
        """``buffer``: minutes needed between the two."""
        return (self.timed and other.timed and bool(set(self.days) & set(other.days))
                and self.start < other.end + buffer and other.start < self.end + buffer)

    def describe(self) -> str:
        if not self.timed:
            return "time TBA"
        return f"{''.join(DAY_LETTERS[d] for d in self.days)} {fmt_time(self.start)}-{fmt_time(self.end)}"


@dataclass(frozen=True)
class Section:
    course: str
    label: str
    crn: str
    credits: float
    schedule_type: str
    campus: str
    meetings: tuple[Meeting, ...]
    instructors: tuple[str, ...] = ()

    def conflicts_with(self, other: "Section", buffer: int = 0) -> bool:
        return any(a.overlaps(b, buffer) for a in self.meetings for b in other.meetings)

    @property
    def has_tba(self) -> bool:
        return any(not m.timed for m in self.meetings)


@dataclass
class Offering:
    course: str
    title: str
    options: list[tuple[Section, ...]]  # registration units: a lecture plus one of each linked component
    gt_prereq_tree: object = None
    linked_components: bool = False
    description: str = ""


@dataclass(frozen=True)
class Block:
    """A time the student can't take class. ``start``/``end`` in minutes; whole day by default."""
    days: tuple[int, ...]
    start: int = 0
    end: int = 24 * 60

    def as_meeting(self) -> Meeting:
        return Meeting(self.days, self.start, self.end)

    def describe(self) -> str:
        days = ", ".join(DAY_NAMES[d] for d in self.days)
        if self.start <= 0 and self.end >= 24 * 60:
            return f"no classes {days}"
        return f"{days} {fmt_time(self.start)}-{fmt_time(self.end)}"


def fmt_time(m: int) -> str:
    h, mi = divmod(int(m), 60)
    return f"{(h % 12) or 12}:{mi:02d}{'am' if h < 12 else 'pm'}"


def parse_block(spec: str) -> Block:
    """'F' / 'Fri' -> whole day; 'MW 0800-1000' or 'TR 8:00-9:30' -> a time window."""
    spec = spec.strip()
    m = re.match(r"^([A-Za-z,\s]+?)\s*(?:(\d{1,2}):?(\d{2})\s*-\s*(\d{1,2}):?(\d{2}))?$", spec)
    if not m:
        raise ValueError(f"Can't parse blocked time {spec!r}; use e.g. 'F' or 'MW 0800-1000'.")
    words = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
    day_part = m.group(1).strip().lower()
    days: list[int] = []
    for tok in re.split(r"[,\s]+", day_part):
        if not tok:
            continue
        if tok[:3] in words and len(tok) >= 3:
            days.append(words[tok[:3]])
        else:
            for ch in tok.upper():
                if ch not in DAY_LETTERS:
                    raise ValueError(f"Unknown day letter {ch!r} in {spec!r}; use MTWRFSU.")
                days.append(DAY_LETTERS.index(ch))
    if m.group(2):
        return Block(tuple(sorted(set(days))), int(m.group(2)) * 60 + int(m.group(3)), int(m.group(4)) * 60 + int(m.group(5)))
    return Block(tuple(sorted(set(days))))


# --------------------------------------------------------------------------- catalog (GT Scheduler feed)

_PERIOD_RE = re.compile(r"^(\d{2})(\d{2})\s*-\s*(\d{2})(\d{2})$")


def _letters(label: str) -> str:
    m = re.match(r"[A-Za-z]+", label)
    return m.group(0).upper() if m else label.upper()


class Catalog:
    """Offered sections for one term, plus a prerequisite graph."""

    def __init__(self, feed: dict, prereqs: Optional[Mapping[str, object]] = None,
                 prereq_source: str = "gt_scheduler", campus: Optional[str] = ATLANTA):
        if feed.get("version") != 3:
            raise ValueError("Unsupported GT Scheduler feed version (expected 3).")
        self.feed_updated = feed.get("updatedAt")
        self.campus = campus
        self.offerings: dict[str, Offering] = {}
        self.elsewhere: dict[str, list[str]] = {}  # offered this term, but only on other campuses (e.g. Online)
        caches = feed["caches"]
        for code, raw in feed["courses"].items():
            off = self._parse_course(prereq.normalize_code(code), raw, caches)
            if off is not None:
                self.offerings[off.course] = off
        if prereqs is None:
            self.prereqs = {c: prereq.from_gt_scheduler(o.gt_prereq_tree) for c, o in self.offerings.items()}
            self.prereq_source = "gt_scheduler"
        else:
            self.prereqs = {prereq.normalize_code(c): prereq.canonicalize(e) for c, e in prereqs.items()}
            self.prereq_source = prereq_source

    def _parse_course(self, code: str, raw: list, caches: dict) -> Optional[Offering]:
        title = html.unescape(raw[0] or "")
        sections: list[Section] = []
        other: set[str] = set()
        for label, s in (raw[1] or {}).items():
            campus = html.unescape(caches["campuses"][s[4]]) if 0 <= s[4] < len(caches["campuses"]) else ""
            if self.campus and campus != self.campus:
                other.add(campus.rstrip(" *"))
                continue
            meetings = []
            for m in s[1] or []:
                period = caches["periods"][m[0]] if 0 <= m[0] < len(caches["periods"]) else "TBA"
                pm = _PERIOD_RE.match(period)
                days = tuple(sorted({DAY_LETTERS.index(d) for d in (m[1] or "") if d in DAY_LETTERS}))
                if pm and days:
                    start = int(pm.group(1)) * 60 + int(pm.group(2))
                    end = int(pm.group(3)) * 60 + int(pm.group(4))
                    meetings.append(Meeting(days, start, end, html.unescape(m[2] or "")))
                else:
                    meetings.append(Meeting((), None, None, html.unescape(m[2] or "")))
            instructors = tuple(dict.fromkeys(html.unescape(i) for m in s[1] or [] for i in (m[4] or [])))
            stype = html.unescape(caches["scheduleTypes"][s[3]]) if 0 <= s[3] < len(caches["scheduleTypes"]) else ""
            credits = float(s[2]) if isinstance(s[2], (int, float)) else 0.0
            sections.append(Section(code, label, str(s[0]), credits, stype.rstrip("*"), campus, tuple(meetings), instructors))
        if not sections:
            if other:
                self.elsewhere[code] = sorted(other - {""}) or ["another campus"]
            return None
        primary = [s for s in sections if s.credits > 0] or sections
        components = [s for s in sections if s not in primary]
        options: list[tuple[Section, ...]] = []
        for lec in primary:
            linked = [c for c in components if _letters(c.label) == _letters(lec.label)] or components
            by_type: dict[str, list[Section]] = {}
            for c in linked:
                by_type.setdefault(c.schedule_type, []).append(c)
            if not by_type:
                options.append((lec,))
                continue
            for combo in product(*by_type.values()):
                options.append((lec, *combo))
        desc = html.unescape(raw[3]) if len(raw) > 3 and isinstance(raw[3], str) else ""
        return Offering(code, title, options, raw[2], linked_components=bool(components), description=desc)

    @classmethod
    def load(cls, term: str = "202702", prereq_paths: Sequence[Path] = (), method: Optional[str] = None,
             campus: Optional[str] = ATLANTA) -> "Catalog":
        from .sources import load_gt_scheduler
        feed = load_gt_scheduler(term)
        if not prereq_paths:
            return cls(feed, campus=campus)
        graph, source = load_prereq_graph(prereq_paths, method)
        return cls(feed, graph, source, campus)

    def title(self, code: str) -> str:
        off = self.offerings.get(code)
        return off.title if off else ""


def load_prereq_graph(paths: Sequence[Path], method: Optional[str] = None) -> tuple[dict[str, object], str]:
    """Read a prerequisite graph from extraction / aggregation / reference JSONL files.

    If the files contain several methods, ``method`` picks one (required in that case)."""
    from .extraction.aggregate import load_extractions
    by_method = load_extractions(paths)
    if not by_method:
        raise ValueError("No prerequisite rows found in " + ", ".join(map(str, paths)))
    if method is None:
        if len(by_method) > 1:
            raise ValueError(f"Files contain several methods {sorted(by_method)}; choose one with --method.")
        method = next(iter(by_method))
    if method not in by_method:
        raise ValueError(f"Method {method!r} not found; available: {sorted(by_method)}")
    return {c: r["prerequisites"] for c, r in by_method[method].items()}, method


# --------------------------------------------------------------------------- the check

@dataclass
class CourseVerdict:
    course: str
    title: str
    status: str  # "valid" | "invalid" | "needs_review"
    offered: bool
    prereq_status: str  # "met" | "unmet" | "unknown" | "not_in_graph"
    prerequisites: str
    missing_prereqs: list[str] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    credits: Optional[float] = None


def _completed_map(completed: object) -> dict[str, Optional[str]]:
    if isinstance(completed, Mapping):
        return {prereq.normalize_code(k): prereq.normalize_grade(v) for k, v in completed.items()}
    out: dict[str, Optional[str]] = {}
    for item in completed or []:
        if isinstance(item, Mapping):
            out[prereq.normalize_code(item["course"])] = prereq.normalize_grade(item.get("grade"))
        else:
            out[prereq.normalize_code(item)] = None
    return out


def _fits_blocks(option: tuple[Section, ...], blocks: Sequence[Block]) -> bool:
    bm = [b.as_meeting() for b in blocks]
    return not any(m.overlaps(b) for s in option for m in s.meetings for b in bm)


def _option_conflicts(a: tuple[Section, ...], b: tuple[Section, ...], buffer: int = 0) -> bool:
    return any(x.conflicts_with(y, buffer) for x in a for y in b)


def _internal_conflict(option: tuple[Section, ...]) -> bool:
    return any(option[i].conflicts_with(option[j]) for i in range(len(option)) for j in range(i + 1, len(option)))


def _schedule_metrics(options: Sequence[tuple[Section, ...]]) -> tuple[int, int]:
    """(days on campus, idle minutes between classes) - used only to order equally-valid schedules."""
    by_day: dict[int, list[tuple[int, int]]] = {}
    for opt in options:
        for s in opt:
            for m in s.meetings:
                if m.timed:
                    for d in m.days:
                        by_day.setdefault(d, []).append((m.start, m.end))
    gaps = 0
    for spans in by_day.values():
        spans.sort()
        until = spans[0][1]
        for st, en in spans[1:]:
            gaps += max(0, st - until)
            until = max(until, en)
    return len(by_day), gaps


def find_schedules(choices: Mapping[str, list[tuple[Section, ...]]], limit: int = 3,
                   max_nodes: int = MAX_SEARCH_NODES, buffer: int = 0) -> tuple[list[dict[str, tuple[Section, ...]]], bool]:
    """Backtracking search for conflict-free section combinations.

    Returns up to ``limit`` schedules (fewest TBA sections, then fewest campus days, then fewest idle
    minutes) and whether the
    search hit ``max_nodes``. Courses with the fewest options are placed first."""
    order = sorted(choices, key=lambda c: len(choices[c]))
    found: list[dict[str, tuple[Section, ...]]] = []
    nodes = 0
    truncated = False
    keep = max(limit * 100, 300)  # rank among this many valid schedules

    def walk(i: int, picked: list[tuple[Section, ...]]) -> None:
        nonlocal nodes, truncated
        if truncated or len(found) >= keep:
            return
        nodes += 1
        if nodes > max_nodes:
            truncated = True
            return
        if i == len(order):
            found.append(dict(zip(order, picked)))
            return
        for opt in choices[order[i]]:
            if all(not _option_conflicts(opt, p, buffer) for p in picked):
                walk(i + 1, picked + [opt])

    walk(0, [])
    def rank(sch: dict) -> tuple:
        tba = sum(s.has_tba for opt in sch.values() for s in opt)  # prefer schedules whose times are known
        return (tba, *_schedule_metrics(list(sch.values())))

    found.sort(key=rank)
    return found[:limit], truncated


def check_plan(catalog: Catalog, plan: Iterable[str], completed: object = (), credit_limit: Optional[float] = 18,
               blocked: Sequence[Block] = (), n_schedules: int = 3, in_progress: Iterable[str] = ()) -> dict:
    """Validate a proposed semester. Pure code; see :func:`summarize` for the LLM explanation.

    ``in_progress`` courses (this term) count toward prerequisites for next term, as OSCAR allows,
    and every course that relies on one says so.
    """
    done = _completed_map(completed)
    current = [c for c in dict.fromkeys(prereq.normalize_code(c) for c in in_progress) if c not in done]
    done.update({c: None for c in current})
    codes = list(dict.fromkeys(prereq.normalize_code(c) for c in plan))
    verdicts: list[CourseVerdict] = []
    choices: dict[str, list[tuple[Section, ...]]] = {}
    assumptions: list[str] = []
    issues: list[str] = []

    for code in codes:
        off = catalog.offerings.get(code)
        v = CourseVerdict(code, off.title if off else "", "valid", off is not None, "met", "none")
        if code in current:
            v.notes.append("You're taking this now; taking it again may not earn credit.")
        elif code in done:
            v.notes.append("Already in your completed courses; taking it again may not earn credit.")

        if code in catalog.prereqs:
            expr = catalog.prereqs[code]
            v.prerequisites = prereq.to_text(expr)
            res = prereq.evaluate(expr, done, concurrent=codes)
            relies = sorted(prereq.leaves(expr) & set(current))
            if relies and res["status"] == "met":
                v.notes.append("Counts " + ", ".join(relies) + " as passed; you're taking "
                               + ("it" if len(relies) == 1 else "them") + " now and need to finish.")
            v.prereq_status = res["status"]
            v.missing_prereqs = res["missing"]
            assumptions += res["assumptions"]
            if res["status"] == "unmet":
                v.reasons.append("Missing prerequisites: " + "; ".join(res["missing"]))
                low = sorted({c for c, g in prereq.leaves(expr, with_grade=True)
                              if done.get(c) and prereq.grade_meets(done[c], g) is False})
                if low:
                    v.reasons.append("Grade below the required minimum in " + ", ".join(f"{c} ({done[c]})" for c in low) + ".")
            elif res["status"] == "unknown":
                v.notes.append("Prerequisite depends on something code can't verify: " + "; ".join(res["missing"]))
        else:
            v.prereq_status = "not_in_graph"
            v.prerequisites = "unknown"
            v.notes.append(f"No prerequisite data for this course in '{catalog.prereq_source}'.")

        if off is None:
            v.reasons.append("Not offered in this term" + (" on the Atlanta campus." if catalog.campus else "."))
        else:
            usable = [o for o in off.options if not _internal_conflict(o)]
            fitting = [o for o in usable if _fits_blocks(o, blocked)]
            if not fitting:
                v.reasons.append("Every section meets during your blocked times." if usable else "No usable section combination.")
            else:
                choices[code] = fitting
                v.credits = max(o[0].credits for o in fitting)
            if off.linked_components:
                assumptions.append(f"{code}: lab/recitation sections were linked to lectures by section letter; confirm the pairing in OSCAR.")
            if any(s.has_tba for o in off.options for s in o):
                v.notes.append("Some sections have TBA/asynchronous meetings that are not conflict-checked.")

        if v.reasons:
            v.status = "invalid"
        elif v.prereq_status in ("unknown", "not_in_graph"):
            v.status = "needs_review"
        verdicts.append(v)

    # schedule: only over courses that individually have fitting sections
    schedules, truncated = find_schedules(choices, n_schedules) if choices else ([], False)
    conflict_pairs: list[list[str]] = []
    if choices and not schedules:
        names = sorted(choices)
        for i, a in enumerate(names):
            for b in names[i + 1:]:
                if all(_option_conflicts(x, y) for x in choices[a] for y in choices[b]):
                    conflict_pairs.append([a, b])
        if conflict_pairs:
            for a, b in conflict_pairs:
                issues.append(f"{a} and {b} conflict in every section combination.")
        elif truncated:
            issues.append("The section search hit its limit before finding a conflict-free schedule.")
        else:
            issues.append("No combination of sections fits all of these courses together without a time conflict.")
        for v in verdicts:
            if any(v.course in p for p in conflict_pairs):
                v.status = "invalid"
                others = [p[0] if p[1] == v.course else p[1] for p in conflict_pairs if v.course in p]
                v.reasons.append("Time conflict with " + ", ".join(others) + " in every section combination.")

    credits = sum(v.credits or 0 for v in verdicts if v.course in choices)
    if schedules:
        credits = sum(opt[0].credits for opt in schedules[0].values())
    over = credit_limit is not None and credits > credit_limit
    if over:
        issues.append(f"Plan has {credits:g} credit hours, over your limit of {credit_limit:g}.")

    valid = bool(codes) and all(v.status == "valid" for v in verdicts) and bool(schedules) and not over
    needs_review = not valid and bool(schedules) and not over and all(v.status in ("valid", "needs_review") for v in verdicts)
    return {
        "verdict": "valid" if valid else "needs_review" if needs_review else "invalid",
        "courses": [asdict(v) for v in verdicts],
        "credits": credits,
        "credit_limit": credit_limit,
        "blocked": [b.describe() for b in blocked],
        "schedules": [_schedule_json(s) for s in schedules],
        "search_truncated": truncated,
        "issues": issues,
        "assumptions": sorted(set(assumptions)),
        "prereq_source": catalog.prereq_source,
        "feed_updated": catalog.feed_updated,
        "not_checked": ["seat availability", "major/level/class restrictions", "corequisites", "final-exam conflicts",
                        "thread/degree requirements"],
    }


def _schedule_json(sched: Mapping[str, tuple[Section, ...]]) -> dict:
    days, gaps = _schedule_metrics(list(sched.values()))
    rows = []
    for code in sorted(sched):
        for s in sched[code]:
            rows.append({
                "course": code, "section": s.label, "crn": s.crn, "type": s.schedule_type, "credits": s.credits,
                "meetings": [{"days": list(m.days), "start": m.start, "end": m.end, "location": m.location,
                              "text": m.describe()} for m in s.meetings],
                "instructors": list(s.instructors),
            })
    return {"sections": rows, "days_on_campus": days, "idle_minutes": gaps}


# --------------------------------------------------------------------------- LLM summary

SUMMARY_SYSTEM = """You are BuzzPlan, a course-planning assistant for Georgia Tech CS undergraduates.
You receive the result of a plan check that was computed by code. Explain it to the student in plain language.
Rules:
- The verdicts are final. Never change a verdict, never claim a course is valid or invalid unless the result says so.
- Mention every invalid course and its exact reason, and every course that needs review and why.
- Do not invent prerequisites, sections, times, requirements or advice that are not in the result.
- If a schedule was found, briefly describe the first one (days on campus, notable early/late classes).
- End with one sentence reminding the student to confirm registration details in OSCAR.
- At most 150 words. No headings. Short paragraphs or a few bullets are fine."""


def summary_payload(result: dict) -> dict:
    """The compact facts the summarizer sees (keeps prompts short and auditable)."""
    first = result["schedules"][0] if result["schedules"] else None
    return {
        "verdict": result["verdict"],
        "credits": result["credits"],
        "credit_limit": result["credit_limit"],
        "blocked_times": result["blocked"],
        "courses": [{k: c[k] for k in ("course", "title", "status", "prerequisites", "prereq_status", "missing_prereqs", "reasons", "notes")}
                    for c in result["courses"]],
        "plan_issues": result["issues"],
        "assumptions": result["assumptions"],
        "first_schedule": None if first is None else {
            "days_on_campus": first["days_on_campus"],
            "sections": [f"{r['course']} {r['section']} ({r['type']}): " + ", ".join(m["text"] for m in r["meetings"]) for r in first["sections"]],
        },
        "not_checked": result["not_checked"],
    }


def summarize(client: LLMClient, result: dict) -> str:
    return client.chat_text([
        {"role": "system", "content": SUMMARY_SYSTEM},
        {"role": "user", "content": "Plan check result (JSON):\n" + json.dumps(summary_payload(result), indent=1)},
    ])


def fallback_summary(result: dict) -> str:
    """Deterministic plain-text summary used when no LLM is configured."""
    lines = [{"valid": "This plan passes every check BuzzPlan runs.",
              "needs_review": "This plan has a conflict-free schedule, but some prerequisites need manual review.",
              "invalid": "This plan doesn't work as-is."}[result["verdict"]]]
    for c in result["courses"]:
        if c["status"] == "invalid":
            lines.append(f"{c['course']}: " + " ".join(c["reasons"]))
        elif c["status"] == "needs_review":
            lines.append(f"{c['course']}: " + " ".join(c["notes"]))
    lines += result["issues"]
    if result["schedules"]:
        lines.append(f"Best schedule: {result['credits']:g} credit hours over {result['schedules'][0]['days_on_campus']} days.")
    lines.append("Confirm sections, restrictions and seats in OSCAR before registering.")
    return "\n".join(lines)
