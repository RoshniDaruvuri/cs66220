"""Course combos that match a student's interests and goals. Code decides eligibility; the LLM only chooses.

1. ``PlanBuilder`` (suggest.py) works out which courses are eligible for each remaining requirement:
   offered, schedulable, prerequisites met, not ruled out by an advisor note, not already taken or registered.
2. The LLM sees only that menu (public course titles and descriptions), the student's stated interests and
   the credit target, and proposes up to 3 themed combos with a one-line reason per course.
3. Every proposed course is re-checked by ``PlanBuilder.add``: it must fill an open requirement, keep a
   conflict-free schedule and stay within the credit limit. Rejected courses are reported, and the combo is
   topped up toward the credit target by interest score.
4. Without an LLM (or if it fails), a keyword match over titles and descriptions builds one interest combo.
The default "Fastest degree progress" combo is always included, so the student can compare.

Nothing from the audit that identifies the student is sent: only requirement names and course codes.
"""
from __future__ import annotations

import json
import math
import re
from typing import Mapping, Optional

from .check import Catalog
from .llm import LLMClient
from .suggest import NOT_CHECKED, PlanBuilder

MAX_TEXT = 400
MENU_PER_REQ = 12
DESC_CHARS = 240

# Interest chips in the UI -> words that signal them in course titles/descriptions (keyword fallback and menu ranking).
TOPICS: dict[str, list[str]] = {
    "Machine learning": ["machine learning", "deep learning", "neural", "statistical learning", "data mining", "reinforcement learning"],
    "Artificial intelligence": ["artificial intelligence", "intelligent", "agents", "planning", "reasoning", "robot", "language"],
    "Natural language": ["natural language", "language", "linguistic", "text", "speech"],
    "Computer vision": ["vision", "image", "visual", "perception", "camera"],
    "Security & privacy": ["security", "cyber", "secure", "privacy", "cryptograph", "attack", "malware", "forensic", "network security"],
    "Systems & networking": ["operating system", "computer systems", "network", "distributed", "cloud", "compiler", "computer architecture", "parallel"],
    "Data & databases": ["database", "data", "query", "big data", "analytics", "visualization", "information"],
    "Theory & algorithms": ["algorithm", "complexity", "computation", "theory", "graph", "combinatori", "proof"],
    "HCI & design": ["human-computer", "interaction", "user", "design", "usability", "interface", "prototyp"],
    "Graphics & games": ["graphics", "game", "animation", "rendering", "virtual reality", "3d"],
    "Robotics": ["robot", "control", "autonomous", "kinematic", "sensor"],
    "Software engineering": ["software", "engineering", "testing", "agile", "requirements", "development"],
    "Computational science & biology": ["biolog", "genom", "bioinformatic", "scientific computing", "simulation", "computational"],
    "Education & society": ["education", "learning sciences", "society", "ethic", "policy", "law"],
    "Finance & economics": ["finance", "financial", "economic", "market", "trading", "risk"],
}
GOALS: dict[str, list[str]] = {
    "ML / AI engineer": ["machine learning", "deep learning", "neural", "artificial intelligence"],
    "Software engineer": ["software", "systems", "design", "development", "algorithm"],
    "Security engineer": ["security", "cyber", "privacy", "cryptograph", "network"],
    "Data scientist": ["data analysis", "data science", "statistic", "visualization", "machine learning", "analytics"],
    "Research / PhD": ["theory", "research", "advanced", "algorithm", "special topics"],
    "Product / UX": ["user", "design", "interaction", "human-computer"],
    "Startup / founder": ["entrepreneur", "startup", "product", "design", "venture"],
    "Quant / finance": ["finance", "stochastic", "optimization", "statistic", "market"],
    "Undecided": [],
}
_STOP = set("i me my want to the a an and or of in for on with into about like would love interested interest "
            "career job work be become get do more some any also really very after grad graduation school".split())


