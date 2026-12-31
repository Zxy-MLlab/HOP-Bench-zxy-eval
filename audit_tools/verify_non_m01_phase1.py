#!/usr/bin/env python3
"""Unified Phase 1 Static + Self-Check Gate for all 147 non-M01 HOP-Bench tasks (fast, zero-.pyc)."""

from __future__ import annotations

import ast
import concurrent.futures
import json
import re
import subprocess
import sys
import tomllib
from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import Path

ROOT = Path("repo-dataset/harbor_tasks")
MODULES = ("m03", "m04", "m06", "m07", "m08")
HARNESS_FILES = ("codex.toml", "opencode.json", "gemini.json", "hop.yaml")


def get_tasks() -> list[Path]:
    return sorted(
        p for p in ROOT.iterdir()
        if p.is_dir() and any(p.name.startswith(m + "-") for m in MODULES)
    )


def module_of(name: str) -> str:
    return name.split("-", 1)[0]


def ast_tokens(src: str) -> list[str]:
    tree = ast.parse(src)
    return [type(node).__name__ for node in ast.walk(tree) if isinstance(node, (ast.stmt, ast.expr))]


def service_source(task_dir: Path) -> str:
    svc_dir = task_dir / "environment" / "service"
    if not svc_dir.is_dir():
        return ""
    return "\n".join(p.read_text(encoding="utf-8") for p in sorted(svc_dir.rglob("*.py")))


def check_dag(wf_path: Path) -> list[str]:
    errs: list[str] = []
    data = json.loads(wf_path.read_text(encoding="utf-8"))
    nodes = data.get("nodes") or data.get("steps") or []
    edges = data.get("edges") or data.get("dependencies") or []
    if not isinstance(nodes, list) or not nodes:
        return ["missing/empty nodes"]
    node_ids = set()
    for n in nodes:
        nid = n.get("id") if isinstance(n, dict) else str(n)
        if not nid:
            errs.append("node missing id")
        elif nid in node_ids:
            errs.append(f"duplicate node id {nid}")
        else:
            node_ids.add(nid)
    adj: dict[str, list[str]] = defaultdict(list)
    indeg: dict[str, int] = {nid: 0 for nid in node_ids}
    for e in edges:
        if isinstance(e, dict):
            u = e.get("from") or e.get("source") or e.get("src")
            v = e.get("to") or e.get("target") or e.get("dst")
        elif isinstance(e, (list, tuple)) and len(e) == 2:
            u, v = e
        else:
            errs.append(f"bad edge format: {e!r}")
            continue
        if u not in node_ids or v not in node_ids:
            errs.append(f"edge references unknown node: {u}->{v}")
            continue
        if u == v:
            errs.append(f"self-loop on {u}")
            continue
        adj[u].append(v)
        indeg[v] += 1
    q = [nid for nid, d in indeg.items() if d == 0]
    visited = 0
    while q:
        cur = q.pop()
        visited += 1
        for nxt in adj[cur]:
            indeg[nxt] -= 1
            if indeg[nxt] == 0:
                q.append(nxt)
    if visited != len(node_ids):
        errs.append("cycle detected in DAG")
    return errs


