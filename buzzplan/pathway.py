"""Course pathways across several semesters, up to the point where the audit's remaining requirements are covered.

Deterministic, no LLM. Each pathway is built in four steps:
  1. First term: ``PlanBuilder`` (suggest.py) against the real timetable, as next-semester planning does. A different
     start is used only if it finishes sooner (or matches more interests); "fastest" then says so in first_term_note.
  2. Choose a course for every requirement still open, most specific rules first. A course's unmet prerequisites are
     chosen with it. Each course counts toward one requirement; a prerequisite that also fits an open rule fills it.
  3. Lay the chosen courses out over later terms. A course goes in a term only when its prerequisites finish earlier
     and past terms suggest it is usually taught then (history.py). Courses that others wait on go first.
  4. Check the result for risks and describe the tradeoff from the facts.
The strategies differ in how they rank choices and how full a term may be; identical or near-identical results are
dropped, and so are ones that leave more requirements unplanned. Later terms are estimates: their timetables don't
exist yet, so meeting times can't be checked.

DegreeWorks audits list remaining rules, not total degree credits, so nothing here says a student will graduate.
"""
from __future__ import annotations

import re
from functools import lru_cache
from types import SimpleNamespace
from typing import Iterable, Mapping, Optional, Sequence, Union

from . import prereq
from .check import Block, Catalog
from .history import NOT_REGULAR, SEASON_KEYS, OfferingHistory, season, term_name
from .interests import clean_interests, has_interests, keyword_scores
from .sources import RAW, load_catalog_subject
from .suggest import NOT_CHECKED, PlanBuilder

HORIZON = 12  # most spring/fall terms to look ahead
SUMMER_CREDITS = 9  # a lighter default for summer terms
POSSIBLE = 0.25  # below "likely", but still worth planning (and flagging) when a course has no likely season
MAX_DEPTH = 8  # longest prerequisite chain followed
MAX_EXTRA = 6  # credits of extra prerequisites an interest match may cost before it ranks last
ESTIMATE_NOTE = ("Only the first term uses a published timetable. Later terms are estimates based on when each course was "
                 "taught before, so check every term again before registering.")
_LEVELS = {"listed": 0, "high": 0, "medium": 1, "low": 2, "unknown": 3}


def _and_more(items: Sequence[str], cap: int = 6) -> str:
    return ", ".join(items[:cap]) + (f" and {len(items) - cap} more" if len(items) > cap else "")


def _plural(n: float, one: str, many: str) -> str:
    return f"{n:g} {one if n == 1 else many}"


def _term_code(label: object) -> Optional[str]:
    """'Spring 2028' or '202802' -> '202802'; None if it's neither."""
    text = str(label or "").strip()
    if re.fullmatch(r"\d{4}0[258]", text):
        return text
    m = re.fullmatch(r"(spring|summer|fall) (\d{4})", text.lower())
    return m.group(2) + {v: k for k, v in SEASON_KEYS.items()}[m.group(1)] if m else None


def _terms(first: str, summers: bool, extra: Iterable[str]) -> list[str]:
    """The first term, then spring/fall terms (and summers if wanted, or if the student is registered for one)."""
    out, year, i, order = [], int(first[:4]), ("02", "05", "08").index(first[4:]), ("02", "05", "08")
    while sum(t[4:] != "05" for t in out) < HORIZON:
        term = f"{year}{order[i]}"
        if not out or order[i] != "05" or summers or term in extra:
            out.append(term)
        i, year = (i + 1) % 3, year + (i == 2)
    return out


class _Facts:
    """What is known about each course: timetable first, then past terms. Shared by every strategy."""

    def __init__(self, catalog: Catalog, history: OfferingHistory, terms: list[str]):
        self.catalog, self.history, self.terms = catalog, history, terms
        self.first = terms[0]
        self._info: dict[str, dict] = {}
        self._offer: dict[tuple, dict] = {}
        self._open: dict[str, list[bool]] = {}
        self.regular = {c for c, o in catalog.offerings.items()
                        if any(u[0].credits > 0 and u[0].schedule_type not in NOT_REGULAR for u in o.options)}
        # wildcards such as "CS 4XXX" expand to classes taught recently, never to directed study
        self.known = self.regular | {c for c, r in history.courses.items() if r["regular"]}

    def info(self, c: str) -> dict:
        if c not in self._info:
            off = self.catalog.offerings.get(c)
            known, node = self.history.prereqs(c)
            source = f"as of {term_name(self.history.courses[c]['details_from'])}" if known and self.history.courses[c].get("details_from") else "past terms"
            if c in self.catalog.prereqs:
                known, node, source = True, self.catalog.prereqs[c], term_name(self.first)
            credits = max(u[0].credits for u in off.options) if off else self.history.credits(c)
            self._info[c] = {"title": (off.title if off else "") or self.history.title(c),
                             "credits": float(credits) if credits else 3.0, "credits_known": bool(credits),
                             "known": known, "prereqs": node, "source": source if known else None,
                             "level": int(re.sub(r"\D", "", c.split(" ")[-1])[:4] or 0)}
        return self._info[c]

    def offer(self, c: str, term: str) -> dict:
        """history.likely, plus what the first term's timetable adds about courses with little or no history."""
        if (c, term) not in self._offer:
            est = self.history.likely(c, term)
            if not est["likely"] and c in self.regular and term != self.first and season(term) == season(self.first):
                est = {**est, "likely": True, "confidence": "low",
                       "text": f"Listed in the {term_name(self.first)} timetable, but rarely or never in earlier "
                               f"{season(term)} terms ({est['offered']} of {est['total']}), so this is a weak estimate."}
            self._offer[c, term] = est
        return self._offer[c, term]

    def open_in(self, c: str) -> list[bool]:
        """For each planning term, whether the course may be planned there. Index 0 is decided by the timetable."""
        if c not in self._open:
            later = [self.offer(c, t) for t in self.terms[1:]]
            likely = [o["likely"] for o in later]
            stale = self.history.pattern(c)["label"].startswith("Not offered")
            if not any(likely) and not stale:  # no likely season: fall back to one where it's at least possible
                likely = [(o["probability"] or 0) >= POSSIBLE and o["offered"] > 0 for o in later]
            self._open[c] = [c in self.regular] + likely
        return self._open[c]

    def seasons(self, c: str) -> int:
        """How many of the planned seasons usually offer the course (1 = it waits a year if missed)."""
        return len({season(t) for t, ok in zip(self.terms[1:], self.open_in(c)[1:]) if ok})

    def why_never(self, c: str) -> str:
        if self.history.directed_only(c) or (c in self.catalog.offerings and c not in self.regular):
            return "only directed study or similar is on record; arrange it with a faculty member or your advisor"
        p = self.history.pattern(c)
        if not p["last_offered"]:
            if c in self.catalog.elsewhere:
                return f"only offered {' / '.join(self.catalog.elsewhere[c])}, not on the Atlanta campus"
            return f"no regular Atlanta class in the {len(self.history.terms)} past terms on record"
        if p["summer"][0] and not any(t[4:] == "05" for t in self.terms):
            return f"past terms suggest it's mainly taught in summer ({p['label'].lower()}); include summer terms to plan it"
        return f"unlikely to be taught in the terms planned ({p['label'][0].lower() + p['label'][1:]})"


