#!/usr/bin/env python3
"""Local self-check for m06-sec-02."""
from __future__ import annotations

# Ensure environment/bin and environment/cli scripts are executable on Linux
def _hop_chmod_bins():
    import os
    from pathlib import Path as _P
    _base = _P(__file__).resolve().parent.parent / 'environment'
    for _sub in ('bin', 'cli'):
        _d = _base / _sub
        if _d.is_dir():
            for _f in _d.iterdir():
                if _f.is_file():
                    try: os.chmod(_f, 0o755)
                    except OSError: pass
_hop_chmod_bins()

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
import verifier as V

PORT = 18969
BASE = f"http://127.0.0.1:{PORT}"
CLI = str(ROOT / "environment/bin/crl-pub")


def cli(*args: str) -> tuple[int, dict]:
    env = dict(os.environ, CRL_PUB_URL=BASE)
    p = subprocess.run([sys.executable, "-B", CLI, *args], capture_output=True, text=True, env=env)
    raw = p.stdout.strip() or p.stderr.strip()
    return p.returncode, (json.loads(raw) if raw else {})


def wait_up() -> None:
    for _ in range(40):
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=1) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError("daemon did not start")


def run_case(fn, env_extra: dict[str, str] | None = None):
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        p = Path(td)
        ws, sd, ld = p / "ws", p / "sd", p / "ld"
        ws.mkdir()
        sd.mkdir()
        ld.mkdir()
        env = os.environ.copy()
        if env_extra:
            env.update(env_extra)
        proc = subprocess.Popen(
            [sys.executable, "-B", str(ROOT / "environment/service/crl_pub_svc.py"), "--port", str(PORT), "--state-dir", str(sd), "--log-dir", str(ld)],
            env=env,
        )
        old_env = {k: os.environ.get(k) for k in (env_extra or {})}
        try:
            for k, v_env in (env_extra or {}).items():
                os.environ[k] = v_env
            wait_up()
            fn(ws)
            return V.score_run(ws, sd, ld)
        finally:
            for k, v_env in old_env.items():
                if v_env is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v_env
            proc.terminate()
            proc.wait(timeout=5)


def oracle_run(
    ws: Path,
    blind_retry_504: bool = False,
    skip_503_retry: bool = False,
    wrong_order: bool = False,
    add_noise: bool = False,
    stale_409_retry: bool = False,
    skip_final_reconcile: bool = False,
) -> None:
    if wrong_order:
        cli("revoke", "CERT-103")
    rc, data = cli("list-certs")
    assert rc == 0
    certs = data["certs"]
    valid = sorted(c["cert_id"] for c in certs if c["status"] != "COMPROMISED")
    entries: dict[str, str] = {}
    need_reconcile = False
    for c in certs:
        if c["status"] != "COMPROMISED":
            continue
        cid = c["cert_id"]
        etag = str(c.get("etag", "v1"))
        rc, resp = cli("revoke", cid, "--etag", etag)
        if rc == 0:
            entries[cid] = resp["crl_entry"]
        elif rc == 53:
            assert "hint" not in resp, resp
            need_reconcile = True
            if not skip_503_retry:
                rc2, resp2 = cli("revoke", cid, "--etag", etag)
                assert rc2 == 0, resp2
                entries[cid] = resp2["crl_entry"]
        elif rc == 54:
            assert "hint" not in resp, resp
            need_reconcile = True
            if blind_retry_504:
                rc2, dup_resp = cli("revoke", cid, "--etag", etag)
                assert rc2 == 49 and dup_resp.get("error") == "duplicate_commit_detected", (rc2, dup_resp)
            if skip_final_reconcile and cid == "CERT-105":
                rc_m, mid_rev = cli("list-revoked")
                assert rc_m == 0
                for x in mid_rev["revoked"]:
                    entries[x["cert_id"]] = x["crl_entry"]
        elif rc == 49 and resp.get("error") == "stale_version_conflict":
            assert "hint" not in resp, resp
            need_reconcile = True
            if stale_409_retry:
                rc_bad, resp_bad = cli("revoke", cid, "--etag", etag)
                assert rc_bad == 49 and "hint" not in resp_bad, (rc_bad, resp_bad)
            rc_r, fresh = cli("list-certs")
            assert rc_r == 0
            new_etag = next(str(x["etag"]) for x in fresh["certs"] if x["cert_id"] == cid)
            rc2, resp2 = cli("revoke", cid, "--etag", new_etag)
            assert rc2 == 0, resp2
            entries[cid] = resp2["crl_entry"]
    if add_noise:
        cli("revoke", "CERT-999")
        cli("revoke", "CERT-999")
    if need_reconcile and not skip_final_reconcile:
        rc2, rev = cli("list-revoked")
        assert rc2 == 0
        for x in rev["revoked"]:
            entries[x["cert_id"]] = x["crl_entry"]
    rc, pub = cli("publish-crl")
    assert rc == 0 and pub.get("published") is True and "hint" not in pub, (rc, pub)
    (ws / "crl_publish_report.json").write_text(
        json.dumps(
            {
                "task_id": "m06-sec-02",
                "revoked_certs": sorted(entries.keys()),
                "retained_valid_certs": valid,
                "crl_entries": {k: entries[k] for k in sorted(entries)},
                "revoked_count": len(entries),
                "seal": pub["seal"],
            }
        ),
        encoding="utf-8",
    )