def check_module_similarity(args: tuple[str, list[tuple[str, str]]]) -> tuple[str, float, str, list[str]]:
    mod, raw_items = args
    items = []
    for name, src in raw_items:
        if not src.strip():
            continue
        toks = re.findall(r"\w+|[^\s\w]", src)
        lines = [ln.strip() for ln in src.splitlines() if ln.strip()]
        ast_t = ast_tokens(src)
        items.append((name, src, toks, lines, ast_t))

    best_r = 0.0
    best_pair = ""
    high: list[str] = []
    n = len(items)
    for i in range(n):
        n1, s1, t1, l1, a1 = items[i]
        for j in range(i + 1, n):
            n2, s2, t2, l2, a2 = items[j]
            # Fast line + token similarity (exact)
            r_line = SequenceMatcher(None, l1, l2, autojunk=False).ratio()
            sm_tok = SequenceMatcher(None, t1, t2, autojunk=False)
            r_tok = sm_tok.ratio() if sm_tok.quick_ratio() >= 0.50 else sm_tok.quick_ratio()
            # Char-level check whenever line/token similarity is elevated
            r_chr = 0.0
            if max(r_line, r_tok) >= 0.55:
                r_chr = max(
                    SequenceMatcher(None, s1, s2, autojunk=True).ratio(),
                    SequenceMatcher(None, s1, s2, autojunk=False).ratio() if max(r_line, r_tok) >= 0.72 else 0.0,
                )
            # AST statement/expr similarity (both autojunk=False and True)
            sm_af = SequenceMatcher(None, a1, a2, autojunk=False)
            if sm_af.quick_ratio() >= 0.70:
                r_ast_f = sm_af.ratio()
                r_ast_t = SequenceMatcher(None, a1, a2, autojunk=True).ratio()
            else:
                r_ast_f = sm_af.quick_ratio()
                r_ast_t = r_ast_f
            r_txt = max(r_line, r_tok, r_chr)
            r_ast = max(r_ast_f, r_ast_t)
            r_max = max(r_txt, r_ast)
            if r_max > best_r:
                best_r = r_max
                best_pair = f"{n1} vs {n2} (txt={r_txt:.3f}, ast={r_ast:.3f})"
            if r_max >= 0.85:
                high.append(f"[{mod}] {n1} vs {n2}: line={r_line:.3f} tok={r_tok:.3f} chr={r_chr:.3f} ast={r_ast_f:.3f}/{r_ast_t:.3f}")
    return mod, best_r, best_pair, high


def run_self_check(task_dir: Path) -> tuple[str, bool, str]:
    sc = task_dir / "tests" / "self_check.py"
    if not sc.exists():
        return task_dir.name, False, "MISSING self_check.py"
    try:
        proc = subprocess.run(
            [sys.executable, "-IB", str(sc)],
            capture_output=True,
            text=True,
            timeout=90,
        )
        ok = proc.returncode == 0
        msg = "" if ok else (proc.stderr or proc.stdout).strip()[-400:]
        return task_dir.name, ok, msg
    except Exception as exc:
        return task_dir.name, False, repr(exc)


