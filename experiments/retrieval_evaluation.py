"""Does topic search find the right courses, and does it stay quiet when nothing fits?

    python experiments/retrieval_evaluation.py     # no API key needed

Compares the chatbot's old keyword search (copied below) with buzzplan/retrieval.py on the undergraduate courses in the
Spring 2027 feed. No student is involved: eligibility filtering happens later, in chat.py.

Labels: Claude (an AI) wrote the queries and chose the relevant courses by reading the catalog text BEFORE either search
was run on them. No person has checked them. The HELD_OUT queries were written by gpt-4.1-mini, which never saw the catalog or the search
code, then labelled the same way; queries on a subject already used were dropped. Set 1 exposed gaps (missing aliases,
recitations ranked too high) that were then fixed, so only its first run counts. Set 2 was first run after that. Since
then a few chat words ("add", "done") were ignored and plain "security" was mapped to computer security, after chat tests;
neither changes any score here.
Writes results/retrieval_evaluation.{json,md}.
"""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from statistics import mean, median

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from buzzplan import retrieval  # noqa: E402
from buzzplan.check import Catalog  # noqa: E402
from buzzplan.interests import TOPICS, keyword_scores  # noqa: E402

SECURITY = "CS 3235, CS 3237, CS 4117, CS 4238, CS 4239, CS 4243, CS 4262, CS 4263, CS 4271, CS 4725, ECE 4115, ECE 4117, ECE 4156, PUBP 4725"

# (kind, query, relevant courses)
QUERIES = [
    ("topic", "which courses fit machine learning?",
     "CS 4641, CS 4644, CS 3600, ECE 4252, ISYE 4600, ISYE 4601, ISYE 4602, MGT 4452, ECON 4161, ME 4710, MSE 4710, MATH 3740, CEE 3090"),
    ("topic", "classes about renewable energy", "CHEM 3700, ECE 4470, ECE 3072, CEE 4360, ECON 3300"),
    ("topic", "cybersecurity", SECURITY),
    ("topic", "quantum computing", "PHYS 4782, PHYS 4260"),
    ("topic", "video games and computer graphics", "CS 4455, LMC 4710, LMC 4725, LMC 2410, ID 4316, CS 2261"),
    ("career", "I want to be a UX designer after graduation",
     "CS 3751, PSYC 3751, CS 4470, LMC 3710, LMC 3705, ID 3320, ID 2320, ID 3052, ID 2024, ID 3042, ID 4062, ISYE 4009, ID 3824, ID 4824"),
    ("career", "I want to start my own company", "CS 2701, COE 2701, MGT 4670, MGT 4667, MGT 4072, MGT 4194, CS 4723, BC 4660"),
    ("career", "I want to work as a quant trader", "MGT 3076, MGT 3078, MGT 4067, MGT 4068"),
    ("career", "I'm hoping to become a doctor, which classes would help?",
     "BIOS 1107, BIOS 1108, BIOS 3753, BIOS 3755, BIOS 3756, BIOS 4440, BIOS 4565, BIOS 4570, BIOS 4651, BIOS 4520, BMED 3100, "
     "HTS 2080, HTS 3087, PUBP 4630, SPAN 3064, FREN 3551"),
    ("career", "I'd love a job at SpaceX designing rockets",
     "AE 4321, AE 4322, AE 4361, AE 4451, AE 4532, AE 3330, AE 1601, AE 1355, AE 2355, AE 3355, AE 4355"),
    ("career", "what should I take for law school",
     "PUBP 3610, PUBP 4609, PUBP 3000, PUBP 3016, PUBP 4640, PUBP 4630, PUBP 4652, PUBP 4823, ECON 4370, MGT 2106, BC 4803"),
    ("career", "data scientist electives",
     "ISYE 4602, ISYE 4034, CX 4240, CX 4242, CP 4060, CS 2316, MGT 4050, MGT 4655, CEE 3090, CS 4641, ISYE 4031, ISYE 4600"),
    ("slang", "any NLP classes?", "CS 4650, LING 4100, LING 2100"),
    ("slang", "HCI electives", "CS 3751, PSYC 3751, CS 4470, CS 4472, CS 4605, LMC 3710, ISYE 4009, ID 3052, ID 2320"),
    ("slang", "anything on OS stuff", "CS 3210, CS 4210, CS 2200, ECE 3058, ECE 4180"),
    ("slang", "crypto classes like bitcoin", "CS 4265, MGT 4074"),
    ("slang", "comp bio", "BMED 3211, BMED 3520, BIOS 3400, BIOS 4530, MATH 4755"),
    ("slang", "easy stats class",
     "MGT 2250, MATH 3215, MATH 3236, MATH 3670, MATH 3740, MATH 4262, ISYE 3030, ISYE 3770, CEE 3770, PSYC 2020, ECON 2250, "
     "BMED 2400, BIOS 4401, ECE 3077, PUBP 3120, MSE 3025"),
    ("paraphrase", "making computers understand human language", "CS 4650, LING 4100"),
    ("paraphrase", "teaching machines to recognize what is in a photo", "CS 4476, CS 4644, ECE 4271"),
    ("paraphrase", "how to stop hackers", SECURITY),
    ("paraphrase", "why people buy the things they buy", "MGT 4331"),
    ("paraphrase", "budgeting my paycheck and saving for retirement", "GT 4100"),
    ("paraphrase", "how the brain stores what we learn",
     "NEUR 4300, NEUR 3001, PSYC 4090, PSYC 3012, PSYC 4011, CS 3790, PHIL 3790, PSYC 3790, PSYC 1101"),
    ("paraphrase", "making my own songs on a laptop", "MUSI 4458, MUSI 2015, MUSI 4630, MUSI 2526"),
    ("nothing", "underwater basket weaving", ""),
    ("nothing", "veterinary care for horses", ""),
    ("nothing", "culinary school pastry baking", ""),
    ("nothing", "which professor gives the easiest A?", ""),
]

