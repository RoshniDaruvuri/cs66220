"""Experiment: how many catalog courses (the courses a DegreeWorks rule can list) have no section next term?

For each subject, count undergraduate courses (numbers 1000-4999) in catalog.gatech.edu's course listing and check
which have a Spring 2027 section on the Atlanta campus in the GT Scheduler feed (a scrape of OSCAR). Courses offered
only online or on another campus count as not offered, since BuzzPlan plans Atlanta schedules.

    python experiments/course_availability.py      # -> results/course_availability.{json,md}
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from buzzplan.check import Catalog  # noqa: E402
from buzzplan.sources import load_catalog_subject  # noqa: E402

SUBJECTS = ["cs", "math", "isye", "psyc", "phys", "ece", "mgt", "lmc", "econ"]
TERM = "202702"
OUT = ROOT / "results"


def main() -> None:
    cat = Catalog.load(TERM)
    rows = []
    for s in SUBJECTS:
        courses = [c for c in load_catalog_subject(s) if c.split()[1][:4].isdigit() and int(c.split()[1][:4]) < 5000]
        offered = [c for c in courses if c in cat.offerings]
        elsewhere = [c for c in courses if c in cat.elsewhere]
        rows.append({"subject": s.upper(), "courses": len(courses), "offered_atlanta": len(offered),
                     "elsewhere_only": len(elsewhere), "not_offered": len(courses) - len(offered),
                     "pct_not_offered": round(100 * (len(courses) - len(offered)) / len(courses), 1)})
    total = {k: sum(r[k] for r in rows) for k in ("courses", "offered_atlanta", "elsewhere_only", "not_offered")}
    total["pct_not_offered"] = round(100 * total["not_offered"] / total["courses"], 1)
    OUT.mkdir(exist_ok=True)
    (OUT / "course_availability.json").write_text(json.dumps({"term": TERM, "feed_updated": cat.feed_updated,
                                                              "subjects": rows, "total": total}, indent=2))
    lines = [f"Undergraduate catalog courses with no Spring 2027 Atlanta section (feed updated {cat.feed_updated}).", "",
             "| Subject | Catalog courses | Offered in Atlanta | Online/other campus only | Not offered | % not offered |",
             "|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: -r["not_offered"] / r["courses"]) + [{"subject": "All", **total}]:
        lines.append(f"| {r['subject']} | {r['courses']} | {r['offered_atlanta']} | {r['elsewhere_only']} | "
                     f"{r['not_offered']} | {int(100 * r['not_offered'] / r['courses'] + 0.5)}% |")
    (OUT / "course_availability.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