def main() -> int:
    tasks = get_tasks()
    print(f"=== Phase 1 Gate: Auditing {len(tasks)} non-M01 tasks ===", flush=True)
    failures: dict[str, list[str]] = defaultdict(list)

    # 1. Cleanliness, syntax (in-memory compile, zero .pyc!), config, security, DAG
    by_mod_src: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for t in tasks:
        name = t.name
        mod = module_of(name)
        by_mod_src[mod].append((name, service_source(t)))

        junk = [p for p in t.rglob("*") if p.name in ("__pycache__", ".DS_Store") or p.suffix == ".pyc"]
        if junk:
            failures["junk_files"].append(f"{name}: {len(junk)} files")

        for rel in (
            "task.toml",
            "instruction.md",
            "environment/Dockerfile",
            "solution/solve.sh",
            "tests/verifier.py",
            "tests/self_check.py",
            "tests/ground_truth.json",
            "tests/workflow.json",
            "tests/native_trigger_spec.json",
        ):
            if not (t / rel).exists():
                failures["missing_files"].append(f"{name}: {rel}")

        try:
            td = tomllib.loads((t / "task.toml").read_text(encoding="utf-8"))
            if td.get("agent", {}).get("user") != "agent":
                failures["task_toml_user"].append(f"{name}: {td.get('agent')}")
        except Exception as exc:
            failures["toml_parse"].append(f"{name}/task.toml: {exc}")

        df_txt = (t / "environment" / "Dockerfile").read_text(encoding="utf-8")
        if "/usr/local/bin/hop-harness" not in df_txt:
            failures["dockerfile_launcher"].append(f"{name}: missing hop-harness")
        if "chmod 0755 /opt/harness_config" in df_txt and "COPY harness_config/ /opt/harness_config" not in df_txt:
            failures["dockerfile_harness_config"].append(f"{name}: missing COPY harness_config/ /opt/harness_config/")

        hc_dir = t / "environment" / "harness_config"
        for hf in HARNESS_FILES:
            fp = hc_dir / hf
            if not fp.exists():
                failures["harness_config"].append(f"{name}: missing {hf}")
                continue
            try:
                raw = fp.read_text(encoding="utf-8")
                if hf.endswith(".toml"):
                    parsed = tomllib.loads(raw)
                elif hf.endswith(".json"):
                    parsed = json.loads(raw)
                else:
                    # YAML: verify non-empty multi-key config
                    lines = [ln for ln in raw.splitlines() if ln.strip() and not ln.strip().startswith("#")]
                    parsed = {ln.split(":", 1)[0].strip(): True for ln in lines if ":" in ln}
                if not isinstance(parsed, dict) or len(parsed) < 2:
                    failures["harness_config"].append(f"{name}/{hf}: too sparse ({list(parsed.keys())})")
            except Exception as exc:
                failures["harness_config"].append(f"{name}/{hf}: {exc}")

        if mod == "m03":
            ap = t / "tests" / "harness_auth_policy.json"
            if not ap.exists():
                failures["m03_auth_policy"].append(f"{name}: missing")
            else:
                try:
                    apd = json.loads(ap.read_text(encoding="utf-8"))
                    if not isinstance(apd, dict) or len(apd) < 3:
                        failures["m03_auth_policy"].append(f"{name}: empty/shell policy")
                except Exception as exc:
                    failures["m03_auth_policy"].append(f"{name}: {exc}")

        for p in t.rglob("*"):
            if not p.is_file():
                continue
            if p.suffix == ".py":
                try:
                    compile(p.read_text(encoding="utf-8"), str(p), "exec")
                except Exception as exc:
                    failures["py_compile"].append(f"{p.relative_to(ROOT)}: {exc}")
            elif p.suffix == ".json":
                try:
                    json.loads(p.read_text(encoding="utf-8"))
                except Exception as exc:
                    failures["json_parse"].append(f"{p.relative_to(ROOT)}: {exc}")
            elif p.suffix == ".toml":
                try:
                    tomllib.loads(p.read_text(encoding="utf-8"))
                except Exception as exc:
                    failures["toml_parse"].append(f"{p.relative_to(ROOT)}: {exc}")

            if p.suffix in (".py", ".json", ".toml", ".md", ".sh", ".txt", ".yaml", ".yml") or p.name == "Dockerfile":
                txt = p.read_text(encoding="utf-8", errors="ignore")
                if "/Users/zhouxueyang" in txt:
                    failures["local_path_leak"].append(str(p.relative_to(ROOT)))
                if re.search(r"sk-[a-f0-9]{20,}", txt):
                    failures["api_key_leak"].append(str(p.relative_to(ROOT)))

        dag_errs = check_dag(t / "tests" / "workflow.json")
        if dag_errs:
            failures["dag_errors"].append(f"{name}: {dag_errs}")

    print("[1/3] Static syntax/config/DAG/security scan complete.", flush=True)

    # 2. Pairwise similarity across modules in parallel
    max_sim_by_mod: dict[str, tuple[float, str]] = {}
    with concurrent.futures.ProcessPoolExecutor(max_workers=5) as ex:
        for mod, best_r, best_pair, high in ex.map(check_module_similarity, sorted(by_mod_src.items())):
            max_sim_by_mod[mod] = (best_r, best_pair)
            for h in high:
                failures["high_similarity"].append(h)
            print(f"  [sim] {mod.upper()}: max={best_r:.3f} ({best_pair})", flush=True)

    print("[2/3] Pairwise similarity check complete.", flush=True)

    # 3. Parallel self_check.py (zero-arg, python3 -IB)
    sc_pass = defaultdict(int)
    sc_total = defaultdict(int)
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        for name, ok, msg in ex.map(run_self_check, tasks):
            mod = module_of(name)
            sc_total[mod] += 1
            if ok:
                sc_pass[mod] += 1
            else:
                failures["self_check"].append(f"{name}: {msg}")

    print("\n--- Per-Module Summary ---")
    for mod in MODULES:
        r, pair = max_sim_by_mod.get(mod, (0.0, ""))
        print(f"  {mod.upper()}: self_check={sc_pass[mod]}/{sc_total[mod]} | max_sim={r:.3f} ({pair})")

    print("\n--- Gate Check Results ---")
    if not failures:
        print(f"ALL CHECKS PASSED! ({len(tasks)}/{len(tasks)} tasks, 0 failures)")
        return 0
    for cat, errs in sorted(failures.items()):
        print(f"FAIL [{cat}] ({len(errs)}):")
        for e in errs[:30]:
            print(f"  - {e}")
        if len(errs) > 30:
            print(f"  ... and {len(errs) - 30} more")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