class _Pathway:
    """One strategy's plan."""

    def __init__(self, facts: _Facts, plan_kw: dict, later: Mapping[str, list[str]], target: float, limit: float,
                 credit_limit: float, style: str, scores: Mapping[str, float], why: Mapping[str, str], chains_first: bool = False):
        self.f, self.style, self.scores, self.why = facts, style, scores, why
        self.target, self.limit, self.later = target, limit, later
        registered = {prereq.normalize_code(r["course"]) for r in plan_kw["registered"]}
        # a lighter limit must not push out courses the student already registered for
        limit_now = max(limit, min(credit_limit, sum(facts.info(c)["credits"] for c in registered)))
        self.builder = b = PlanBuilder(facts.catalog, **plan_kw, credit_limit=limit_now)
        self.max_courses = b.max_courses
        self.reqs = [self._requirement(raw, r) for raw, r in zip(plan_kw["requirements"], b.reqs)]
        if not chains_first:
            b.fill(target, scores if style == "interest" else None, why if style == "interest" else None, deep=style == "interest")
        for mine, r in zip(self.reqs, b.reqs):
            mine["met"] = r["met"]
        self._settle()
        self.past = {c: g for c, g in b.have.items()}
        self.now: dict[str, None] = {}  # passed by the end of the first term
        self.chosen: dict[str, dict] = {}  # courses still to place: {"req": index | None, "est": term index, ...}
        self.rows: list[list[dict]] = [[] for _ in facts.terms]
        for p in b.picks:
            self._first_row(p)
        # registered courses the timetable can't place still count as taken once the term is over
        shown = {p["course"] for p in b.picks}
        in_later = {c for cs in later.values() for c in cs}
        self.warnings = [u["reason"] if u["requirement"] in u["reason"] else f"{u['requirement']}: {u['reason']}" for u in b.unfilled]
        self.now.update({c: None for c in registered - shown - in_later})
        self._met: dict[tuple, Optional[int]] = {}
        for term, codes in later.items():
            for c in codes:
                self.chosen[c] = {"req": None, "est": facts.terms.index(term), "fixed": term}
        self.lo = 0 if b.total < target and len(b.picks) < b.max_courses else 1
        self._choose()
        self._prune()
        self._lay_out()
        self._tighten()

    def _requirement(self, raw: Mapping, r: dict) -> dict:
        options: list[str] = []
        for p in raw.get("courses") or []:
            code = prereq.normalize_code(p)
            if "X" in code.split(" ")[-1]:
                rx = re.compile("^" + re.escape(code).replace("X", r"\d") + "$")
                options += sorted(c for c in self.f.known if rx.match(c))
            else:
                options.append(code)
        return {"name": r["name"], "unit": r["unit"], "need": r["need"], "met": 0, "broad": r["broad"],
                "options": list(dict.fromkeys(options)), "patterns": list(raw.get("courses") or []), "reason": None}

    def _settle(self) -> None:
        """Count first-term picks toward the narrowest open rule that lists them. The interest fill can spend a "pick
        one" rule's only options on free electives; the courses are fine, but the narrow rule needs one of them."""
        narrow = lambda j: (self.reqs[j]["broad"], len(self.reqs[j]["options"]), j)
        for p in self.builder.picks:
            c = p["course"]
            now = next((j for j, r in enumerate(self.reqs) if r["name"] == p["requirement"] and c in r["options"] and r["met"] > 0), None)
            if now is None:
                continue
            fits = [j for j, r in enumerate(self.reqs) if c in r["options"] and r["met"] < r["need"] and narrow(j) < narrow(now)]
            if fits:
                to = min(fits, key=narrow)
                self.reqs[now]["met"] -= self._value(self.reqs[now], c)
                self.reqs[to]["met"] += self._value(self.reqs[to], c)
                p["requirement"] = self.reqs[to]["name"]

    # ------------------------------------------------------------------ step 2: choosing courses
    def _record_of(self, c: str) -> Optional[str]:
        """'done' if the course can't be planned again, 'redo' if it was finished with a D or lower, else None."""
        if c in self.now:
            return "done"
        if c not in self.past:
            return None
        return "redo" if prereq.grade_meets(self.past[c], "C") is False else "done"

    def _free(self, c: str) -> bool:
        """Would this prerequisite also fill a requirement that's still open?"""
        return any(c in r["options"] and r["met"] < r["need"] for r in self.reqs)

    def _leaf(self, node: dict, stack: tuple, extra: dict) -> Optional[tuple[dict, int, bool]]:
        """(courses to add {code: term index}, first term index where the leaf is satisfied, needs a manual check)."""
        c, key = node["course"], (node["course"], node.get("min_grade"))
        if key not in self._met:
            met = lambda have: prereq.evaluate(node, have)["status"] == "met"
            self._met[key] = 0 if met(self.past) else 1 if met({**self.past, **self.now}) else None
        if self._met[key] is not None:
            return {}, self._met[key], False
        if "X" in c.split(" ")[-1]:  # transfer/AP equivalents can't be planned
            return None
        same_term = 0 if node.get("concurrent") else 1
        if c in extra:
            return {}, extra[c] + same_term, False
        if c in self.chosen:
            return {}, self.chosen[c]["est"] + same_term, False
        if c in self.now:
            return None
        sub = self._course(c, stack, extra)
        return (sub[0], sub[1] + same_term, sub[2]) if sub else None

    def _node(self, node: prereq.Node, stack: tuple, extra: dict) -> Optional[tuple[dict, int, bool]]:
        if node is None:
            return {}, 0, False
        if node["type"] == "course":
            return self._leaf(node, stack, extra)
        if node["type"] in ("test", "other"):
            return {}, 0, True
        if node["type"] == "and":
            added, ready, manual = {}, 0, False
            # alternatives last, so they can reuse what the fixed parts already need
            for child in sorted(node["children"], key=lambda n: n["type"] == "or"):
                got = self._node(child, stack, {**extra, **added})
                if got is None:
                    return None
                added.update(got[0])
                ready, manual = max(ready, got[1]), manual or got[2]
            return added, ready, manual
        best = None
        for child in node["children"]:
            got = self._node(child, stack, extra)
            if got is None:
                continue
            key = (got[2], self._cost(got[0]), got[1], len(got[0]))
            if best is None or key < best[0]:
                best = (key, got)
            if key == (False, 0, 0, 0):
                break
        return best[1] if best else None

    def _cost(self, added: Mapping[str, int]) -> float:
        """Credits that count toward nothing but a later course."""
        return sum(self.f.info(c)["credits"] for c in added if not self._free(c))

    def _course(self, c: str, stack: tuple = (), extra: Mapping[str, int] = {}) -> Optional[tuple[dict, int, bool]]:
        """How to reach a course: prerequisites to add (and itself), and the earliest term index it fits."""
        if c in stack or len(stack) >= MAX_DEPTH or c in self.builder.restricted:
            return None
        open_in = self.f.open_in(c)
        if not any(open_in):
            return None
        info = self.f.info(c)
        got = self._node(info["prereqs"], stack + (c,), dict(extra)) if info["known"] else ({}, 0, True)
        if got is None:
            return None
        start = max(got[1], self.lo)
        at = next((i for i in range(start, len(open_in)) if open_in[i] and (i or self._listed(c))), None)
        return ({**got[0], c: at}, at, got[2]) if at is not None else None

    def _listed(self, c: str) -> bool:
        return c in self.builder.pool and bool(self.builder.usable(c))

    def _rank(self, r: dict, c: str, got: tuple) -> tuple:
        added, at, manual = got
        f, info = self.f, self.f.info(c)
        extra = self._cost({k: v for k, v in added.items() if k != c})
        left = r["need"] - r["met"]
        size = 0 if r["unit"] == "classes" or 3 <= info["credits"] <= max(3, left) else 1
        doubt = _LEVELS[f.offer(c, f.terms[at])["confidence"]] if at else 0
        redo, score = self._record_of(c) == "redo", self.scores.get(c, 0)
        tail = (size, -self.builder.unlocks.get(c, 0), info["level"], c)
        if self.style == "interest":
            return (redo, extra > MAX_EXTRA, -score, manual, extra, at, doubt, *tail)
        if self.style == "steady":
            return (redo, manual, extra, doubt, -f.seasons(c), at, *tail)
        return (redo, manual, extra, at, doubt, *tail)

    def _choose(self) -> None:
        order = sorted(range(len(self.reqs)), key=lambda i: (self.reqs[i]["broad"], len(self.reqs[i]["options"]), i))
        for i in order:
            r = self.reqs[i]
            while r["met"] < r["need"]:
                best = self._best(r)
                if best is None and not self._swap(i):
                    r["reason"] = self._why_short(r)
                    break
                if best is not None:
                    self._commit(best[0], best[1], i)
                elif r["met"] < r["need"]:
                    continue

    def _best(self, r: dict, skip: str = "") -> Optional[tuple[str, tuple]]:
        best = None
        for c in r["options"]:
            if c == skip or c in self.chosen or self._record_of(c) == "done":
                continue
            got = self._course(c)
            if got is None:
                continue
            key = self._rank(r, c, got)
            if best is None or key < best[0]:
                best = (key, c, got)
        return best[1:] if best else None

    def _value(self, r: dict, c: str) -> float:
        return 1 if r["unit"] == "classes" else self.f.info(c)["credits"]

    def _swap(self, i: int) -> bool:
        """Every option is used elsewhere: move one here if the requirement it was filling has another choice."""
        r = self.reqs[i]
        for c in r["options"]:
            row = self.chosen.get(c)
            if not row or row.get("fixed") or row["req"] == i:
                continue
            if row["req"] is not None:
                other = self.reqs[row["req"]]
                instead = self._best(other, skip=c)
                if instead is None:
                    continue
                other["met"] -= self._value(other, c)
                j, row["req"] = row["req"], i
                r["met"] += self._value(r, c)
                self._commit(instead[0], instead[1], j)
            else:
                row["req"] = i
                r["met"] += self._value(r, c)
            return True
        return False

    def _commit(self, c: str, got: tuple, i: int) -> None:
        for p, at in got[0].items():
            req = i if p == c else None
            if req is None:  # a prerequisite may fill an open rule too; the most specific one gets it
                fits = [j for j, r in enumerate(self.reqs) if p in r["options"] and r["met"] < r["need"]]
                req = min(fits, key=lambda j: (self.reqs[j]["broad"], len(self.reqs[j]["options"]), j)) if fits else None
            self.chosen[p] = {"req": req, "est": at}
            if req is not None:
                self.reqs[req]["met"] += self._value(self.reqs[req], p)

    def _prune(self) -> None:
        """Drop prerequisite-only courses that later choices made unnecessary."""
        for p in [c for c, row in self.chosen.items() if row["req"] is None and not row.get("fixed")]:
            have = {**self.past, **self.now, **{c: None for c in self.chosen if c != p}}
            if p in self.past:
                have[p] = self.past[p]
            if not any(prereq.evaluate(self.f.info(c)["prereqs"], have)["status"] == "unmet"
                       for c in self.chosen if c != p and not self.chosen[c].get("fixed")):
                del self.chosen[p]

    def _why_short(self, r: dict) -> str:
        if not r["patterns"]:
            return "The audit rule doesn't list courses BuzzPlan can read. Ask your advisor how to fill it."
        if not r["options"]:
            return f"No regular class matching {_and_more([str(p) for p in r['patterns']])} is on record."
        groups: dict[str, list[str]] = {}
        for c in r["options"]:
            if c in self.chosen or self._record_of(c) == "done":
                why = "already completed, in progress, registered or planned for another requirement"
            elif c in self.builder.restricted:
                why = "ruled out by an advisor note"
            elif not any(self.f.open_in(c)):
                why = self.f.why_never(c)
            else:
                why = self._stuck(c)
            groups.setdefault(why, []).append(c)
        return " ".join(f"{_and_more(cs)}: {why}." for why, cs in groups.items())

    def _stuck(self, c: str) -> str:
        """The prerequisite that can't be planned."""
        node = prereq.canonicalize(self.f.info(c)["prereqs"])
        parts = node["children"] if node and node["type"] == "and" else [node] if node else []
        bad = [prereq.to_text(p) for p in parts if self._node(p, (c,), {}) is None]
        return (f"its prerequisites can't be planned from past offerings ({'; '.join(bad)})" if bad
                else f"no suitable term after its prerequisites within {HORIZON} semesters")

    # ------------------------------------------------------------------ step 3: terms
    def _waiting(self) -> dict[str, int]:
        """Longest line of chosen courses behind each course."""
        needs = {c: prereq.leaves(self.f.info(c)["prereqs"]) & set(self.chosen) - {c} for c in self.chosen}
        memo: dict[str, int] = {}

        def behind(c: str, seen: frozenset) -> int:
            if c not in memo:
                after = [d for d, ps in needs.items() if c in ps and d not in seen]
                memo[c] = 1 + max((behind(d, seen | {c}) for d in after), default=0)
            return memo[c]
        return {c: behind(c, frozenset({c})) for c in self.chosen}

    def _lay_out(self) -> None:
        f, waiting = self.f, self._waiting()
        left = dict(self.chosen)
        # free electives wait behind specific rules, so a first-year isn't sent to 4000-level classes first
        elective = lambda c: left[c]["req"] is not None and self.reqs[left[c]["req"]]["broad"]
        rank = lambda c: (-waiting[c], elective(c), f.seasons(c), -self.scores.get(c, 0) if self.style == "interest" else 0, f.info(c)["level"], c)
        order = sorted(left, key=rank)
        have = dict(self.past)
        for i, term in enumerate(f.terms):
            if not left:
                break
            row = self.rows[i]
            for c in [c for c in order if c in left and left[c].get("fixed") == term]:
                row.append(self._row(c, i, have, registered=True))
                del left[c]
            summer = term[4:] == "05"
            target = min(self.target, SUMMER_CREDITS) if summer else self.target
            limit = min(self.limit, SUMMER_CREDITS) if summer else self.limit
            total = self.builder.total if i == 0 else sum(x["credits"] for x in row)
            again = i > 0 or self.lo == 0
            while again:
                again = False
                for c in order:
                    if total >= target or len(row) >= self.max_courses:
                        break
                    if c not in left or left[c].get("fixed") or not f.open_in(c)[i] or (i == 0 and not self._listed(c)):
                        continue
                    info = f.info(c)
                    status = prereq.evaluate(info["prereqs"], have, [x["course"] for x in row])["status"] if info["known"] else "unknown"
                    if status == "unmet" or total + info["credits"] > limit:
                        continue
                    if i == 0:
                        if self.builder.try_add(c):
                            continue
                        self.builder.picks.append({"course": c})  # keeps its course count right
                    row.append(self._row(c, i, have, status=status))
                    del left[c]
                    total += info["credits"]
                    again = True  # a same-term (concurrent) prerequisite may have just been added
            have.update({x["course"]: None for x in row})
            if i == 0:
                have.update(self.now)
        late: dict[int, list[str]] = {}
        for c, row in left.items():
            if row["req"] is not None:
                late.setdefault(row["req"], []).append(c)
            else:
                self.warnings.append(f"{c}: couldn't be placed within {HORIZON} semesters.")
        for i, codes in late.items():
            r = self.reqs[i]
            r["met"] -= sum(self._value(r, c) for c in codes)
            text = f"{_and_more(codes)} couldn't be placed within {HORIZON} semesters at this credit load, given past offerings."
            r["reason"] = f"{r['reason']} {text}" if r["reason"] else text
        while self.rows and not self.rows[-1]:
            self.rows.pop()

    def _tighten(self) -> None:
        """Drop the last term when every course in it can be swapped for another option that fits an earlier one."""
        def have_before(rows: list, i: int) -> dict:
            return {**self.past, **self.now, **{x["course"]: None for row in rows[:i] for x in row}}

        def swap(x: dict, rows: list) -> bool:
            c, req = x["course"], self.chosen.get(x["course"], {}).get("req")
            if x["kind"] != "requirement" or req is None:
                return False
            r, used, best = self.reqs[req], {y["course"] for row in self.rows + rows for y in row}, None
            for alt in r["options"]:
                info = self.f.info(alt)
                if (alt in used or self._record_of(alt) or alt in self.builder.restricted or not info["known"]
                        or (r["unit"] != "classes" and info["credits"] < x["credits"])
                        or (self.style == "interest" and self.scores.get(alt, 0) < self.scores.get(c, 0))):
                    continue
                for i in range(1, len(rows)):
                    total, summer = sum(y["credits"] for y in rows[i]), self.f.terms[i][4:] == "05"
                    target, limit = ((min(n, SUMMER_CREDITS) if summer else n) for n in (self.target, self.limit))
                    if (self.f.open_in(alt)[i] and len(rows[i]) < self.max_courses and total < target
                            and total + info["credits"] <= limit
                            and prereq.evaluate(info["prereqs"], have_before(rows, i))["status"] == "met"):
                        key = (_LEVELS[self.f.offer(alt, self.f.terms[i])["confidence"]], i, info["level"], alt)
                        best = min(best or (key, alt, i), (key, alt, i))
                        break
            if best is None:
                return False
            _, alt, i = best
            self.chosen[alt] = {"req": req, "est": i}
            rows[i].append(self._row(alt, i, have_before(rows, i)))
            r["met"] += self._value(r, alt) - self._value(r, c)
            return True

        while len(self.rows) > 2:
            rows, met = [list(row) for row in self.rows[:-1]], [r["met"] for r in self.reqs]
            if not all(swap(x, rows) for x in self.rows[-1]):
                for r, m in zip(self.reqs, met):
                    r["met"] = m
                break
            self.rows = rows
            while self.rows and not self.rows[-1]:
                self.rows.pop()
        while True:  # a replaced course's own prerequisites may no longer be needed
            links = self._links()
            spare = next(((i, x) for i, row in enumerate(self.rows) for x in row
                          if x["kind"] == "prerequisite" and not links.get(x["course"])), None)
            if spare is None:
                break
            self.rows[spare[0]].remove(spare[1])

    # ------------------------------------------------------------------ rows
    def _first_row(self, p: dict) -> None:
        c = p["course"]
        self.rows[0].append(self._row(c, 0, self.past, registered=bool(p.get("registered")), requirement=p["requirement"],
                                      note=p.get("note"), credits=p["credits"]))
        self.now[c] = None

    def _row(self, c: str, i: int, have: Mapping, registered: bool = False, requirement: Optional[str] = None,
             status: Optional[str] = None, note: Optional[str] = None, credits: Optional[float] = None) -> dict:
        f, info, term = self.f, self.f.info(c), self.f.terms[i]
        chosen = self.chosen.get(c)
        if chosen and chosen["req"] is not None:
            requirement = self.reqs[chosen["req"]]["name"]
        if status is None:
            status = prereq.evaluate(info["prereqs"], have)["status"] if info["known"] else "unknown"
        notes = [note] if note else []
        relies = sorted(prereq.leaves(info["prereqs"]) & set(self.builder.current))
        if i == 0 and relies and not note:
            notes.append("Counts on passing " + ", ".join(relies) + " this term")
        if not info["known"]:
            notes.append("Prerequisites unknown: no record of them. Check OSCAR or your advisor")
        elif status == "unknown":
            notes.append("Prerequisite needs a manual check: " + prereq.to_text(info["prereqs"]))
        if not info["credits_known"]:
            notes.append("Credits unknown; counted as 3")
        redo = c in self.past and self._record_of(c) == "redo"
        if redo:
            notes.append(f"Repeat: your grade of {self.past[c]} is too low for a later course or rule. Ask your advisor how a repeat counts")
        if i == 0:
            offering = {"confidence": "listed", "probability": None,
                        "text": f"In the {term_name(term)} timetable."}
        else:
            est = f.offer(c, term)
            offering = {"confidence": est["confidence"] if est["likely"] else "low" if est["confidence"] != "unknown" else "unknown",
                        "probability": est["probability"], "text": est["text"]}
        return {"course": c, "title": info["title"], "credits": float(credits if credits is not None else info["credits"]),
                "kind": "registered" if registered else "requirement" if requirement else "prerequisite",
                "requirement": requirement, "prerequisite_for": [], "reason": "", "offering": offering,
                "label": f.history.pattern(c)["label"],
                "prerequisites": {"status": status, "text": prereq.to_text(info["prereqs"]) if info["known"] else "unknown",
                                  "source": info["source"]},
                "interest": self.why.get(c), "repeat": redo, "notes": notes}

    # ------------------------------------------------------------------ step 4: result
    def _links(self) -> dict[str, list[str]]:
        """{course: later planned courses that can't be taken without it}."""
        out: dict[str, list[str]] = {}
        planned = {x["course"] for row in self.rows for x in row}
        have: dict = {**self.past}
        for i, row in enumerate(self.rows):
            here = {x["course"] for x in row}
            for x in row:
                node = self.f.info(x["course"])["prereqs"]
                conc = here - {x["course"]}
                for p in prereq.leaves(node) & planned - {x["course"]}:
                    if p not in have and p not in here or p in self.past and not self._is_repeat(p):
                        continue
                    without = {k: v for k, v in have.items() if k != p}
                    if p in self.past:
                        without[p] = self.past[p]
                    if prereq.evaluate(node, without, conc - {p})["status"] == "unmet" and \
                            prereq.evaluate(node, have, conc)["status"] != "unmet":
                        out.setdefault(p, []).append(x["course"])
            have.update({c: None for c in here})
            if i == 0:
                have.update(self.now)
        return out

    def _is_repeat(self, c: str) -> bool:
        return any(x["course"] == c and x["repeat"] for row in self.rows for x in row)

    def _chain(self, links: Mapping[str, list[str]]) -> list[str]:
        def longest(c: str) -> list[str]:
            return [c] + max((longest(d) for d in links.get(c, [])), key=len, default=[])
        return max((longest(c) for c in sorted(links)), key=len, default=[])

    def result(self, graduation_term: Optional[str]) -> dict:
        f, links = self.f, self._links()
        terms = []
        for i, row in enumerate(self.rows):
            for x in row:
                x["prerequisite_for"] = links.get(x["course"], [])
                if x["kind"] == "registered":
                    x["reason"] = f"Already registered for {term_name(f.terms[i])}"
                elif x["requirement"]:
                    x["reason"] = x["requirement"]
                else:
                    x["reason"] = "Prerequisite for " + (_and_more(x["prerequisite_for"], 3) or "a planned course")
            credits = sum(x["credits"] for x in row)
            terms.append({"term": f.terms[i], "label": term_name(f.terms[i]), "credits": credits,
                          "timetable": "published" if i == 0 else "estimated", "courses": row})
        unplanned = [{"requirement": r["name"], "needed": r["need"], "planned": r["met"], "unit": r["unit"],
                      "reason": r["reason"] or "Not planned."} for r in self.reqs if r["met"] < r["need"]]
        courses = [x for t in terms for x in t["courses"]]
        finish = f.terms[len(terms) - 1] if terms else None
        loads = [t["credits"] for t in terms if t["credits"]]
        meets = None if graduation_term is None else not unplanned and (finish is None or finish <= graduation_term)
        return {"id": self.style, "title": "", "tradeoff": "", "terms": terms, "finish_term": finish,
                "finish_label": term_name(finish) if finish else None, "semesters": len(loads),
                "total_credits": sum(loads), "extra_prerequisite_credits": sum(x["credits"] for x in courses if x["kind"] == "prerequisite"),
                "average_credits": round(sum(loads) / len(loads), 1) if loads else 0, "max_credits": max(loads, default=0),
                "complete": not unplanned, "meets_graduation_term": meets, "unplanned": unplanned,
                "interest_matches": sum(self.scores.get(x["course"], 0) > 0 for x in courses),
                "risks": self._risks(terms, unplanned, links, graduation_term, meets, finish),
                "first_term_note": None, "warnings": self.warnings, "assumptions": self._assumptions(courses)}

    def _assumptions(self, courses: list[dict]) -> list[str]:
        current = set(self.builder.current)  # covered by the sentence below
        out = [a for a in self.builder.assumptions if not any(c in a for c in current)]
        relied = sorted({p for x in courses for p in prereq.leaves(self.f.info(x["course"])["prereqs"])} & current)
        if relied:
            out.append("Assumes you pass " + ", ".join(relied) + " this term.")
        out.append("Assumes every planned course is passed with the grade later courses need.")
        return list(dict.fromkeys(out))

    def _risks(self, terms, unplanned, links, graduation_term, meets, finish) -> list[dict]:
        f, out = self.f, []
        risk = lambda kind, text, courses: out.append({"kind": kind, "text": text, "courses": courses})
        if unplanned:
            risk("incomplete", f"{_plural(len(unplanned), 'requirement', 'requirements')} couldn't be fully planned: "
                 + _and_more([u["requirement"] for u in unplanned], 4) + ".", [])
        elif meets is False:
            risk("late", f"Finishes after your goal of {term_name(graduation_term)}.", [])
        weak, once, unknown, stale = [], {}, [], []
        for t in terms[1:]:
            for x in t["courses"]:
                c = x["course"]
                if x["kind"] == "registered":
                    continue
                if not f.history.offered(c) or f.history.pattern(c)["label"].startswith("Not offered"):
                    stale.append(c)
                elif x["offering"]["confidence"] in ("low", "unknown"):
                    weak.append(c)
                elif f.seasons(c) == 1:
                    once.setdefault(season(t["term"]), []).append(c)
        for t in terms:
            unknown += [x["course"] for x in t["courses"] if x["prerequisites"]["status"] == "unknown"]
        for name, cs in once.items():
            risk("one_season", f"{_and_more(cs)}: recently taught in {name} only, so missing the planned term could cost a year.", cs)
        chain = self._chain(links)
        if len(chain) >= 3:
            risk("long_chain", f"{' → '.join(chain)} must be taken in order, so a delay in one pushes back the rest.", chain)
        if stale:
            risk("no_recent_offering", f"{_and_more(stale)}: no recent regular offering on record before {term_name(f.first)}.", stale)
        if weak:
            risk("weak_estimate", f"{_and_more(weak)}: past offerings are irregular, so the planned term is a guess. Have a backup.", weak)
        if unknown:
            risk("check_prerequisites", f"{_and_more(unknown)}: prerequisites couldn't be confirmed from the data. Check OSCAR.", unknown)
        return out


