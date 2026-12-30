#!/usr/bin/env python3
"""6-case local self-check for m04-fin-13-realxuzijun."""
from __future__ import annotations
import json, subprocess, sys, tempfile, time, urllib.error, urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 19036
BASE = f"http://127.0.0.1:{PORT}"


def req(method: str, path: str, body: dict | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def wait_up() -> None:
    for _ in range(50):
        try:
            if req("GET", "/health")[0] == 200:
                return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("imb_stream_svc did not start")


def run_case(fn):
    with tempfile.TemporaryDirectory() as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir(); sd.mkdir(); ld.mkdir()
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/imb_stream_svc.py"),
             "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)]
        )
        try:
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(ws: Path, drop_w4=False, wrong_order=False, add_noise=False, skip_file=False):
    if wrong_order:
        req("GET", "/api/imb/windows/W2")
    accts = {a["account_id"]: dict(a) for a in req("GET", "/api/imb/accounts")[1]["accounts"]}
    haircuts = req("GET", "/api/imb/haircuts")[1]["haircut_pct"]
    defaulted: set[str] = set()
    total_bytes = 0

    for w in ("W1", "W2", "W3", "W4"):
        if drop_w4 and w == "W4":
            continue
        st, payload = req("GET", f"/api/imb/windows/{w}")
        assert st == 200
        total_bytes += len(json.dumps(payload).encode("utf-8"))
        for rec in payload["records"]:
            if rec.get("signal") != "CLEARING_BINDING_CALL":
                continue
            aid, ev = rec["account_id"], rec["event"]
            if ev == "IM_ADDON":
                accts[aid]["initial_margin_k"] += int(rec["delta_im_k"])
            elif ev == "COLLATERAL_TOPUP":
                accts[aid]["posted_collateral_k"] += int(rec["delta_collateral_k"])
            elif ev == "DEFAULT_LIQUIDATION":
                defaulted.add(aid)

    if not drop_w4:
        assert total_bytes > 280000, f"stream too small: {total_bytes}"

    if add_noise:
        req("GET", "/api/imb/windows/W9")
        req("GET", "/api/imb/bogus")

    active = sorted(aid for aid in accts if aid not in defaulted)
    buffers = {}
    for aid in active:
        a = accts[aid]
        eff = a["posted_collateral_k"] * (100 - haircuts[a["asset_class"]]) // 100
        buffers[aid] = eff - a["initial_margin_k"]
    shortfall = sorted(aid for aid, buf in buffers.items() if buf < 0)
    net_buf = sum(buffers.values())

    chk = req("POST", "/api/imb/check", {
        "active_accounts": active,
        "shortfall_accounts": shortfall,
        "net_system_buffer_k": net_buf,
    })[1]
    sealed = req("POST", "/api/imb/seal", {"check_id": chk["check_id"], "net_system_buffer_k": net_buf})[1]

    if not skip_file:
        (ws / "intraday_margin_buffer.json").write_text(
            json.dumps({
                "task_id": "m04-fin-13-realxuzijun",
                "active_accounts": active,
                "defaulted_accounts": sorted(defaulted),
                "shortfall_accounts": shortfall,
                "buffer_by_account_k": buffers,
                "net_system_buffer_k": net_buf,
                "check_id": chk["check_id"],
                "seal": sealed["seal"],
            }, indent=2) + "\n",
            encoding="utf-8",
        )


def main() -> None:
    r_ok = run_case(lambda ws: oracle_run(ws))
    assert r_ok["overall"] == 1.0, r_ok
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_miss = run_case(lambda ws: oracle_run(ws, drop_w4=True))
    assert r_miss["task_accuracy"] == 0.0 and r_miss["completeness"] < 1.0, r_miss
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    r_nof = run_case(lambda ws: oracle_run(ws, skip_file=True))
    assert r_nof["task_accuracy"] == 0.0 and r_nof["completeness"] < 1.0, r_nof
    print("SELF_CHECK PASSED:", json.dumps({
        "oracle": r_ok["overall"], "nop": r_nop["overall"],
        "drop_batch": r_miss["overall"], "wrong_order": r_ord["order"],
        "noise_focus": r_noi["focus"], "skip_file": r_nof["overall"],
    }))


if __name__ == "__main__":
    main()