HELD_OUT: list[tuple[str, str, str]] = [
    ("topic", "Looking for classes in cognitive psychology this semester.", "PSYC 3012, PSYC 4011, PSYC 4090, PSYC 3790, CS 3790, PHIL 3790"),
    ("topic", "Can you find me quantum mechanics courses available?",
     "PHYS 3143, PHYS 4143, PHYS 2304, PHYS 4782, PHYS 4260, CHEM 3412, MSE 3015"),
    ("topic", "Where can I find courses on financial accounting?",
     "ACCT 2101, ACCT 2102, MGT 3000, MGT 4026, MGT 4029, MGT 4041, MGT 4043, MGT 4045, MGT 4910"),
    ("career", "Help me find courses relevant for a mechanical engineer.",
     "ME 1670, ME 2016, ME 2110, ME 2202, ME 3017, ME 3057, ME 3058, ME 3180, ME 3210, ME 3322, ME 3340, ME 3345, ME 4012, ME 4014, "
     "ME 4042, ME 4182, ME 4189, ME 4214, ME 4215, ME 4315, ME 4405, ME 4451, ME 4452"),
    ("career", "I'm aiming to be a marketing analyst, which courses are recommended?",
     "MGT 3300, MGT 3310, MGT 3313, MGT 4050, MGT 4304, MGT 4309, MGT 4311, MGT 4312, MGT 4331, MGT 4345, MGT 4367"),
    ("slang", "Show me the cheapest compsci classes this quarter.",
     "CS 1100, CS 1301, CS 1315, CS 1331, CS 1332, CS 1371, CS 2050, CS 2110, CS 2200, CS 2316, CS 2340, CS 2740"),
    ("slang", "Find me some bio classes about cells.", "BIOS 3450, BIOS 1107, BIOS 1107L, BMED 3600, BMED 3610, PHYS 4301, NEUR 3001"),
    ("slang", "Looking for econ 101 or similar intro classes.", "ECON 2105, ECON 2106, ECON 2101, ECON 2030, ECON 2050"),
    ("paraphrase", "I want to learn about how computers think and solve problems.",
     "CS 3600, CS 4635, CS 4641, CS 4644, CS 4649, CS 3790, PHIL 3790, PSYC 3790, HTS 2087"),
    ("paraphrase", "Courses about the study of living things at the microscopic level.",
     "BIOS 3380, BIOS 3381, BIOS 3450, BIOS 4410, BIOS 4418, BIOS 4607, BMED 3600, PHYS 4301"),
    ("paraphrase", "Looking for classes that teach how to design and build bridges or machines.",
     "CEE 3051, CEE 3055, CEE 4510, CEE 4530, ARCH 4015, ME 2110, ME 3180, ME 3210, ME 4182"),
    ("paraphrase", "I want to study about how people behave and interact socially.",
     "PSYC 2210, PSYC 1101, SOC 1101, HTS 3102, HTS 3017, HTS 3026, MGT 3101"),
    ("nothing", "Can you find courses in magical wizardry?", ""),
    ("nothing", "Are there any bachelor's classes in medieval alchemy?", ""),
    ("nothing", "Do you have undergraduate courses on astrology?", ""),
    ("nothing", "Looking for courses on how to be a professional gamer.", ""),
]