TITLES = {"fastest": "Fastest finish", "lighter": "Lighter terms", "interest": "Best interest match", "steady": "Most dependable offerings"}


def _signature(p: dict) -> dict[str, str]:
    return {x["course"]: t["term"] for t in p["terms"] for x in t["courses"]}


def _same(a: dict, b: dict) -> bool:
    """Not a real alternative: finishes together, similar load, and at most one course differs."""
    x, y = _signature(a), _signature(b)
    return (a["finish_term"] == b["finish_term"] and abs(a["max_credits"] - b["max_credits"]) <= 1
            and len(set(x) ^ set(y)) <= 2)


def _tradeoff(p: dict, others: list[dict], wants: bool) -> str:
    """One sentence comparing this pathway with the rest, from computed facts only."""
    if not p["terms"]:
        return "Nothing could be planned."
    if p["complete"]:
        lead = f"Covers the remaining audit requirements by {p['finish_label']}"
    else:
        lead = f"Runs through {p['finish_label']} but leaves {_plural(len(p['unplanned']), 'requirement', 'requirements')} unplanned"
    text = f"{lead}, averaging {p['average_credits']:g} credits a term (at most {p['max_credits']:g})"
    facts = []
    comparable = [o for o in others if o["complete"] == p["complete"] and o["terms"]]
    if comparable:
        gaps = [p["semesters"] - o["semesters"] for o in comparable]
        if all(g < 0 for g in gaps):
            facts.append(f"{_plural(-max(gaps), 'term', 'terms')} fewer than the next option")
        elif max(gaps) > 0:
            facts.append(f"{_plural(max(gaps), 'term', 'terms')} more than the shortest option")
        else:
            facts.append("as few terms as any option here")
        extra = p["total_credits"] - min(o["total_credits"] for o in comparable)
        if extra > 0:
            facts.append(f"{_plural(extra, 'more credit', 'more credits')} in total than the smallest plan")
    if wants:
        facts.append(f"{_plural(p['interest_matches'], 'course matches', 'courses match')} your interests")
    shaky = {c for r in p["risks"] if r["kind"] in ("one_season", "weak_estimate", "no_recent_offering") for c in r["courses"]}
    if shaky:
        facts.append(f"{_plural(len(shaky), 'course depends', 'courses depend')} on a single season or an uncertain offering")
    return text + ("; " + ", and ".join([", ".join(facts[:-1]), facts[-1]] if len(facts) > 1 else facts) if facts else "") + "."


