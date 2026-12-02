"""Experiment: how accurately does each method turn OSCAR/catalog text into prerequisite expressions?

Courses: every undergraduate CS course offered on the Atlanta campus in Spring 2027 (data/reference/cs_undergrad_202702.txt).
Answer key: OSCAR's official prerequisite tables, parsed by `python -m buzzplan oscar-reference`
            (data/reference/prereqs_cs_undergrad.jsonl).
Methods:
  * GT Scheduler feed        - structured scrape of the same OSCAR tables, no LLM (ceiling for structured input)
  * gpt-4.1-mini, 2 steps    - steps 1-2 of the pipeline, no follow-up (taken from the conditional run's step-2 answer)
  * gpt-4.1-mini, 3 steps    - follow-up only when step 2 flags ambiguity (BuzzPlan's default)
  * gpt-4.1-mini, always 3   - follow-up on every course

Run after the two extraction runs (see README) finish:
    python experiments/prereq_extraction.py
Writes results/prereq_extraction.json and results/prereq_extraction.md.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from buzzplan import prereq  # noqa: E402
from buzzplan.evaluate import gt_scheduler_as_method, load_reference, score_method  # noqa: E402
from buzzplan.sources import read_jsonl  # noqa: E402

REF = ROOT / "data/reference/prereqs_cs_undergrad.jsonl"
RUNS = ROOT / "data/extractions/cs_undergrad"
OUT = ROOT / "results"
PRICE = (0.40, 1.60)  # gpt-4.1-mini, USD per 1M input / output tokens


def complexity(expr) -> str:
    expr = prereq.canonicalize(expr)
    if expr is None:
        return "none"
    if expr["type"] == "course":
        return "single course"
    if all(c["type"] == "course" for c in expr["children"]):
        return "flat AND / OR"
    return "nested AND+OR"


def load_run(path: Path, step2: bool = False) -> dict[str, dict]:
    rows = {}
    for r in read_jsonl(path):
        if r.get("error"):
            continue
        if step2:
            r = {**r, "prerequisites": r["step2_prerequisites"], "usage": r["usage_step2"]}
        rows[prereq.normalize_code(r["course"])] = r
    return rows


def main() -> None:
    ref = load_reference(REF)
    cond, always = RUNS / "gpt-4.1-mini_conditional.jsonl", RUNS / "gpt-4.1-mini_always.jsonl"
    methods = {
        "GT Scheduler feed (no LLM)": ({r["course"]: r for r in gt_scheduler_as_method(ref)}, None),
        "gpt-4.1-mini, 2 steps (no follow-up)": (load_run(cond, step2=True), PRICE),
        "gpt-4.1-mini, 3 steps (follow-up when flagged)": (load_run(cond), PRICE),
        "gpt-4.1-mini, 3 steps (always follow-up)": (load_run(always), PRICE),
    }
    buckets = {}
    for c, r in ref.items():
        buckets.setdefault(complexity(r["prerequisites"]), []).append(c)

    results = {}
    for name, (rows, price) in methods.items():
        s = score_method(rows, ref, price)
        n = max(s["n_covered"], 1)
        s["cost_per_course_usd"] = round(s["total_cost_usd"] / n, 5) if s["total_cost_usd"] is not None else 0.0
        s["exact_by_complexity"] = {
            b: round(sum(c in rows and prereq.canonical_key(rows[c]["prerequisites"]) == prereq.canonical_key(ref[c]["prerequisites"])
                         for c in cs) / len(cs), 4) for b, cs in buckets.items()}
        followups = [r for r in rows.values() if r.get("followup")]
        s["followup_rate"] = round(len(followups) / n, 4) if price else None
        s["followup_changed"] = sum(bool(r["followup"].get("changed")) for r in followups) if price else None
        s["errors"] = len(ref) - s["n_covered"]
        results[name] = s

    OUT.mkdir(exist_ok=True)
    meta = {"courses": len(ref), "with_prerequisites": sum(r["prerequisites"] is not None for r in ref.values()),
            "complexity_counts": {b: len(cs) for b, cs in buckets.items()}, "price_per_1m_tokens": PRICE}
    (OUT / "prereq_extraction.json").write_text(json.dumps({"meta": meta, "results": results}, indent=2))

    pct = lambda x: f"{100 * x:.1f}%"
    lines = [f"Prerequisite extraction, {meta['courses']} undergraduate CS courses offered Spring 2027 "
             f"({meta['with_prerequisites']} with prerequisites). Answer key: OSCAR prerequisite tables.", "",
             "| Method | Exact match | Course P / R | P / R incl. min grade | Multi-hop P / R | Follow-ups run (changed answer) | Calls / course | Tokens / course | Sec / course | $ / course |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for name, s in results.items():
        cp, gp, hp = s["course_prf"], s["course_grade_prf"], s["multihop_closure_prf"]
        fu = "-" if s["followup_rate"] is None else f"{pct(s['followup_rate'])} ({s['followup_changed']})"
        lines.append(f"| {name} | {pct(s['exact_match'])} | {pct(cp['precision'])} / {pct(cp['recall'])} | "
                     f"{pct(gp['precision'])} / {pct(gp['recall'])} | {pct(hp['precision'])} / {pct(hp['recall'])} | {fu} | "
                     f"{s['avg_llm_calls']:.2f} | {s['avg_tokens_in'] + s['avg_tokens_out']:.0f} | {s['avg_seconds']:.2f} | "
                     f"{s['cost_per_course_usd']:.4f} |")
    lines += ["", "Exact match by prerequisite structure (number of courses):", "",
              "| Method | " + " | ".join(f"{b} ({len(buckets[b])})" for b in sorted(buckets)) + " |",
              "|---|" + "---|" * len(buckets)]
    for name, s in results.items():
        lines.append(f"| {name} | " + " | ".join(pct(s["exact_by_complexity"][b]) for b in sorted(buckets)) + " |")
    lines += ["", "Mismatches (gpt-4.1-mini, 3 steps when flagged):"]
    for m in results["gpt-4.1-mini, 3 steps (follow-up when flagged)"]["mismatches"]:
        lines.append(f"- {m['course']}: predicted `{m['predicted']}`; OSCAR `{m['reference']}`")
    (OUT / "prereq_extraction.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
