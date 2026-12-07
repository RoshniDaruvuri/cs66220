"""Command line: ``python -m buzzplan <command> --help``.

Typical pipeline (see README):
  fetch -> oscar-reference or bootstrap-reference (then hand-check) -> extract (per model) -> vote / summarize -> evaluate
and for the app:
  check  (one plan in the terminal)   audit  (parse a DegreeWorks audit)   serve  (frontend + /api)
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

from .sources import DATA, read_jsonl, write_jsonl

DOCS_DIR = DATA / "documents"
EXTRACTIONS = DATA / "extractions"
REFERENCE = DATA / "reference" / "prereqs.jsonl"


def _safe(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", name)


def _docs_path(term: str) -> Path:
    return DOCS_DIR / f"{term}.jsonl"


def _client(args):
    from .llm import OpenAIClient
    return OpenAIClient(model=args.model, base_url=args.base_url)


def load_env_file(path: Path = Path(__file__).resolve().parent.parent / ".env") -> None:
    """Read KEY=VALUE lines from the project's .env (git-ignored) without overriding the real environment."""
    if not path.is_file():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


def _add_llm_args(p: argparse.ArgumentParser) -> None:
    from .llm import DEFAULT_MODEL
    model = os.environ.get("BUZZPLAN_OPENAI_MODEL", DEFAULT_MODEL)
    p.add_argument("--model", default=model, help=f"model or Azure deployment name (default {model}; env BUZZPLAN_OPENAI_MODEL)")
    p.add_argument("--base-url", default=os.environ.get("OPENAI_BASE_URL"),
                   help="OpenAI-compatible endpoint, e.g. https://<resource>.services.ai.azure.com/openai/v1 (env OPENAI_BASE_URL)")


def _prices(specs: list[str]) -> dict[str, tuple[float, float]]:
    out = {}
    for s in specs or []:
        method, _, nums = s.rpartition("=")
        i, _, o = nums.partition(",")
        if not method or not o:
            raise SystemExit(f"--price must look like METHOD=IN,OUT (USD per million tokens), got {s!r}")
        out[method] = (float(i), float(o))
    return out


# --------------------------------------------------------------------------- commands

def cmd_fetch(args) -> None:
    from .sources import build_documents
    docs = build_documents(args.subjects, args.term, args.courses or None, args.offered_only, args.refresh)
    if args.limit:
        docs = docs[: args.limit]
    out = Path(args.out or _docs_path(args.term))
    write_jsonl(out, docs)
    print(f"{len(docs)} documents -> {out}")


def _load_docs(args) -> list[dict]:
    path = Path(args.docs or _docs_path(args.term))
    if not path.exists():
        raise SystemExit(f"{path} not found. Run `python -m buzzplan fetch` first.")
    docs = read_jsonl(path)
    if getattr(args, "courses", None):
        from .prereq import normalize_code
        wanted = {normalize_code(c) for c in args.courses}
        docs = [d for d in docs if d["course"] in wanted]
    if getattr(args, "limit", None):
        docs = docs[: args.limit]
    return docs


def cmd_extract(args) -> None:
    from .extraction.extract import run
    docs = _load_docs(args)
    client = _client(args)
    method = args.method or client.name
    out = Path(args.out or EXTRACTIONS / f"{_safe(method)}.jsonl")
    run(client, docs, out, method=method, always_followup=args.always_followup, resume=not args.restart)
    print(f"-> {out}  usage: {client.usage.as_dict()}")


def cmd_vote(args) -> None:
    from .extraction.aggregate import load_extractions, majority_vote
    by_method = load_extractions(args.files)
    rows = majority_vote(by_method, args.name)
    out = Path(args.out or EXTRACTIONS / f"{_safe(args.name)}.jsonl")
    write_jsonl(out, rows)
    ties = sum(r["tie"] for r in rows)
    print(f"{len(rows)} courses from {len(by_method)} methods ({ties} ties) -> {out}")


def cmd_summarize(args) -> None:
    from .extraction.aggregate import load_extractions, summarize
    by_method = load_extractions(args.files)
    docs = {d["course"]: d for d in _load_docs(args)}
    client = _client(args)
    name = args.name or f"summarizer:{client.name}"
    rows = summarize(client, by_method, docs, name)
    out = Path(args.out or EXTRACTIONS / f"{_safe(name)}.jsonl")
    write_jsonl(out, rows)
    print(f"{len(rows)} courses -> {out}  usage: {client.usage.as_dict()}")


