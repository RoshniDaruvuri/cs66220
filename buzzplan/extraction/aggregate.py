"""Combine several extractors' outputs: majority vote and an LLM summarizer (proposal 4.1)."""
from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Iterable, Optional

from .. import prereq
from ..llm import LLMClient, Usage
from . import prompts


def load_extractions(paths: Iterable[Path]) -> dict[str, dict[str, dict]]:
    """{method: {course: row}}. Later rows for the same course win; error rows are ignored."""
    out: dict[str, dict[str, dict]] = {}
    for path in paths:
        for line in Path(path).read_text().splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            if row.get("error"):
                continue
            method = row.get("method") or Path(path).stem
            out.setdefault(method, {})[prereq.normalize_code(row["course"])] = row
    return out


def majority_vote(by_method: dict[str, dict[str, dict]], method_name: str = "majority_vote") -> list[dict]:
    """Expression-level vote on canonical form. Ties are broken by the expression that shares the most
    course leaves with the other candidates; the agreement fraction is the confidence."""
    courses = sorted({c for rows in by_method.values() for c in rows})
    out = []
    for code in courses:
        cands = {m: rows[code]["prerequisites"] for m, rows in by_method.items() if code in rows}
        keys = {m: prereq.canonical_key(e) for m, e in cands.items()}
        counts = Counter(keys.values())
        top = max(counts.values())
        tied = [k for k, n in counts.items() if n == top]
        if len(tied) > 1:
            def support(k: str) -> int:
                ls = prereq.leaves(json.loads(k))
                return sum(len(ls & prereq.leaves(e)) for e in cands.values())
            tied.sort(key=lambda k: (-support(k), k))
        winner = tied[0]
        out.append({
            "course": code,
            "method": method_name,
            "prerequisites": json.loads(winner),
            "confidence": round(top / len(cands), 3),
            "tie": len(tied) > 1,
            "votes": {m: k == winner for m, k in keys.items()},
            "n_candidates": len(cands),
        })
    return out


def summarize(client: LLMClient, by_method: dict[str, dict[str, dict]], docs: dict[str, dict],
              method_name: Optional[str] = None, log=print) -> list[dict]:
    """Ask a reviewer model to score each candidate and write the final expression.

    Candidates are anonymised as A, B, C, ... so the reviewer can't favour a model by name."""
    method_name = method_name or f"summarizer:{client.name}"
    courses = sorted({c for rows in by_method.values() for c in rows})
    out = []
    for code in courses:
        cands = [(m, rows[code]["prerequisites"]) for m, rows in sorted(by_method.items()) if code in rows]
        labels = {chr(65 + i): m for i, (m, _) in enumerate(cands)}
        if code not in docs:
            log(f"{code}: no source document, skipped")
            continue
        listing = "\n".join(f"Candidate {chr(65 + i)}: {json.dumps(e)}" for i, (_, e) in enumerate(cands))
        before = Usage()
        before.add(client.usage)
        try:
            res = client.chat_json([
                {"role": "system", "content": prompts.SUMMARIZER_SYSTEM},
                {"role": "user", "content": f"Course source text:\n<<<\n{docs[code]['text']}\n>>>\n\n{listing}"},
            ], prompts.SUMMARIZER_SCHEMA, "summary")
            row = {
                "course": code, "method": method_name,
                "prerequisites": prereq.canonicalize(res["prerequisites"]),
                "confidence": res["confidence"],
                "candidate_scores": {labels.get(s["candidate"].replace("Candidate", "").strip(), s["candidate"]):
                                     {"confidence": s["confidence"], "issues": s["issues"]} for s in res["candidate_scores"]},
                "rationale": res["rationale"],
                "error": None,
            }
        except Exception as e:
            row = {"course": code, "method": method_name, "prerequisites": None, "error": f"{type(e).__name__}: {e}"}
        row["usage"] = {
            "calls": client.usage.calls - before.calls,
            "input_tokens": client.usage.input_tokens - before.input_tokens,
            "output_tokens": client.usage.output_tokens - before.output_tokens,
            "seconds": round(client.usage.seconds - before.seconds, 3),
        }
        out.append(row)
        log(f"{code}: {row.get('error') or prereq.to_text(row['prerequisites'])}")
    return out