def clean_interests(raw: object) -> dict:
    """Validate {goals: [...], subjects: [...], notes: str}. Raises ValueError."""
    if raw is None:
        return {"goals": [], "subjects": [], "notes": ""}
    if not isinstance(raw, dict):
        raise ValueError("'interests' must be an object with goals, subjects and notes.")
    out = {}
    for key in ("goals", "subjects"):
        v = raw.get(key, [])
        if not isinstance(v, list) or len(v) > 15 or not all(isinstance(x, str) and 0 < len(x) <= 60 for x in v):
            raise ValueError(f"'interests.{key}' must be a list of short strings.")
        out[key] = list(dict.fromkeys(x.strip() for x in v))
    notes = raw.get("notes", "")
    if not isinstance(notes, str):
        raise ValueError("'interests.notes' must be text.")
    out["notes"] = re.sub(r"\s+", " ", notes).strip()[:MAX_TEXT]
    return out


def has_interests(interests: Mapping) -> bool:
    return bool(interests["goals"] or interests["subjects"] or interests["notes"])


def keywords(interests: Mapping) -> dict[str, str]:
    """keyword -> the interest it came from (for 'why' text)."""
    out: dict[str, str] = {}
    for s in interests["subjects"]:
        for k in TOPICS.get(s, [s.lower()]):
            out.setdefault(k, s)
    for g in interests["goals"]:
        for k in GOALS.get(g, [g.lower()]):
            out.setdefault(k, g)
    for w in re.findall(r"[a-zA-Z][a-zA-Z\-]{3,}", interests["notes"].lower()):
        if w not in _STOP:
            out.setdefault(w, "your notes")
    return out


def keyword_scores(catalog: Catalog, codes, interests: Mapping) -> tuple[dict[str, float], dict[str, str]]:
    """Score courses by interest words in their title (x2) and description; returns (score, why)."""
    kws = keywords(interests)
    scores, why = {}, {}
    for c in codes:
        off = catalog.offerings.get(c)
        if not off or not kws:
            continue
        title, desc = off.title.lower(), off.description.lower()
        hit = {k: src for k, src in kws.items() if re.search(r"\b" + re.escape(k), title + " " + desc)}
        if hit:
            scores[c] = sum(2 if re.search(r"\b" + re.escape(k), title) else 1 for k in hit)
            sources = list(dict.fromkeys(hit.values()))
            why[c] = "Matches " + ", ".join(sources[:3])
    return scores, why


SYSTEM = """You are BuzzPlan's course advisor for Georgia Tech students. Code has already worked out which courses \
the student is eligible to take next term and which degree requirement each one fills. Your job is to choose among \
them to fit the student's interests and goals.
Rules:
- Use only course codes from ELIGIBLE, each under a requirement it is listed for. Never invent courses or requirements.
- Already-registered courses are fixed and added automatically; do not list them.
- Each combo must list exactly courses_needed courses (fewer only if ELIGIBLE runs out). A requirement may take more \
than one course when its still_needed allows; never exceed still_needed.
- Propose up to 3 combos that differ meaningfully (for example: go deep on the main interest, combine two interests, \
or keep options open). Different combos should differ by at least two courses when the menu allows.
- title: at most 6 words. summary: at most 2 sentences on how the combo serves the student's stated goal.
- why: at most 20 words per course. It must point to something in that course's title or description. If a course is \
there only because a requirement needs it, say "Needed for <requirement>" instead of inventing a link to the interests.
- If no eligible course fits one of the student's interests, say so in the summary instead of stretching a course to fit.
- Do not claim anything about instructors, difficulty, workload, grades, or job outcomes. Times and conflicts are \
checked by code afterwards; ignore them."""

SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["combos"],
    "properties": {"combos": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["title", "summary", "courses"],
        "properties": {
            "title": {"type": "string"}, "summary": {"type": "string"},
            "courses": {"type": "array", "items": {
                "type": "object", "additionalProperties": False, "required": ["course", "requirement", "why"],
                "properties": {"course": {"type": "string"}, "requirement": {"type": "string"}, "why": {"type": "string"}}}}}}}},
}


def menu(plan: PlanBuilder, scores: Mapping[str, float]) -> list[dict]:
    """Eligible options per open requirement, best interest matches first, trimmed for the prompt."""
    out = []
    for r in plan.open_requirements():
        cands = [c for c, _ in plan.candidates(r) if plan.usable(c)]
        cands.sort(key=lambda c: -scores.get(c, 0))
        if not cands:
            continue
        left = r["need"] - r["met"]
        noun = ("class" if left == 1 else "classes") if r["unit"] == "classes" else ("credit" if left == 1 else "credits")
        need = f"{left:g} {noun}"
        out.append({"requirement": r["name"], "still_needed": need, "eligible": [
            {"course": c, "title": plan.catalog.title(c), "credits": plan.credits_of(c),
             "description": plan.catalog.offerings[c].description[:DESC_CHARS]} for c in cands[:MENU_PER_REQ]]})
    return out