def cmd_gt_baseline(args) -> None:
    from .evaluate import gt_scheduler_as_method
    courses = [d["course"] for d in _load_docs(args)]
    rows = gt_scheduler_as_method(courses, args.term)
    out = Path(args.out or EXTRACTIONS / "gt_scheduler.jsonl")
    write_jsonl(out, rows)
    print(f"{len(rows)} courses -> {out}")


def cmd_bootstrap(args) -> None:
    from .evaluate import bootstrap_reference
    courses = args.courses or [d["course"] for d in _load_docs(args)]
    n = bootstrap_reference(courses, Path(args.out), args.term)
    print(f"{n} rows -> {args.out}. Hand-check each against OSCAR and set \"verified\": true.")


def cmd_oscar_reference(args) -> None:
    from .evaluate import oscar_reference
    courses = args.courses or [d["course"] for d in _load_docs(args)]
    st = oscar_reference(courses, Path(args.out), args.term)
    print(f"{st['courses']} rows -> {args.out}; could not parse: {st['unparsed'] or 'none'}; "
          f"differ from GT Scheduler: {st['differs_from_gt_scheduler'] or 'none'}")


def cmd_evaluate(args) -> None:
    from .evaluate import evaluate_files, format_table
    files = args.files or sorted(EXTRACTIONS.glob("*.jsonl"))
    if not files:
        raise SystemExit("No extraction files given or found in data/extractions/.")
    results = evaluate_files(files, Path(args.reference), args.verified_only, _prices(args.price))
    print(format_table(results))
    if args.show_mismatches:
        for m, r in results.items():
            for mm in r["mismatches"][: args.show_mismatches]:
                print(f"  [{m}] {mm['course']}\n      predicted: {mm['predicted']}\n      reference: {mm['reference']}")
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(results, indent=2))
        print(f"-> {args.json}")


def _catalog(args):
    from .check import Catalog
    return Catalog.load(args.term, [Path(p) for p in args.prereqs or []], args.method,
                        campus=None if args.all_campuses else "Georgia Tech-Atlanta *")


def cmd_check(args) -> None:
    from .check import check_plan, fallback_summary, parse_block, summarize
    from .llm import openai_available
    catalog = _catalog(args)
    completed = {}
    for c in args.completed or []:
        code, _, grade = c.partition("=")
        completed[code] = grade or None
    result = check_plan(catalog, args.plan, completed, args.credit_limit, [parse_block(b) for b in args.block or []],
                        in_progress=args.in_progress or [])
    if args.json:
        print(json.dumps(result, indent=2))
        return
    print(f"Verdict: {result['verdict'].upper()}   ({result['credits']:g} credits, limit {result['credit_limit']})")
    for c in result["courses"]:
        print(f"  {c['course']:<10} {c['status']:<13} prereqs: {c['prerequisites']}")
        for r in c["reasons"]:
            print(f"      ✗ {r}")
        for n in c["notes"]:
            print(f"      · {n}")
    for i in result["issues"]:
        print(f"  ✗ {i}")
    if result["schedules"]:
        print("Best schedule:")
        for s in result["schedules"][0]["sections"]:
            print(f"  {s['course']:<10} {s['section']:<4} CRN {s['crn']}  {s['type']:<22} " + ", ".join(m["text"] for m in s["meetings"]))
    for a in result["assumptions"]:
        print(f"  assumption: {a}")
    if not args.no_llm and openai_available():
        print("\n" + summarize(_client(args), result))
    else:
        print("\n" + fallback_summary(result))


def cmd_audit(args) -> None:
    from .audit import extract_text, parse_audit, planning_record
    data = Path(args.file).read_bytes()
    result = parse_audit(extract_text(data) if data.startswith(b"%PDF") else data.decode("utf-8", "replace"))
    print(json.dumps(result if args.full else planning_record(result), indent=2))


def cmd_serve(args) -> None:
    from .llm import openai_available
    from .server import App, serve
    client = _client(args) if not args.no_llm and (openai_available() or args.base_url) else None
    from .oscar import Oscar
    serve(App(_catalog(args), client, term=args.term, oscar=None if args.no_oscar else Oscar(args.term)), args.host, args.port,
          open_browser=args.open)


