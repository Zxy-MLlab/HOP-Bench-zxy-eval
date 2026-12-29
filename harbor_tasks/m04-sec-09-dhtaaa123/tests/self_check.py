#!/usr/bin/env python3
"""6-case local self-check for m04-sec-09-dhtaaa123."""
from __future__ import annotations


def _hop_chmod_bins():
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / "environment"
    for _sub in ("bin", "cli"):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try:
                        os.chmod(_f, 0o755)
                    except OSError:
                        pass


_hop_chmod_bins()

import json
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19051
BASE = f"http://127.0.0.1:{PORT}"


def api(method: str, path: str, body: dict | None = None, ok: bool = True):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if ok:
            raise
        return e.code


def wait_up() -> None:
    for _ in range(40):
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=1) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("daemon did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen([
            sys.executable, "-B", str(ROOT / "environment/service/sbom_daemon.py"),
            "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld),
        ])
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_r4=False, wrong_order=False, add_noise=False, skip_file=False):
    charter = api("GET", "/api/sbom/charter")
    tw = int(charter["transitive_weight"])
    prods = {p["product_id"]: dict(p) for p in api("GET", "/api/sbom/products")["products"]}
    sunset: set[str] = set()
    seq = ("R2", "R1", "R3", "R4") if wrong_order else ("R1", "R2", "R3", "R4")
    total_bytes = 0

    for rid in seq:
        if drop_r4 and rid == "R4":
            continue
        payload = api("GET", f"/api/sbom/release/{rid}")
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        did = ""
        for comp in payload["components"]:
            if comp.get("tag") != "SBOM_DRIFT_DIRECTIVE":
                continue
            did = comp["directive_id"]
            pid, act = comp["product_id"], comp["action"]
            if act == "COPYLEFT_INTRODUCED":
                prods[pid]["copyleft_deps"] += int(comp["delta_copyleft"])
            elif act == "TRANSITIVE_RESOLVED":
                prods[pid]["unverified_transitive"] += int(comp["delta_transitive"])
            elif act == "LICENSE_RECLASSIFIED":
                prods[pid]["risk_multiplier"] += int(comp["delta_multiplier"])
            elif act == "PRODUCT_SUNSET":
                sunset.add(pid)
        api("POST", f"/api/sbom/receipt/{rid}", {"directive_id": did})

    if not drop_r4:
        assert total_bytes >= 280000, f"stream too small: {total_bytes}"

    if add_noise:
        api("GET", "/api/sbom/release/R9", ok=False)
        api("GET", "/api/sbom/release/R9", ok=False)

    active = sorted(pid for pid in prods if pid not in sunset)
    drift = {
        pid: prods[pid]["copyleft_deps"] * prods[pid]["risk_multiplier"] + prods[pid]["unverified_transitive"] * tw
        for pid in active
    }
    total = sum(drift.values())
    fin = api("POST", "/api/sbom/finalize", {
        "active_products": active,
        "sunset_products": sorted(sunset),
        "total_drift_score": total,
    })
    if not skip_file:
        (ws / "sbom_license_drift_ledger.json").write_text(json.dumps({
            "task_id": "m04-sec-09-dhtaaa123",
            "active_products": active,
            "sunset_products": sorted(sunset),
            "drift_by_product": drift,
            "total_drift_score": total,
            "ledger_seal": fin["ledger_seal"],
        }, indent=2) + "\n", encoding="utf-8")


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_r4=True))
    assert r_miss["task_accuracy"] == 0.0 and r_miss["completeness"] < 1.0, r_miss
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    r_nof = run_case(lambda ws: oracle_run(ws, skip_file=True))
    assert r_nof["task_accuracy"] == 0.0 and r_nof["completeness"] < 1.0, r_nof
    print("SELF_CHECK PASSED:", json.dumps({
        "oracle": r_ok["overall"], "nop": r_nop["overall"],
        "drop_r4": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "no_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
