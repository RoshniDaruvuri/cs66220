"""Small, deterministic planning helpers. These are advisory, not a degree audit."""
from __future__ import annotations

from . import prereq


def graph_analysis(graph: dict, targets: list[str]) -> dict:
    """Reachable prerequisite graph, preserving AND/OR expressions and reporting gaps/cycles."""
    nodes, edges, missing, cycles = set(), set(), set(), set()
    visiting, visited = [], set()

    def visit(code):
        if code in visiting:
            cycles.add(tuple(visiting[visiting.index(code):] + [code]))
            return
        if code in visited:
            return
        visited.add(code)
        nodes.add(code)
        if code not in graph:
            missing.add(code)
            return
        visiting.append(code)
        for dep in sorted(prereq.leaves(graph[code])):
            edges.add((dep, code))
            visit(dep)
        visiting.pop()

    for target in targets:
        visit(prereq.normalize_code(target))
    return {"nodes": sorted(nodes), "edges": [{"from": a, "to": b} for a, b in sorted(edges)],
            "missing_data": sorted(missing), "cycles": [list(c) for c in sorted(cycles)],
            "expressions": {c: prereq.to_text(graph[c]) for c in sorted(nodes & graph.keys())}}


def complete_plan(graph: dict, targets: list[str], completed: list[str]) -> dict:
    """Show what is known about prerequisites for target courses without choosing OR branches."""
    done = {prereq.normalize_code(c): None for c in completed}
    result = graph_analysis(graph, targets)
    result["targets"] = [prereq.normalize_code(c) for c in targets]
    result["completed"] = sorted(done)
    result["courses"] = []
    for code in result["nodes"]:
        if code in done:
            status, missing = "completed", []
        elif code not in graph:
            status, missing = "unknown", []
        else:
            checked = prereq.evaluate(graph[code], done)
            status, missing = ("eligible" if checked["status"] == "met" else checked["status"]), checked["missing"]
        result["courses"].append({"course": code, "status": status, "missing": missing})
    return result


def match_requirements(rules: dict, completed: list[str], planned: list[str] = ()) -> dict:
    """Match named course groups. A course counts at most once within each group."""
    done = {prereq.normalize_code(c) for c in completed}
    plan = {prereq.normalize_code(c) for c in planned} - done
    groups = []
    for group in rules["groups"]:
        choices = {prereq.normalize_code(c) for c in group["courses"]}
        required = group["count"]
        if not isinstance(required, int) or isinstance(required, bool) or required < 1 or required > len(choices):
            raise ValueError("Invalid requirement count")
        met = sorted(done & choices)
        upcoming = sorted(plan & choices)
        groups.append({"name": group["name"], "required": required, "completed": met,
                       "planned": upcoming, "remaining": max(0, required - len(met) - len(upcoming)),
                       "options": sorted(choices - done - plan)})
    return {"name": rules["name"], "groups": groups, "source": rules.get("source"),
            "note": "Group matching only; shared credit, grades, catalog year, and degree completion need an official audit."}