# --------------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m buzzplan", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--term", default="202702", help="Banner term code (default 202702 = Spring 2027)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def docs_args(p, courses=True):
        p.add_argument("--docs", help="documents JSONL (default data/documents/<term>.jsonl)")
        if courses:
            p.add_argument("--courses", nargs="*", help="restrict to these course codes")
        p.add_argument("--limit", type=int, help="only the first N documents")

    p = sub.add_parser("fetch", help="download catalog + OSCAR requisites and build source documents")
    p.add_argument("--subjects", nargs="+", default=["cs"], help="catalog subject codes, e.g. cs math")
    p.add_argument("--courses", nargs="*", help="only these course codes")
    p.add_argument("--offered-only", action="store_true", help="only courses with sections this term")
    p.add_argument("--refresh", action="store_true", help="ignore the cache under data/raw")
    p.add_argument("--limit", type=int)
    p.add_argument("--out")
    p.set_defaults(func=cmd_fetch)

    p = sub.add_parser("extract", help="run the 3-step prompt sequence with one model")
    _add_llm_args(p)
    docs_args(p)
    p.add_argument("--method", help="name stored with each row (default: model name)")
    p.add_argument("--always-followup", action="store_true", help="always run step 3, not only when triggered")
    p.add_argument("--restart", action="store_true", help="overwrite instead of resuming")
    p.add_argument("--out")
    p.set_defaults(func=cmd_extract)

    p = sub.add_parser("vote", help="majority vote across extraction files")
    p.add_argument("files", nargs="+")
    p.add_argument("--name", default="majority_vote")
    p.add_argument("--out")
    p.set_defaults(func=cmd_vote)

    p = sub.add_parser("summarize", help="reviewer model scores candidates and writes a final answer")
    p.add_argument("files", nargs="+")
    _add_llm_args(p)
    docs_args(p)
    p.add_argument("--name")
    p.add_argument("--out")
    p.set_defaults(func=cmd_summarize)

    p = sub.add_parser("gt-baseline", help="write GT Scheduler's own prerequisite trees as a method")
    docs_args(p)
    p.add_argument("--out")
    p.set_defaults(func=cmd_gt_baseline)

    p = sub.add_parser("bootstrap-reference", help="draft reference rows (verified=false) for hand-labelling")
    docs_args(p)
    p.add_argument("--out", default=str(REFERENCE))
    p.set_defaults(func=cmd_bootstrap)

    p = sub.add_parser("oscar-reference", help="reference rows parsed from OSCAR's official prerequisite tables")
    docs_args(p)
    p.add_argument("--out", default=str(REFERENCE))
    p.set_defaults(func=cmd_oscar_reference)

    p = sub.add_parser("evaluate", help="score extraction files against the reference set")
    p.add_argument("files", nargs="*", help="default: every data/extractions/*.jsonl")
    p.add_argument("--reference", default=str(REFERENCE))
    p.add_argument("--verified-only", action="store_true")
    p.add_argument("--price", action="append", metavar="METHOD=IN,OUT", help="USD per 1M input/output tokens")
    p.add_argument("--show-mismatches", type=int, default=0, metavar="N")
    p.add_argument("--json", help="also write full results here")
    p.set_defaults(func=cmd_evaluate)

    def catalog_args(p):
        p.add_argument("--prereqs", nargs="*", help="prerequisite JSONL (extraction/vote/reference); default GT Scheduler trees")
        p.add_argument("--method", help="which method to use if --prereqs files hold several")
        p.add_argument("--all-campuses", action="store_true", help="include non-Atlanta sections")
        _add_llm_args(p)
        p.add_argument("--no-llm", action="store_true", help="skip the LLM summary")

    p = sub.add_parser("check", help="Check mode for one plan")
    p.add_argument("plan", nargs="+", help='course codes, e.g. "CS 3510" CS2110')
    p.add_argument("--completed", nargs="*", help='completed courses, optionally with grade: CS1332=B "CS 2050"')
    p.add_argument("--in-progress", nargs="*", help="courses you're taking now; they count toward prerequisites")
    p.add_argument("--credit-limit", type=float, default=18)
    p.add_argument("--block", action="append", help="time you can't take class: 'F' or 'MW 0800-0930' (repeatable)")
    p.add_argument("--json", action="store_true", help="print the raw result")
    catalog_args(p)
    p.set_defaults(func=cmd_check)

    p = sub.add_parser("audit", help="parse a DegreeWorks audit (PDF or copied text) into planning data")
    p.add_argument("file", help="audit PDF, or a .txt of the copied audit page")
    p.add_argument("--full", action="store_true", help="print every parsed field, not just the planning summary")
    p.set_defaults(func=cmd_audit)

    p = sub.add_parser("serve", help="serve dist/ and the /api/check endpoint")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--no-oscar", action="store_true", help="don't confirm planned courses in live OSCAR (timetable feed only)")
    p.add_argument("--open", action="store_true", help="open the app in the default web browser once the server is up")
    catalog_args(p)
    p.set_defaults(func=cmd_serve)
    return ap


def main(argv=None) -> None:
    load_env_file()
    args = build_parser().parse_args(argv)
    args.func(args)


if __name__ == "__main__":
    main(sys.argv[1:])