HELD_OUT_2: list[tuple[str, str, str]] = [
    ("topic", "environmental chemistry courses?", "CEE 2803, CEE 2300, CEE 3340, CEE 4310, EAS 4300, EAS 4420, EAS 4602"),
    ("topic", "classes on cryptography offered?", "CS 4262, CS 4265, ECE 4156, MATH 4150"),
    ("topic", "biology of marine life classes?", "BIOS 4417, EAS 4300"),
    ("topic", "quantum field theory lectures available?", "PHYS 4263, PHYS 3143, PHYS 4143"),
    ("career", "what courses to take if I want to become a civil engineer?",
     "CEE 1070, CEE 1090, CEE 2090, CEE 2300, CEE 3010, CEE 3020, CEE 3040, CEE 3051, CEE 3055, CEE 3400, CEE 4090, CEE 4100, CEE 4120, "
     "CEE 4140, CEE 4150, CEE 4180, CEE 4200, CEE 4225, CEE 4510, CEE 4530, CEE 4600"),
    ("career", "I want to work in urban planning, which courses can help?",
     "CP 2020, CP 2030, CP 2233, CP 4030, CP 4060, HTS 3011, HTS 3012, ARCH 4151, ARCH 4447, BC 4270, CEE 4600"),
    ("career", "planning to be a digital artist, which courses should I pick?",
     "LMC 2700, LMC 2720, LMC 2730, LMC 3402, AECT 1000, AECT 1500, AECT 3000, ID 2102, ID 2401, ID 4316, ARCH 4410"),
    ("slang", "looking for bio (biology) electives.",
     "BIOS 1107, BIOS 1108, BIOS 1208, BIOS 1220, BIOS 2300, BIOS 2600, BIOS 3380, BIOS 3400, BIOS 3450, BIOS 3600, BIOS 3753, BIOS 3755, "
     "BIOS 4410, BIOS 4417, BIOS 4418, BIOS 4440, BIOS 4520, BIOS 4530, BIOS 4565, BIOS 4570, BIOS 4607, BIOS 4651, MATH 4755"),
    ("slang", "got any courses in comp lit (comparative literature)?",
     "LMC 2000, LMC 3202, LMC 3204, LMC 3210, LMC 3212, LMC 3226, LMC 3228, LMC 3316, LMC 3512, LMC 3514, RUSS 3222, RUSS 4320, KOR 4002"),
    ("paraphrase", "looking for classes on the study of human behavior and mind.",
     "PSYC 1101, PSYC 2103, PSYC 2210, PSYC 2230, PSYC 2240, PSYC 3012, PSYC 3790, PSYC 4011, PSYC 4090, NEUR 3003, CS 3790, PHIL 3790"),
    ("nothing", "are there courses on vampire studies?", ""),
    ("nothing", "can I find any classes about time travel?", ""),
    ("nothing", "are there undergraduate courses on alien languages?", ""),
]


# --------------------------------------------------------------------------- the old search, as it was in chat.py

_SHORT = {"ml": "Machine learning", "ai": "Artificial intelligence", "nlp": "Natural language", "hci": "HCI & design",
          "cybersecurity": "Security & privacy", "security": "Security & privacy", "systems": "Systems & networking",
          "robotics": "Robotics", "databases": "Data & databases", "theory": "Theory & algorithms", "games": "Graphics & games"}