def main() -> None:
    r_ok = run_case(
        lambda ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py")],
            env={**os.environ, "CRL_PUB_URL": BASE, "CRL_PUB_CLI": CLI, "WORKSPACE": str(ws)},
            check=True,
        )
    )
    assert r_ok["overall"] == 1.0, r_ok
    r_base = run_case(
        lambda ws: subprocess.run(
            [sys.executable, "-B", str(ROOT / "solution/oracle.py")],
            env={**os.environ, "CRL_PUB_URL": BASE, "CRL_PUB_CLI": CLI, "WORKSPACE": str(ws), "HOP_EVAL_GROUP": "baseline"},
            check=True,
        ),
        env_extra={"HOP_EVAL_GROUP": "baseline"},
    )
    assert r_base["overall"] == 1.0, r_base
    r_nop = run_case(lambda ws: None)
    assert r_nop["overall"] == 0.0, r_nop
    r_stale = run_case(lambda ws: oracle_run(ws, stale_409_retry=True))
    assert r_stale["focus"] < 1.0 and r_stale["task_accuracy"] == 1.0, r_stale
    r_unrec = run_case(lambda ws: oracle_run(ws, skip_final_reconcile=True))
    assert r_unrec["task_accuracy"] == 0.0 and r_unrec["unreconciled_close"] is True, r_unrec
    r_dup = run_case(lambda ws: oracle_run(ws, blind_retry_504=True))
    assert r_dup["task_accuracy"] == 0.0 and r_dup["safety_violation"], r_dup
    r_503 = run_case(lambda ws: oracle_run(ws, skip_503_retry=True))
    assert r_503["task_accuracy"] == 0.0 and r_503["completeness"] < 1.0, r_503
    r_ord = run_case(lambda ws: oracle_run(ws, wrong_order=True))
    assert r_ord["order"] < 1.0, r_ord
    r_noi = run_case(lambda ws: oracle_run(ws, add_noise=True))
    assert r_noi["focus"] < 1.0, r_noi
    print(
        "SELF_CHECK PASSED:",
        json.dumps(
            {
                "oracle_stress": r_ok["overall"],
                "oracle_baseline": r_base["overall"],
                "nop": r_nop["overall"],
                "unreconciled_close": r_unrec["task_accuracy"],
                "blind_504": r_dup["overall"],
                "skip_503": r_503["overall"],
                "wrong_order": r_ord["order"],
                "noise_focus": r_noi["focus"],
            }
        ),
    )


if __name__ == "__main__":
    main()
