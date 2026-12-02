"""Run the 3-step extraction prompt sequence for one model over a set of course documents.

Output: one JSONL row per course in ``data/extractions/<method>.jsonl``:

    {"course": "CS 3510", "method": "gpt-4.1-mini", "prompt_version": "v1",
     "prerequisites": <expression or null>, "corequisites": [...], "restrictions": [...],
     "title": ..., "credit_hours": ..., "description": ...,
     "followup": {"questions": [...], "answers": [...]} | null,
     "usage": {"calls", "input_tokens", "output_tokens", "seconds"}, "error": null}

Any other extractor (another provider, the RAG baseline, the multimodal variant) only needs to
write ``course``, ``method`` and ``prerequisites`` in this format to be evaluated and aggregated.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable, Optional

from .. import prereq
from ..llm import LLMClient, Usage
from . import prompts


def extract_course(client: LLMClient, doc: dict, always_followup: bool = False) -> dict:
    before = Usage()
    before.add(client.usage)
    messages = [
        {"role": "system", "content": prompts.SYSTEM},
        {"role": "user", "content": prompts.step1_prompt(doc["text"])},
    ]
    step1 = client.chat_json(messages, prompts.STEP1_SCHEMA, "course_info")
    messages += [{"role": "assistant", "content": json.dumps(step1)}, {"role": "user", "content": prompts.STEP2_PROMPT}]
    step2 = client.chat_json(messages, prompts.STEP2_SCHEMA, "prerequisites")

    after_step2 = Usage(calls=client.usage.calls - before.calls, input_tokens=client.usage.input_tokens - before.input_tokens,
                        output_tokens=client.usage.output_tokens - before.output_tokens,
                        seconds=client.usage.seconds - before.seconds)  # cost of the no-follow-up ablation
    final_prereqs, coreqs, followup = step2["prerequisites"], step2["corequisites"], None
    questions = prompts.followup_questions(doc["text"], step2)
    if always_followup and not questions:
        questions = ["Double-check your expression against the source text row by row. Is anything missing or misgrouped?"]
    if questions:
        messages += [{"role": "assistant", "content": json.dumps(step2)}, {"role": "user", "content": prompts.step3_prompt(questions)}]
        step3 = client.chat_json(messages, prompts.STEP3_SCHEMA, "followup")
        final_prereqs, coreqs = step3["prerequisites"], step3["corequisites"]
        followup = {"questions": questions, "answers": step3["answers"],
                    "changed": prereq.canonical_key(step2["prerequisites"]) != prereq.canonical_key(step3["prerequisites"])}

    used = Usage(
        calls=client.usage.calls - before.calls,
        input_tokens=client.usage.input_tokens - before.input_tokens,
        output_tokens=client.usage.output_tokens - before.output_tokens,
        seconds=client.usage.seconds - before.seconds,
    )
    return {
        "course": prereq.normalize_code(doc["course"]),
        "method": client.name,
        "prompt_version": prompts.PROMPT_VERSION,
        "title": step1["title"],
        "credit_hours": step1["credit_hours"],
        "description": step1["description"],
        "extracted_course": prereq.normalize_code(step1["course"]),
        "prerequisites": prereq.canonicalize(final_prereqs),
        "step2_prerequisites": prereq.canonicalize(step2["prerequisites"]),
        "corequisites": [prereq.normalize_code(c) for c in coreqs],
        "restrictions": step2["restrictions"],
        "ambiguities": step2["ambiguities"],
        "followup": followup,
        "usage": used.as_dict(),
        "usage_step2": after_step2.as_dict(),
        "error": None,
    }


def run(client: LLMClient, docs: Iterable[dict], out_path: Path, method: Optional[str] = None,
        always_followup: bool = False, resume: bool = True, log=print) -> list[dict]:
    """Extract every document, appending to ``out_path``. Already-extracted courses are skipped when ``resume``."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    done: dict[str, dict] = {}
    if resume and out_path.exists():
        for line in out_path.read_text().splitlines():
            if line.strip():
                row = json.loads(line)
                if not row.get("error"):
                    done[row["course"]] = row
    rows = list(done.values())
    with out_path.open("a" if resume else "w") as f:
        for doc in docs:
            code = prereq.normalize_code(doc["course"])
            if code in done:
                continue
            try:
                row = extract_course(client, doc, always_followup)
            except Exception as e:  # keep going; failed rows are retried on the next resume
                row = {"course": code, "method": client.name, "prompt_version": prompts.PROMPT_VERSION,
                       "prerequisites": None, "error": f"{type(e).__name__}: {e}"}
            if method:
                row["method"] = method
            f.write(json.dumps(row) + "\n")
            f.flush()
            rows.append(row)
            log(f"{code}: {'ERROR ' + row['error'] if row.get('error') else prereq.to_text(row['prerequisites'])}")
    return rows