_CHATTER = set("class classes course courses schedule semester plan take taking should which what when does with that this "
               "have want need give best good help morning afternoon evening friday monday tuesday wednesday thursday swap "
               "move change drop remove replace later earlier before after free time times credit credits student students "
               "why recommend recommended suggest background strongest elective electives spring would could there they".split())


def old_search(catalog: Catalog, pool: list[str], text: str, limit: int) -> list[str]:
    words = set(re.findall(r"[a-z][a-z\-]+", text.lower()))
    subjects = [t for t in TOPICS if t.lower() in text.lower()] + [t for w, t in _SHORT.items() if w in words]
    notes = " ".join(w for w in words if len(w) > 3 and w not in _CHATTER)
    scores, _ = keyword_scores(catalog, pool, {"goals": [], "subjects": list(dict.fromkeys(subjects)), "notes": notes})
    return sorted(scores, key=lambda c: (-scores[c], c))[:limit]


# --------------------------------------------------------------------------- measuring

def measure(search, queries: list[tuple]) -> list[dict]:
    rows = []
    for kind, query, relevant in queries:
        want = set(filter(None, relevant.split(", ")))
        start = time.perf_counter()
        got = search(query)
        row = {"kind": kind, "query": query, "results": got, "ms": (time.perf_counter() - start) * 1000, "relevant": sorted(want)}
        if want:
            row["precision@5"] = len(want & set(got[:5])) / 5
            row["recall@10"] = len(want & set(got[:10])) / len(want)
            row["mrr"] = next((1 / i for i, c in enumerate(got, 1) if c in want), 0.0)
        rows.append(row)
    return rows


def summary(rows: list[dict]) -> dict:
    answerable, shown = [r for r in rows if r["relevant"]], [(c, r) for r in rows for c in r["results"]]
    nothing = [r for r in rows if not r["relevant"]]
    out = {m: round(mean(r[m] for r in answerable), 3) for m in ("precision@5", "recall@10", "mrr")}
    out["relevant_share_of_results"] = round(sum(c in r["relevant"] for c, r in shown) / max(1, len(shown)), 3)
    out["quiet_when_nothing_fits"] = f"{sum(not r['results'] for r in nothing)} of {len(nothing)}"
    out["median_ms"] = round(median(r["ms"] for r in rows), 2)
    return out


def ceiling(queries: list[tuple]) -> float:
    """Best possible precision@5: some queries have fewer than 5 relevant courses."""
    return mean(min(5, len(q[2].split(", "))) / 5 for q in queries if q[2])


def check_labels(catalog: Catalog) -> None:
    unknown = {c for q in QUERIES + HELD_OUT + HELD_OUT_2 for c in filter(None, q[2].split(", "))} - set(catalog.offerings)
    if unknown:
        raise SystemExit(f"Labels name courses that aren't in the feed: {sorted(unknown)}")


# The first run on held-out set 1, before the fixes it prompted. It can't be reproduced with the current code.
FIRST_RUN_SET_1 = {"precision@5": 0.367, "recall@10": 0.377, "mrr": 0.476, "relevant_share_of_results": 0.521, "quiet_when_nothing_fits": "4 of 4"}
METRICS = {"precision@5": "Precision@5", "recall@10": "Recall@10", "mrr": "MRR", "relevant_share_of_results": "Relevant share of all results",
           "quiet_when_nothing_fits": "Returned nothing when nothing fits", "median_ms": "Median time (ms)"}


def table(columns: dict[str, dict]) -> list[str]:
    lines = ["| | " + " | ".join(columns) + " |", "|---|" + "---|" * len(columns)]
    return lines + [f"| {label} | " + " | ".join(str(c.get(m, "-")) for c in columns.values()) + " |" for m, label in METRICS.items()]


