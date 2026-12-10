"""When is a course usually taught? Offering history from past GT Scheduler feeds, and an estimate for future terms.

``python -m buzzplan.history --build`` downloads each past term once (raw files are cached outside the repo) and
writes one compact file, ``data/history/offerings.json``: for every course, the past terms with a regular, for-credit
section on the Atlanta campus, plus its latest title, credits and prerequisite tree. Directed study, thesis,
dissertation, internship and co-op sections don't count as regular classes; courses that only have those are marked.

Everything about a future term is an estimate from past terms. Georgia Tech has not published those timetables.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import tempfile
import time
import urllib.request
from pathlib import Path
from typing import Iterable, Mapping, Optional

from . import prereq

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_PATH = ROOT / "data" / "history" / "offerings.json"
FEED_URL = "https://gt-scheduler.github.io/crawler-v2/{term}.json"
USER_AGENT = "course-research/0.1"
# Every term the feed's index marks as finalized before Spring 2027. Older ones exist (back to 202008) but are
# not finalized and include the pandemic terms.
TERMS = ["202208", "202302", "202305", "202308", "202402", "202405", "202408", "202502", "202505", "202508",
         "202602", "202605", "202608"]
CAMPUS = "Georgia Tech-Atlanta *"
SEASON_KEYS = {"02": "spring", "05": "summer", "08": "fall"}
NOT_REGULAR = {"Directed Study", "Thesis", "Dissertation", "Internship/Practicum", "Co-op Work Assignment"}
DECAY = 0.5  # each step back to the same season a year earlier counts half as much
PRIOR = 0.5  # weight of a 50/50 prior, so one or two terms never give certainty


def season(term: str) -> str:
    """'202708' -> 'fall'."""
    return SEASON_KEYS[term[4:]]


def term_name(term: str) -> str:
    """'202708' -> 'Fall 2027'."""
    return f"{season(term).capitalize()} {term[:4]}"


# --------------------------------------------------------------------------- building

def course_record(raw: list, caches: Mapping) -> Optional[str]:
    """'regular' if the course has a regular for-credit Atlanta section, 'directed' if only research-style ones."""
    kinds = set()
    for s in (raw[1] or {}).values():
        campus = html.unescape(caches["campuses"][s[4]]) if 0 <= s[4] < len(caches["campuses"]) else ""
        if campus != CAMPUS or not isinstance(s[2], (int, float)) or s[2] <= 0:
            continue
        kind = html.unescape(caches["scheduleTypes"][s[3]]).rstrip("*") if 0 <= s[3] < len(caches["scheduleTypes"]) else ""
        kinds.add("directed" if kind in NOT_REGULAR else "regular")
    return "regular" if "regular" in kinds else "directed" if kinds else None


def derive(feeds: Mapping[str, dict]) -> dict:
    """Reduce raw feeds {term: feed} to the compact history file."""
    terms = sorted(feeds)
    courses: dict[str, dict] = {}
    for term in terms:
        feed = feeds[term]
        if feed.get("version") != 3:
            raise ValueError(f"Unsupported feed version for {term} (expected 3).")
        for raw_code, raw in feed["courses"].items():
            kind = course_record(raw, feed["caches"])
            if kind is None:
                continue
            code = prereq.normalize_code(raw_code)
            row = courses.setdefault(code, {"regular": [], "directed": []})
            row[kind].append(term)
            if kind == "regular" or not row["regular"]:  # the latest regular term describes the course best
                credits = [s[2] for s in raw[1].values() if isinstance(s[2], (int, float)) and s[2] > 0
                           and html.unescape(feed["caches"]["campuses"][s[4]]) == CAMPUS]
                row.update(title=html.unescape(raw[0] or ""), credits=max(credits), prereqs=raw[2] or None, details_from=term)
    for row in courses.values():
        for key in ("directed", "prereqs"):
            if not row[key]:
                del row[key]
    return {"version": 1, "campus": CAMPUS.rstrip(" *"), "source": FEED_URL, "terms": terms,
            "feed_updated": {t: feeds[t].get("updatedAt") for t in terms}, "courses": dict(sorted(courses.items()))}


def fetch(term: str, raw_dir: Path, delay: float = 1.0) -> dict:
    """One past term, downloaded at most once into ``raw_dir``."""
    path = raw_dir / f"{term}.json"
    if not path.exists():
        raw_dir.mkdir(parents=True, exist_ok=True)
        time.sleep(delay)
        req = urllib.request.Request(FEED_URL.format(term=term), headers={"User-Agent": USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as r:
            path.write_bytes(r.read())
    return json.loads(path.read_text())


def build(terms: Iterable[str] = TERMS, raw_dir: Optional[Path] = None, out: Path = DEFAULT_PATH) -> dict:
    raw_dir = Path(raw_dir) if raw_dir else Path(tempfile.gettempdir()) / "gt-course-history"
    data = derive({t: fetch(t, raw_dir) for t in terms})
    out.parent.mkdir(parents=True, exist_ok=True)
    head = {k: v for k, v in data.items() if k != "courses"}
    rows = [f"{json.dumps(c)}: {json.dumps(r, separators=(',', ':'))}" for c, r in data["courses"].items()]
    out.write_text(json.dumps(head)[:-1] + ', "courses": {\n' + ",\n".join(rows) + "\n}}\n")  # one course per line
    return data


# --------------------------------------------------------------------------- reading

class OfferingHistory:
    """Past offerings of every course, with plain-English patterns and estimates for future terms."""

    def __init__(self, data: Mapping):
        self.terms: list[str] = sorted(data["terms"])
        self.courses: dict[str, dict] = {prereq.normalize_code(c): r for c, r in data["courses"].items()}
        self.feed_updated: dict = dict(data.get("feed_updated") or {})

    @classmethod
    def load(cls, path: Path = DEFAULT_PATH) -> "OfferingHistory":
        path = Path(path)
        if not path.exists():
            raise FileNotFoundError(f"No offering history at {path}. Run: python -m buzzplan.history --build")
        return cls(json.loads(path.read_text()))

    def before(self, term: str) -> "OfferingHistory":
        """The history as it looked before ``term`` (for back-testing). Titles and prerequisites keep later edits."""
        rows = {}
        for c, r in self.courses.items():
            regular, directed = [t for t in r["regular"] if t < term], [t for t in r.get("directed", []) if t < term]
            if regular or directed:
                rows[c] = {**r, "regular": regular, "directed": directed}
        return OfferingHistory({"terms": [t for t in self.terms if t < term], "courses": rows})

    # ---- course facts
    def offered(self, code: str) -> list[str]:
        """Past terms with a regular for-credit Atlanta section."""
        return list(self.courses.get(prereq.normalize_code(code), {}).get("regular", []))

    def directed_only(self, code: str) -> bool:
        """True if past terms only show directed study, thesis, internship or similar sections."""
        row = self.courses.get(prereq.normalize_code(code))
        return bool(row and not row["regular"])

    def title(self, code: str) -> str:
        return self.courses.get(prereq.normalize_code(code), {}).get("title", "")

    def credits(self, code: str) -> Optional[float]:
        return self.courses.get(prereq.normalize_code(code), {}).get("credits")

    def prereqs(self, code: str) -> tuple[bool, prereq.Node]:
        """(known, expression) as of the latest term on record. ``(False, None)`` means unknown, not "none"."""
        row = self.courses.get(prereq.normalize_code(code))
        return (True, prereq.from_gt_scheduler(row.get("prereqs"))) if row else (False, None)

    # ---- patterns and estimates
    def pattern(self, code: str) -> dict:
        """{"spring": [offered, total], "summer": [...], "fall": [...], "last_offered": term | None, "label": text}."""
        offered = set(self.offered(code))
        out: dict = {s: [sum(season(t) == s and t in offered for t in self.terms), sum(season(t) == s for t in self.terms)]
                     for s in ("spring", "summer", "fall")}
        out["last_offered"] = max(offered) if offered else None
        out["label"] = self._label(code, out)
        return out

    def _label(self, code: str, p: Mapping) -> str:
        if not p["last_offered"]:
            return "Only directed study or similar on record" if self.directed_only(code) else "No record"
        missed = [t for t in self.terms if t > p["last_offered"] and season(t) != "summer"]
        if len(missed) >= 2:  # a full year of regular semesters without it
            return f"Not offered since {term_name(p['last_offered'])}"
        (sp, spn), (su, sun), (fa, fan) = p["spring"], p["summer"], p["fall"]
        if sp + su + fa == 1:
            return f"Offered once, in {term_name(p['last_offered'])}"
        if not sp and not fa:
            return "Usually summer only" if su / sun > 0.5 else "Offered in some summers only"
        summer = ", and most summers" if sun and su / sun > 0.5 else ""
        if sp == spn and fa == fan and spn and fan:
            return "Offered every spring and fall" + summer
        if fa and not sp and not su:
            return "Usually fall only" if fa / fan > 0.5 else "Offered in some falls only"
        if sp and not fa and not su:
            return "Usually spring only" if sp / spn > 0.5 else "Offered in some springs only"
        fall_rate, spring_rate = fa / fan if fan else 0, sp / spn if spn else 0
        if fall_rate > 0.5 and spring_rate > 0.5:
            return "Offered most springs and falls" + summer
        if fall_rate > 0.5:
            return "Usually fall, sometimes spring" if sp else "Usually fall, sometimes summer"
        if spring_rate > 0.5:
            return "Usually spring, sometimes fall" if fa else "Usually spring, sometimes summer"
        return "Offered some semesters, with no clear pattern"

    def likely(self, code: str, term_code: str) -> dict:
        """Estimate whether ``code`` will have a regular Atlanta section in a future term.

        Only past terms in the same season count. The most recent has weight 1, the one before 0.5, then 0.25 and so on;
        a 50/50 prior with weight 0.5 is added. ``likely`` means the resulting share is at least 0.5, which works out to
        "it was taught the last time that season came around". Older terms only change how sure the estimate is.
        Weighting them more did no better in the back-test (results/pathway_evaluation.md).
        Confidence is "high" when at least 3 past terms all agree, "medium" when the share is at least 0.7 or at most
        0.3, "low" otherwise, and "unknown" when the course isn't on record.

        Returns {"likely": bool, "probability": float | None, "confidence": str, "offered": int, "total": int, "text": str}.
        """
        name = season(term_code)
        same = [t for t in self.terms if season(t) == name and t < term_code]
        offered = set(self.offered(code))
        hits = sum(t in offered for t in same)
        base = {"offered": hits, "total": len(same)}
        if not same or prereq.normalize_code(code) not in self.courses:
            return {"likely": False, "probability": None, "confidence": "unknown", **base,
                    "text": f"No past terms on record to estimate {term_name(term_code)} from."}
        weights = {t: DECAY ** i for i, t in enumerate(reversed(same))}
        p = (sum(w for t, w in weights.items() if t in offered) + PRIOR / 2) / (sum(weights.values()) + PRIOR)
        confidence = ("high" if len(same) >= 3 and hits in (0, len(same)) else
                      "medium" if p >= 0.7 or p <= 0.3 else "low")
        return {"likely": p >= 0.5, "probability": round(p, 2), "confidence": confidence, **base,
                "text": f"Estimate from past terms: offered in {hits} of the last {len(same)} {name} terms."}


def main(argv: Optional[list[str]] = None) -> None:
    ap = argparse.ArgumentParser(prog="python -m buzzplan.history", description="Course-offering history from past terms.")
    ap.add_argument("--build", action="store_true", help="download past terms and rebuild data/history/offerings.json")
    ap.add_argument("--raw-dir", type=Path, help="where raw downloads are cached (default: the system temp folder)")
    ap.add_argument("--terms", nargs="+", default=TERMS, help="term codes to include")
    ap.add_argument("--show", nargs="+", metavar="COURSE", help='print patterns, e.g. --show "CS 3510"')
    args = ap.parse_args(argv)
    if any(not re.fullmatch(r"\d{4}0[258]", t) for t in args.terms):
        ap.error("terms look like 202608 (02 spring, 05 summer, 08 fall)")
    if not args.build and not args.show:
        ap.error("nothing to do: pass --build or --show")
    if args.build:
        data = build(args.terms, args.raw_dir)
        print(f"{len(data['courses'])} courses over {len(data['terms'])} terms -> {DEFAULT_PATH} "
              f"({DEFAULT_PATH.stat().st_size // 1024} KB)")
    if args.show:
        hist = OfferingHistory.load()
        for c in args.show:
            print(prereq.normalize_code(c), json.dumps(hist.pattern(c)))


if __name__ == "__main__":
    main()
