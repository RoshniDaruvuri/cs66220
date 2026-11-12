"""Fetch and cache the raw inputs: GT catalog descriptions, OSCAR requisite tables, GT Scheduler sections.

Everything is cached under ``data/raw`` so extraction runs are reproducible and we only hit
GT servers once per course. The output of ``build_documents`` is the "catalog page" text each
LLM (and the RAG baseline) receives.
"""
from __future__ import annotations

import html
import json
import re
import time
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable, Optional

from .prereq import normalize_code

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "raw"

USER_AGENT = "BuzzPlan-course-research/0.1 (CS 6220 class project)"
GT_SCHEDULER_URL = "https://gt-scheduler.github.io/crawler-v2/{term}.json"
CATALOG_SUBJECT_URL = "https://catalog.gatech.edu/coursesaz/{subject}/"
OSCAR_URL = "https://registration.banner.gatech.edu/StudentRegistrationSsb/ssb/courseSearchResults/{endpoint}"
OSCAR_ENDPOINTS = {"prerequisites": "getPrerequisites", "corequisites": "getCorequisites", "restrictions": "getRestrictions"}


def _get(url: str, timeout: int = 30) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def _cached(path: Path, url: str, refresh: bool = False, delay: float = 0.0) -> str:
    if path.exists() and not refresh:
        return path.read_text()
    path.parent.mkdir(parents=True, exist_ok=True)
    if delay:
        time.sleep(delay)
    text = _get(url)
    path.write_text(text)
    return text


# --------------------------------------------------------------------------- GT Scheduler

def load_gt_scheduler(term: str = "202702", refresh: bool = False) -> dict:
    path = RAW / f"gt_scheduler_{term}.json"
    return json.loads(_cached(path, GT_SCHEDULER_URL.format(term=term), refresh))


# --------------------------------------------------------------------------- GT catalog

def load_catalog_subject(subject: str, refresh: bool = False) -> dict[str, dict]:
    """Parse catalog.gatech.edu/coursesaz/<subject>/ into {code: {title, credits, description}}."""
    subject = subject.lower()
    page = _cached(RAW / "catalog" / f"{subject}.html", CATALOG_SUBJECT_URL.format(subject=subject), refresh)
    out: dict[str, dict] = {}
    for block in re.findall(r'<div class="courseblock">(.*?)</div>', page, re.S):
        title_m = re.search(r'<p class="courseblocktitle">(.*?)</p>', block, re.S)
        desc_m = re.search(r'<p class="courseblockdesc">(.*?)</p>', block, re.S)
        if not title_m:
            continue
        title = _strip_tags(title_m.group(1))
        # "CS 3510.  Design and Analysis of Algorithms.  3 Credit Hours."
        m = re.match(r"([A-Z]{2,5}\s*\d{4}[A-Z]?)\.\s+(.*?)\.\s+([\d\-\. ]+(?:to|or)?[\d\-\. ]*)\s*Credit Hours?", title)
        if not m:
            continue
        code = normalize_code(m.group(1))
        out[code] = {
            "course": code,
            "title": m.group(2).strip(),
            "credits": m.group(3).strip(),
            "description": _strip_tags(desc_m.group(1)) if desc_m else "",
            "url": CATALOG_SUBJECT_URL.format(subject=subject),
        }
    return out


def _strip_tags(s: str) -> str:
    s = re.sub(r"<br\s*/?>", " ", s)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


# --------------------------------------------------------------------------- OSCAR requisites

class _TableFlattener(HTMLParser):
    """Turn OSCAR's requisite HTML into compact text: tables become ' | '-separated rows."""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []
        self._row: Optional[list[str]] = None
        self._cell: Optional[list[str]] = None
        self._text: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._flush_text()
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._row is not None and self._cell is not None:
            self._row.append(" ".join("".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            cells = [c for c in self._row]
            if any(cells):
                self.lines.append(" | ".join(cells))
            self._row = None
        elif tag in ("h3", "p", "div", "section", "br", "span", "li"):
            self._flush_text()

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)
        elif self._row is None:
            self._text.append(data)

    def _flush_text(self):
        t = " ".join("".join(self._text).split())
        if t:
            self.lines.append(t)
        self._text = []

    def close(self):
        super().close()
        self._flush_text()


def flatten_oscar_html(page: str) -> str:
    p = _TableFlattener()
    p.feed(page)
    p.close()
    return "\n".join(p.lines)


def load_oscar_requisites(code: str, term: str = "202702", refresh: bool = False, delay: float = 0.3) -> dict[str, str]:
    subject, number = normalize_code(code).split(" ")
    out = {}
    for key, endpoint in OSCAR_ENDPOINTS.items():
        q = urllib.parse.urlencode({"term": term, "subjectCode": subject, "courseNumber": number})
        url = OSCAR_URL.format(endpoint=endpoint) + "?" + q
        page = _cached(RAW / "oscar" / term / f"{subject}{number}_{key}.html", url, refresh, delay)
        out[key] = flatten_oscar_html(page)
    return out


# --------------------------------------------------------------------------- documents

def build_documents(subjects: Iterable[str], term: str = "202702", courses: Optional[Iterable[str]] = None,
                    offered_only: bool = False, refresh: bool = False) -> list[dict]:
    """Assemble one source document per course (catalog entry + OSCAR requisites).

    ``courses`` restricts to specific codes; ``offered_only`` restricts to courses with sections
    in the GT Scheduler feed for ``term``.
    """
    wanted = {normalize_code(c) for c in courses} if courses else None
    offered = set(load_gt_scheduler(term)["courses"]) if offered_only else None
    docs = []
    for subject in subjects:
        for code, entry in sorted(load_catalog_subject(subject, refresh).items()):
            if wanted is not None and code not in wanted:
                continue
            if offered is not None and code not in offered:
                continue
            req = load_oscar_requisites(code, term, refresh)
            doc = {**entry, "term": term, **{f"{k}_text": v for k, v in req.items()}}
            doc["text"] = render_document(doc)
            docs.append(doc)
    return docs


def render_document(doc: dict) -> str:
    """The exact text given to an extractor for one course."""
    return "\n".join([
        f"=== GT Catalog entry ({doc.get('url', '')}) ===",
        f"{doc['course']}. {doc['title']}. {doc['credits']} Credit Hours.",
        doc.get("description", ""),
        "",
        f"=== OSCAR registration requirements, term {doc.get('term', '')} ===",
        doc.get("prerequisites_text") or "No prerequisite information.",
        "",
        doc.get("corequisites_text") or "No corequisite information.",
        "",
        doc.get("restrictions_text") or "No restriction information.",
    ])


def write_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for r in rows:
            f.write(json.dumps(r) + "\n")


def read_jsonl(path: Path) -> list[dict]:
    with Path(path).open() as f:
        return [json.loads(line) for line in f if line.strip()]