def main() -> None:
    catalog = Catalog.load("202702")
    check_labels(catalog)
    pool = [c for c in catalog.offerings if "1000" <= c.split(" ")[-1][:4] < "5000"]
    start = time.perf_counter()
    retriever = retrieval.Retriever(catalog)
    build_ms = (time.perf_counter() - start) * 1000

    def without_aliases(query: str) -> list[str]:
        aliases, retrieval.ALIASES = retrieval.ALIASES, {}
        try:
            return codes(retriever.search(query, k=10))
        finally:
            retrieval.ALIASES = aliases

    codes = lambda hits: [h["course"] for h in hits]
    searches = {"Old keyword search": lambda q: old_search(catalog, pool, q, 10), "BM25 without the alias table": without_aliases,
                "BM25 (shipped)": lambda q: codes(retriever.search(q, k=10))}
    sets = {"development": QUERIES, "held_out_1": HELD_OUT, "held_out_2": HELD_OUT_2}
    rows = {s: {name: measure(search, queries) for name, search in searches.items()} for s, queries in sets.items()}
    results = {s: {name: summary(r) for name, r in by.items()} for s, by in rows.items()}
    shipped = "BM25 (shipped)"
    kinds = {k: [mean(r["precision@5"] for r in rows["development"][n] + rows["held_out_2"][n] if r["kind"] == k) for n in ("Old keyword search", shipped)]
             for k in ("topic", "career", "slang", "paraphrase")}
    lines = [
        "# Course search evaluation", "",
        f"Finds courses by topic among {len(pool)} undergraduate courses in the Spring 2027 feed. The relevant courses for each query were chosen by an AI "
        "(Claude) from the catalog text before any search was run on it; no person has checked them. Scores therefore compare the searches; "
        "they are not exact quality figures.", "",
        "## New queries (held-out set 2)", "",
        f"{len(HELD_OUT_2)} queries written by gpt-4.1-mini, first run after the search was tuned. Small later fixes left these scores unchanged. "
        f"**This is the fairest estimate.** "
        f"Best possible precision@5: {ceiling(HELD_OUT_2):.2f}, because some queries have fewer than 5 relevant courses.", "", *table(results["held_out_2"]), "",
        "## Development queries", "",
        f"{len(QUERIES)} queries used while building the search and its alias table, so these scores are optimistic. "
        f"Best possible precision@5: {ceiling(QUERIES):.2f}.", "", *table(results["development"]), "",
        "## Held-out set 1", "",
        f"{len(HELD_OUT)} more queries from gpt-4.1-mini. The first run showed gaps, which were fixed, so the last column is no longer a fair test. "
        f"Best possible precision@5: {ceiling(HELD_OUT):.2f}.", "",
        *table({"Old keyword search": results["held_out_1"]["Old keyword search"], "BM25, first run": FIRST_RUN_SET_1, "BM25 (shipped)": results["held_out_1"][shipped]}), "",
        "## Precision@5 by kind of query (development and set 2)", "", "| Kind | Old keyword search | BM25 (shipped) |", "|---|---|---|",
        *(f"| {k} | {a:.2f} | {b:.2f} |" for k, (a, b) in kinds.items()), "",
        "## Notes", "",
        "- The alias table (\"NLP\" -> \"natural language\") matters more than BM25: without it, scores on the development queries fall below the old "
        "search, and on the new queries about half the gain is lost. A topic in everyday words that the table doesn't cover can still find nothing.",
        f"- The sets are small: one query is worth {1 / sum(bool(q[2]) for q in HELD_OUT_2):.2f} of each score in held-out set 2.",
        "- Embeddings would be the usual fix. They were not tested: the configured endpoint has no `text-embedding-3-small` deployment "
        "(one test call returned 404).",
        f"- Building the index takes about {build_ms:.0f} ms, once per server start. Searching needs no network or API key.", ""]
    for s, title in (("held_out_2", "Held-out set 2"), ("development", "Development")):
        lines += [f"## Weakest results: {title.lower()}", ""]
        weak = sorted((r for r in rows[s][shipped] if r["relevant"]), key=lambda r: (r["precision@5"] / min(1, len(r["relevant"]) / 5), r["recall@10"]))[:4]
        lines += [f"- \"{r['query']}\": top results {', '.join(r['results'][:3]) or 'none'}; expected e.g. {', '.join(r['relevant'][:3])}" for r in weak] + [""]
    text = "\n".join(lines)
    print(text)
    out = ROOT / "results" / "retrieval_evaluation"
    out.with_suffix(".json").write_text(json.dumps({"summary": {**results, "held_out_1_first_run": FIRST_RUN_SET_1}, "rows": rows}, indent=1) + "\n")
    out.with_suffix(".md").write_text(text)


if __name__ == "__main__":
    main()
