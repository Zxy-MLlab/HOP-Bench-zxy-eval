"""Read-only structural check for HOP-Bench workflow.json files. Python 3.8+."""

import argparse
import json
from collections import deque
from pathlib import Path


def unique_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"Duplicate JSON key {key!r}")
        out[key] = value
    return out


def check(path):
    """Do not import or execute any code from the task under inspection."""
    if path.is_dir():
        path = path / "tests" / "workflow.json"
    result = {"file": str(path), "errors": []}
    errors = result["errors"]
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
    except (OSError, ValueError, RecursionError) as error:
        errors.append(str(error))
        return result
    if not isinstance(obj, dict) or not all(isinstance(obj.get(k), list) for k in ("nodes", "edges")):
        errors.append("Unsupported schema. Expected nodes and edges arrays.")
        return result

    nodes, edges = obj["nodes"], obj["edges"]
    result.update(nodes=len(nodes), edges=len(edges))
    if not nodes:
        errors.append("No nodes")
    children = {}
    for i, item in enumerate(nodes):
        name = item.get("id") if isinstance(item, dict) else item
        if not isinstance(name, str) or not name.strip():
            errors.append(f"Invalid or unsupported node at nodes[{i}]")
        elif name in children:
            errors.append(f"Duplicate node {name!r}")
        else:
            children[name] = set()

    degree = dict.fromkeys(children, 0)
    for i, edge in enumerate(edges):
        if isinstance(edge, dict) and "from" in edge and "to" in edge:
            edge = [edge["from"], edge["to"]]
        if not isinstance(edge, list) or len(edge) != 2 or not all(isinstance(k, str) for k in edge):
            errors.append(f"Invalid or unsupported edge at edges[{i}]")
            continue
        a, b = edge
        if a not in children or b not in children:
            errors.append(f"Missing endpoint at edges[{i}] {edge!r}")
        elif a == b:
            errors.append(f"Self-loop at edges[{i}] {a!r}")
        elif b in children[a]:
            errors.append(f"Duplicate edge {edge!r}")
        else:
            children[a].add(b)
            degree[b] += 1

    # A standalone required action may legitimately have no dependencies.
    roots = deque(node for node in degree if degree[node] == 0)
    result["isolated"] = [node for node in roots if not children[node]]
    visited = 0
    while roots:
        a = roots.popleft()
        visited += 1
        for b in children[a]:
            degree[b] -= 1
            if degree[b] == 0:
                roots.append(b)
    if visited != len(children):
        errors.append("Cycle detected among declared dependencies. Check branch applicability.")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+", help="Task directories or workflow JSON files")
    args = parser.parse_args()
    failed = False
    for path in args.paths:
        record = check(path)
        failed |= bool(record["errors"])
        print(json.dumps(record, ensure_ascii=False))
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
