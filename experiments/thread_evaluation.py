"""Do thread recommendations match what an advisor would say, and do course overviews stay within the catalog?

    python experiments/thread_evaluation.py          # keyword mode and the LLM (up to 22 calls; uses your API key)
    python experiments/thread_evaluation.py --rules  # keyword mode only, no key needed
    python experiments/thread_evaluation.py --replay # re-check the saved LLM answers with the current code, no calls

Part 1: 12 made-up goals. Claude wrote them and the expected threads before either mode was run on them. "First choice"
means the top thread is one an advisor would name first; "in top 3" means one of those threads is among the top three.
Part 2: overviews of 10 courses, picked before seeing any output, and what the grounding check removed from them.
Writes results/thread_evaluation.{json,md}.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from math import comb
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from buzzplan.check import Catalog  # noqa: E402
from buzzplan.overview import course_overview  # noqa: E402
from buzzplan.threads import load_threads, recommend_threads  # noqa: E402

# (goal, threads an advisor would name first, reasonable second choices)
GOALS = [
    ("Low-level systems engineering at a company such as NVIDIA", ["systems-architecture"], ["embedded-devices"]),
    ("I want to build machine learning models at an AI research lab", ["artificial-intelligence"], ["theory"]),
    ("Penetration tester who finds and fixes vulnerabilities in company networks", ["cybersecurity-privacy"],
     ["systems-architecture", "information-internetworks"]),
    ("Make video games and animated films", ["media"], ["artificial-intelligence"]),
    ("UX researcher who studies how people use apps and makes them easier to use", ["people"], ["media"]),
    ("Work on robots and self-driving cars", ["artificial-intelligence", "embedded-devices"], []),
    ("Run the large databases and data pipelines behind web services", ["information-internetworks"], ["systems-architecture"]),
    ("Do a PhD in theoretical computer science and prove things about algorithms", ["theory"], []),
    ("Model weather and climate on supercomputers", ["modeling-simulation"], ["systems-architecture"]),
    ("Write firmware for wearables and smart-home gadgets", ["embedded-devices"], ["systems-architecture"]),
    ("Design compilers and programming languages", ["systems-architecture"], ["theory"]),
    ("Create health apps that older patients can actually use and trust", ["people"], ["cybersecurity-privacy", "media"]),
]
COURSES = ["CS 1332", "CS 2110", "CS 3220", "CS 3630", "CS 4400", "CS 4460", "CS 4590", "CS 4650", "ECE 4180", "PSYC 2012"]


class Recorder:
    """Keeps each raw LLM answer, so later code changes can be re-checked without new calls."""

    def __init__(self, client, saved=None):
        self.client, self.name, self.saved, self.answers = client, client.name if client else "", list(saved or []), []

    def chat_json(self, messages, schema, schema_name):
        answer = self.saved.pop(0) if self.saved else self.client.chat_json(messages, schema, schema_name)
        self.answers.append(answer)
        return json.loads(json.dumps(answer))


def score_goals(catalog: Catalog, client) -> dict:
    rows = []
    for goal, first, second in GOALS:
        r = recommend_threads(catalog, None, goal_text=goal, client=client)
        top = [t["id"] for t in r["threads"]]
        rows.append({"goal": goal, "expected": first, "also_reasonable": second, "top3": top,
                     "pair": r["suggested_pair"]["threads"], "first_choice": top[0] in first, "in_top3": bool(set(top) & set(first)),
                     "top1_reasonable": top[0] in first + second, "rejected": r["rejected"], "llm_error": r.get("llm_error"),
                     "advice": [{"thread": t["id"], "why": t["why"],
                                 "courses": [{k: c[k] for k in ("course", "concept", "why")} for c in t["courses"]]} for t in r["threads"]]})
    return {"rows": rows, **{k: sum(r[k] for r in rows) for k in ("first_choice", "in_top3", "top1_reasonable")}}


def chance(n_threads: int) -> dict:
    """Expected hits from ranking threads at random."""
    return {"first_choice": sum(len(f) / n_threads for _, f, _ in GOALS),
            "in_top3": sum(1 - comb(n_threads - len(f), 3) / comb(n_threads, 3) for _, f, _ in GOALS),
            "top1_reasonable": sum(len(f + s) / n_threads for _, f, s in GOALS)}


def check_overviews(catalog: Catalog, client) -> list[dict]:
    out = []
    for code in COURSES:
        o = course_overview(catalog, code, client=client)
        llm = [s for s in o["sections"] if s["written_by"] == o["source"]]
        kept = len([x for x in o["summary"].split(". ") if x]) + sum(len(s["items"]) or len([x for x in s["text"].split(". ") if x]) for s in llm)
        out.append({"course": code, "title": o["title"], "kept": kept, "removed": o["removed"], "llm_error": o.get("llm_error"),
                    "description": o["facts"]["description"], "summary": o["summary"],
                    "sections": {s["key"]: {"text": s["text"], "items": s["items"], "written_by": s["written_by"]} for s in o["sections"]}})
    return out


def report(results: dict) -> str:
    n = len(GOALS)
    modes = [(k, v) for k, v in results["goals"].items() if v]
    lines = ["# Thread advice and course overviews", "",
             f"## {n} goals", "",
             "Claude wrote the goals and expected threads before running either mode. They are made up, and no advisor has checked them.", "",
             "| | " + " | ".join(k for k, _ in modes) + " | random order |", "|---|" + "---|" * (len(modes) + 1)]
    for key, label in (("first_choice", "Top thread is one an advisor would name first"), ("in_top3", "One of those threads is in the top 3"),
                       ("top1_reasonable", "Top thread is a first or reasonable second choice")):
        lines.append(f"| {label} | " + " | ".join(f"{v[key]} of {n}" for _, v in modes) + f" | {results['chance'][key]:.1f} of {n} |")
    for name, v in modes:
        miss = [r for r in v["rows"] if not r["first_choice"]]
        lines += ["", f"Wrong first choice, {name}:" if miss else f"{name} had no wrong first choices."]
        lines += [""] * bool(miss) + [f"- \"{r['goal']}\": expected {' or '.join(r['expected'])}, got {', '.join(r['top3'])}" for r in miss]
        rejected = [x for r in v["rows"] for x in r["rejected"]]
        if rejected:
            lines += ["", f"Code rejected {len(rejected)} item(s) from {name}:", ""] + [f"- {x['thread']}: {x['item']} ({x['reason']})" for x in rejected]
    if results["overviews"]:
        kept, removed = sum(o["kept"] for o in results["overviews"]), sum(len(o["removed"]) for o in results["overviews"])
        lines += ["", f"## Overviews of {len(COURSES)} courses", "",
                  f"The grounding check removed {removed} of {kept + removed} statements written by {results['model']}. "
                  "The check works on words, so it can miss a wrong statement that uses the right words.", "",
                  "| Course | Kept | Removed |", "|---|---|---|"]
        lines += [f"| {o['course']} {o['title']} | {o['kept']} | {len(o['removed'])} |" for o in results["overviews"]]
        if removed:
            lines += ["", "Removed:", ""] + [f"- {o['course']}, {x['section']}: \"{x['text']}\" ({x['reason']})" for o in results["overviews"] for x in o["removed"]]
    if results.get("read_by_hand"):
        lines += ["", "## Read by hand", "", *results["read_by_hand"]]
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rules", action="store_true", help="keyword mode only; print the score and write nothing")
    ap.add_argument("--replay", action="store_true", help="use the raw answers saved in the .json; needs the local overview cache")
    ap.add_argument("--report-only", action="store_true", help="rewrite the .md from the saved .json")
    args = ap.parse_args()
    path = ROOT / "results" / "thread_evaluation.json"
    if args.report_only:
        path.with_suffix(".md").write_text(report(json.loads(path.read_text())))
        return
    catalog = Catalog.load()
    results = {"goals": {"keywords (no LLM)": score_goals(catalog, None)}, "chance": chance(len(load_threads())), "overviews": []}
    if args.rules:
        print(report(results))
        return
    from buzzplan.__main__ import load_env_file
    load_env_file()
    from buzzplan.llm import OpenAIClient
    client = OpenAIClient(model=os.environ.get("BUZZPLAN_OPENAI_MODEL", "gpt-4.1-mini"), base_url=os.environ.get("OPENAI_BASE_URL"))
    old = json.loads(path.read_text()) if path.exists() else {}
    recorder = Recorder(client, old["goal_answers"] if args.replay else None)
    results["model"] = client.name
    results["goals"][client.name] = score_goals(catalog, recorder)
    results["goal_answers"] = recorder.answers
    results["overviews"] = check_overviews(catalog, client)  # cached on disk by the app itself
    results["usage"] = old["usage"] if args.replay else client.usage.as_dict()
    results["read_by_hand"] = old.get("read_by_hand", []) if args.replay else []
    path.write_text(json.dumps(results, indent=1) + "\n")
    path.with_suffix(".md").write_text(report(results))
    print(report(results))
    print(results["usage"])


if __name__ == "__main__":
    main()