def _combo(plan: PlanBuilder, target: float, title: str, summary: str, source: str, dropped=(), topped_up=False) -> dict:
    res = plan.result(target)
    if topped_up:
        for p in res["picks"]:
            if not p.get("registered") and not p.get("why"):
                p["why"] = "Added to reach your credit target"
    return {"title": title, "summary": summary, "source": source, "courses": res["picks"], "credits": res["credits"],
            "unfilled": res["unfilled"], "dropped": list(dropped), "assumptions": res["assumptions"]}


def recommend(catalog: Catalog, interests: object = None, client: Optional[LLMClient] = None,
              target_credits: float = 15, **plan_kw) -> dict:
    interests = clean_interests(interests)
    combos, error, source = [], None, "rules"

    fastest = PlanBuilder(catalog, **plan_kw)
    fastest.fill(target_credits)
    default = _combo(fastest, target_credits, "Fastest degree progress",
                     "Fills the most foundational remaining requirements first, so later courses unlock sooner.", "rules")

    if has_interests(interests):
        probe = PlanBuilder(catalog, **plan_kw)
        pool = {c for r in probe.reqs for c in r["options"]}
        scores, why = keyword_scores(catalog, pool, interests)
        items = menu(probe, scores)
        if client is not None and items:
            try:
                registered_credits = sum(p["credits"] for p in probe.picks)
                payload = {"student": interests, "target_credits": target_credits, "registered_credits": registered_credits,
                           # a count is easier for the model than credit arithmetic; most courses are 3 credits
                           "courses_needed": max(0, math.ceil((target_credits - registered_credits) / 3)),
                           "registered": [{"course": p["course"], "title": p["title"], "credits": p["credits"]} for p in probe.picks],
                           "requirements": items}
                answer = client.chat_json([{"role": "system", "content": SYSTEM},
                                           {"role": "user", "content": "ELIGIBLE and student (JSON):\n" + json.dumps(payload, indent=1)}],
                                          SCHEMA, "course_combos")
                source = client.name
                for proposal in answer.get("combos", [])[:3]:
                    plan, dropped = PlanBuilder(catalog, **plan_kw), []
                    for item in proposal.get("courses", []):
                        reason = plan.add(item.get("course", ""), item.get("requirement"), (item.get("why") or "").strip()[:200] or None)
                        if reason:
                            dropped.append({"course": item.get("course", ""), "reason": reason})
                    plan.fill(target_credits, scores, {c: w + "; added to reach your credit target" for c, w in why.items()})
                    combos.append(_combo(plan, target_credits, (proposal.get("title") or "Suggested combo")[:60],
                                         (proposal.get("summary") or "")[:300], client.name, dropped, topped_up=True))
            except Exception as e:  # the rule-based combos below still work
                error, source = f"{type(e).__name__}: {e}", "rules"
                combos = []
        if not combos and items:
            plan = PlanBuilder(catalog, **plan_kw)
            plan.fill(target_credits, scores, why, deep=True)
            combos.append(_combo(plan, target_credits, "Closest to your interests",
                                 "Fills open slots, such as electives, with eligible courses whose titles and descriptions "
                                 "mention what you're interested in.", "rules"))

    seen, unique = set(), []
    for c in combos + [default]:
        key = frozenset(p["course"] for p in c["courses"])
        if key not in seen:
            seen.add(key)
            unique.append(c)
        elif c is default:
            for u in unique:  # same courses as an interest combo: say so instead of repeating it
                if frozenset(p["course"] for p in u["courses"]) == key:
                    u["summary"] = (u["summary"] + " It's also the fastest path through your remaining requirements.").strip()
    out = {"term": fastest.label, "combos": unique, "source": source, "interests": interests,
           "target_credits": target_credits, "not_checked": NOT_CHECKED}
    if error:
        out["llm_error"] = error
    return out