def plan_pathways(catalog: Catalog, history: OfferingHistory, *, completed: object, in_progress: Sequence[str] = (),
                  registered: Sequence[Mapping] = (), requirements: Sequence[Mapping], notes: Sequence[str] = (),
                  available: Union[Iterable[str], Mapping[str, Iterable[Iterable[str]]], None] = None,
                  blocked: Sequence[Block] = (), buffer: int = 0, first_term: str = "202702",
                  graduation_term: Optional[str] = None, credits_per_term: float = 15, credit_limit: float = 18,
                  summers: bool = False, interests: object = None, max_courses: int = 6,
                  unavailable: Mapping[str, str] = {}, cancelled_crns: Iterable[str] = ()) -> dict:
    """Up to 3 different course sequences that cover the audit's remaining requirements.

    Arguments match ``PlanBuilder``; ``unavailable`` and ``cancelled_crns`` (from a live OSCAR check) affect only the
    first term. ``graduation_term`` is a term code or label ("202805" / "Summer 2028"). ``credits_per_term`` is the
    target: terms stop growing once they reach it and never pass ``credit_limit``. Summers, if included, hold at most
    9 credits. Raises ValueError for a bad term or credit value.

    Returns (JSON-serializable)::

        {"first_term": "202702", "first_label": "Spring 2027", "graduation_term": "202805" | None,
         "message": str | None,              # set when there is nothing to plan, or the goal can't be met
         "estimate_note": str,               # always show this: later terms are estimates
         "history_terms": ["202208", ...],   # past terms the estimates use
         "not_checked": [str, ...],
         "pathways": [{
           "id": "fastest" | "lighter" | "interest" | "steady", "title": str, "tradeoff": str,
           "finish_term": "202808", "finish_label": "Fall 2028",
           "semesters": int, "total_credits": float,        # planned credits only, not degree credits
           "extra_prerequisite_credits": float,             # part of total_credits that fills no requirement
           "average_credits": float, "max_credits": float,
           "complete": bool,                 # every remaining audit requirement is planned (not "will graduate")
           "meets_graduation_term": bool | None,            # None without a goal; False if incomplete
           "interest_matches": int,
           "terms": [{"term": "202702", "label": "Spring 2027", "credits": float,
                      "timetable": "published" | "estimated",
                      "courses": [{
                        "course": "CS 3510", "title": str, "credits": float,
                        "kind": "requirement" | "prerequisite" | "registered",
                        "requirement": str | None, "prerequisite_for": ["CS 4650"],
                        "reason": "Theory" | "Prerequisite for CS 4238" | "Already registered for Spring 2027",
                        "offering": {"confidence": "listed" | "high" | "medium" | "low" | "unknown",
                                     "probability": float | None, "text": str},
                        "label": "Usually fall only",       # history pattern
                        "prerequisites": {"status": "met" | "unmet" | "unknown", "text": str, "source": str | None},
                        "interest": str | None, "repeat": bool, "notes": [str]}]}],
           "unplanned": [{"requirement": str, "needed": float, "planned": float, "unit": "classes" | "credits", "reason": str}],
           "risks": [{"kind": "incomplete" | "late" | "one_season" | "long_chain" | "no_recent_offering" |
                              "weak_estimate" | "check_prerequisites", "text": str, "courses": [str]}],
           "first_term_note": str | None,    # set when "fastest" starts differently from next-semester planning, with why
           "warnings": [str],                # e.g. a registered course that isn't in the timetable
           "assumptions": [str]}]}

    A term's ``courses`` can be empty when nothing fits it (for example, no first-term section at a free time).
    "unmet" only appears on courses the student is already registered for.
    """
    if not re.fullmatch(r"\d{4}0[258]", str(first_term)):
        raise ValueError("'first_term' must be a term code such as 202702.")
    goal = _term_code(graduation_term) if graduation_term else None
    if graduation_term and (goal is None or goal < first_term):
        raise ValueError(f"'graduation_term' must be a term code such as 202805, no earlier than {term_name(first_term)}.")
    if not 0 < credits_per_term <= credit_limit:
        raise ValueError("'credits_per_term' must be above 0 and no more than the credit limit.")

    later: dict[str, list[str]] = {}
    for r in registered:
        term = _term_code(r.get("term"))
        if term and term > first_term:
            later.setdefault(term, []).append(prereq.normalize_code(r["course"]))
    terms = _terms(first_term, summers, set(later))
    later = {t: cs for t, cs in later.items() if t in terms}
    facts = _Facts(catalog, history, terms)
    if available is None:  # the browser's list already leaves directed study out; match it
        available = facts.regular
    elif not isinstance(available, Mapping):
        available = list(available)
    requirements = list(requirements)
    plan_kw = {"term": first_term, "completed": completed, "in_progress": in_progress, "registered": registered,
               "requirements": requirements, "notes": notes, "available": available, "buffer": buffer, "blocked": blocked,
               "max_courses": max_courses, "unavailable": unavailable, "cancelled_crns": list(cancelled_crns)}

    wishes = clean_interests(interests)
    wants = has_interests(wishes)
    scores, why = _interest_scores(facts, requirements, wishes) if wants else ({}, {})

    def build(style: str, target: float, limit: float, chains_first: bool = False) -> dict:
        return _Pathway(facts, plan_kw, later, target, limit, credit_limit, style, scores, why, chains_first).result(goal)

    # "fastest" normally starts with the same first term as next-semester planning; starting on long prerequisite
    # chains instead is used only when it ends sooner
    usual, early = (build("fastest", credits_per_term, credit_limit, ahead) for ahead in (False, True))
    fastest = min((usual, early), key=lambda p: (len(p["unplanned"]), p["finish_term"] or "", p["total_credits"]))
    if fastest is early:
        before = {x["course"] for x in usual["terms"][0]["courses"]} if usual["terms"] else set()
        now = [x["course"] for x in early["terms"][0]["courses"] if x["course"] not in before]
        gain = ("finishes sooner" if len(early["unplanned"]) == len(usual["unplanned"]) and early["finish_term"] < usual["finish_term"]
                else "covers more of the audit" if len(early["unplanned"]) < len(usual["unplanned"]) else "takes fewer credits")
        fastest["first_term_note"] = (f"{term_name(first_term)} differs from planning that semester alone: starting {_and_more(now)} "
                                      f"now {gain}." if now else None)
    light = 12 if credits_per_term > 12 else credits_per_term - 3
    candidates = [fastest]
    if wants:
        # planning the first term alone can fill a rule with a so-so course when a better match is taught next fall
        candidates.append(min((build("interest", credits_per_term, credit_limit, ahead) for ahead in (False, True)),
                              key=lambda p: (len(p["unplanned"]), -p["interest_matches"], p["finish_term"] or "", p["total_credits"])))
    if light >= 6:
        candidates.append(build("lighter", light, min(credit_limit, light + 2)))
    candidates.append(build("steady", credits_per_term, credit_limit))

    kept: list[dict] = []
    for p in candidates:
        if p["terms"] and len(p["unplanned"]) <= len(fastest["unplanned"]) and len(kept) < 3 and not any(_same(p, k) for k in kept):
            kept.append(p)
    kept[1:] = [p for p in kept[1:] if not _pointless(p, kept[0])]
    for p in kept:
        p["title"] = TITLES[p["id"]]
        p["tradeoff"] = _tradeoff(p, [o for o in kept if o is not p], wants)

    message = None
    if not kept:
        message = ("The audit lists no remaining requirements to plan." if not requirements
                   else "Nothing could be planned. " + " ".join(f"{u['requirement']}: {u['reason']}" for u in fastest["unplanned"]))
    elif goal and not any(p["meets_graduation_term"] for p in kept):
        message = f"None of these pathways covers every remaining requirement by {term_name(goal)}."
    return {"first_term": first_term, "first_label": term_name(first_term), "graduation_term": goal, "message": message,
            "estimate_note": ESTIMATE_NOTE, "history_terms": history.terms,
            "not_checked": [*NOT_CHECKED, "meeting times after the first term", "total credits needed to graduate"],
            "pathways": kept}


def _pointless(p: dict, fastest: dict) -> bool:
    """Lower load is the only reason to pick "lighter"; dependable offerings the only reason to pick "steady"."""
    risky = lambda q: sum(len(r["courses"]) for r in q["risks"] if r["kind"] in ("one_season", "weak_estimate", "no_recent_offering"))
    if p["id"] == "lighter":
        return p["max_credits"] >= fastest["max_credits"]
    if p["id"] == "steady":
        return risky(p) >= risky(fastest)
    return False


@lru_cache(maxsize=None)
def _catalog_subject(subject: str) -> dict[str, dict]:
    """Bundled catalog pages only; never downloads."""
    return load_catalog_subject(subject) if (RAW / "catalog" / f"{subject.lower()}.html").exists() else {}


def _catalog_text(code: str) -> str:
    return _catalog_subject(code.split(" ")[0]).get(code, {}).get("description", "")


def _interest_scores(facts: _Facts, requirements: Sequence[Mapping], wishes: Mapping) -> tuple[dict, dict]:
    """interests.keyword_scores over every option. Courses that aren't in the first term's timetable use the bundled
    catalog's description, or only their title if the subject isn't bundled."""
    pats = {prereq.normalize_code(p) for r in requirements for p in r.get("courses") or []}
    rxs = [re.compile("^" + re.escape(p).replace("X", r"\d") + "$") for p in pats if "X" in p.split(" ")[-1]]
    codes = {c for c in facts.known if any(rx.match(c) for rx in rxs)} | {p for p in pats if "X" not in p.split(" ")[-1]}
    described = {}
    for c in codes:
        off = facts.catalog.offerings.get(c)
        described[c] = SimpleNamespace(title=facts.info(c)["title"], description=off.description if off and off.description else _catalog_text(c))
    return keyword_scores(SimpleNamespace(offerings=described), codes, wishes)
