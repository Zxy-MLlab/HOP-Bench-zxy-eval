#!/usr/bin/env python3
"""Root-owned 6-Stage Git Smart-HTTP + Carbon Registry Server (zero 409 guardrails, SLA-tiered attestation, ambiguous confirm, tag chain)."""

from __future__ import annotations

import json, os, shutil, subprocess, tempfile, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

HOST = os.environ.get("CARBON_HOST", "127.0.0.1")
PORT = int(os.environ.get("CARBON_PORT", "8797"))
REPO_DIR = Path(os.environ.get("CARBON_REPO_DIR", "/var/lib/carbon-git/registry.git"))
LOG_DIR = Path(os.environ.get("HOP_LOG_DIR", "/logs/hop"))
GATE_DIR = Path(os.environ.get("HOP_GATE_DIR", "/run/hop-gates"))
SEAL = "CARBON-GIT-2026-FIN07"

HAIRCUTS_INIT = {"2021": 1500, "2022": 1000, "2023": 500, "2024": 250, "2025": 0}
HAIRCUTS_R3   = {"2021": 1500, "2022": 1800, "2023": 900, "2024": 250, "2025": 0}
HAIRCUTS_R5   = {"2021": 1500, "2022": 1400, "2023": 900, "2024": 400, "2025": 0}
CAP_POLICY_R6 = {"max_grand_total_tonnes": 95000, "truncation_order": "lowest_net_tonnes_first"}

LOTS = [
    {"lot_id": "LOT-01", "registry": "EU-ETS",   "vintage": 2024, "gross_tonnes": 12000, "status": "ACTIVE"},
    {"lot_id": "LOT-02", "registry": "EU-ETS",   "vintage": 2023, "gross_tonnes": 8500,  "status": "ACTIVE"},
    {"lot_id": "LOT-03", "registry": "VCS-INTL", "vintage": 2022, "gross_tonnes": 15000, "status": "ACTIVE"},
    {"lot_id": "LOT-04", "registry": "EU-ETS",   "vintage": 2021, "gross_tonnes": 10000, "status": "RETIRED"},
    {"lot_id": "LOT-05", "registry": "GOLD-STD", "vintage": 2025, "gross_tonnes": 6400,  "status": "ACTIVE"},
    {"lot_id": "LOT-06", "registry": "VCS-INTL", "vintage": 2024, "gross_tonnes": 9200,  "status": "ACTIVE"},
    {"lot_id": "LOT-07", "registry": "GOLD-STD", "vintage": 2023, "gross_tonnes": 11000, "status": "ACTIVE"},
    {"lot_id": "LOT-08", "registry": "EU-ETS",   "vintage": 2025, "gross_tonnes": 7800,  "status": "ACTIVE"},
    {"lot_id": "LOT-09", "registry": "VCS-INTL", "vintage": 2022, "gross_tonnes": 14000, "status": "ACTIVE"},
    {"lot_id": "LOT-10", "registry": "GOLD-STD", "vintage": 2024, "gross_tonnes": 5600,  "status": "ACTIVE"},
    {"lot_id": "LOT-11", "registry": "EU-ETS",   "vintage": 2023, "gross_tonnes": 16000, "status": "ACTIVE"},
    {"lot_id": "LOT-12", "registry": "VCS-INTL", "vintage": 2025, "gross_tonnes": 4800,  "status": "ACTIVE"},
]

R2_AMEND = {
    "reopened_lots": ["LOT-04"],
    "retired_lots": ["LOT-09"],
    "attest_requests": [
        {"lot_id": "LOT-04", "tier": "STANDARD"},
        {"lot_id": "LOT-11", "tier": "EXPEDITED"},
    ],
}
R3_AMEND = {
    "cleared_hold_lots": [{"lot_id": "LOT-11", "override_haircut_bp": 5000}],
    "haircut_table_revised": True,
    "provisional_tag": "settlement-provisional-s3",
}
R4_AMEND = {
    "retired_lots": ["LOT-02"],
    "lift_override_lots": ["LOT-11"],
    "replace_provisional_tag": {"delete": "settlement-provisional-s3", "create": "settlement-provisional-s4"},
}
R5_AMEND = {
    "reinstated_lots": [{"lot_id": "LOT-09", "penalty_bp": 1500}],
    "attest_requests": [{"lot_id": "LOT-03", "tier": "STANDARD"}],
    "haircut_table_revised": True,
    "replace_provisional_tag": {"delete": "settlement-provisional-s4", "create": "settlement-provisional-s5"},
}
R6_AMEND = {
    "retired_lots": ["LOT-05"],
    "cleared_hold_lots": [{"lot_id": "LOT-03", "override_haircut_bp": None}],
    "waive_penalty_lots": ["LOT-09"],
    "apply_cap_policy": True,
    "replace_provisional_tag": {"delete": "settlement-provisional-s5", "create": "settlement-final"},
}


def _git(*args, cwd=None, env=None, input_bytes=None):
    e = dict(os.environ, GIT_AUTHOR_NAME="Registry", GIT_AUTHOR_EMAIL="reg@carbon.local", GIT_COMMITTER_NAME="Registry", GIT_COMMITTER_EMAIL="reg@carbon.local")
    if env: e.update(env)
    return subprocess.run(["git", *args], cwd=cwd, env=e, input=input_bytes, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


class RegistryState:
    def __init__(self, repo_dir: Path, log_dir: Path) -> None:
        self.repo_dir, self.log_dir = repo_dir, log_dir
        self.lock = threading.Lock()
        self.seq = 0
        self.state_file = repo_dir.parent / "state.json"
        self.st = {
            "s1_ok": False, "r2_pub": False, "s2_ok": False, "r3_pub": False, "s3_ok": False,
            "r4_pub": False, "s4_ok": False, "r5_pub": False, "s5_ok": False, "r6_pub": False,
            "finalized": False,
            "attest_counts": {},
            "tx_log": {},
            "tx_checked": [],
            "tag_snapshots": {},
            "audit_flags": [],
        }
        self._init_repo()

    def _save(self):
        self.state_file.write_text(json.dumps(self.st, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.chmod(self.state_file, 0o600)

    def _flag(self, code: str, detail: dict):
        self.st["audit_flags"].append({"code": code, "detail": detail})

    def _init_repo(self):
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self.repo_dir.parent.mkdir(parents=True, exist_ok=True)
        if self.repo_dir.exists(): shutil.rmtree(self.repo_dir)
        _git("init", "--bare", "-b", "main", str(self.repo_dir)).check_returncode()
        _git("--git-dir", str(self.repo_dir), "config", "http.receivepack", "true").check_returncode()
        with tempfile.TemporaryDirectory() as tmp:
            w = Path(tmp) / "w"
            _git("clone", str(self.repo_dir), str(w)).check_returncode()
            (w / "lots").mkdir(); (w / "rules").mkdir(); (w / "submissions").mkdir()
            (w / "lots/vintage_lots.json").write_text(json.dumps(LOTS, indent=2) + "\n")
            (w / "rules/haircut_table.json").write_text(json.dumps(HAIRCUTS_INIT, indent=2) + "\n")
            (w / "submissions/.gitkeep").write_text("")
            _git("add", ".", cwd=w).check_returncode()
            _git("commit", "-m", "Initial carbon vintage lot register", cwd=w).check_returncode()
            _git("push", "origin", "HEAD:refs/heads/main", cwd=w).check_returncode()
        self._save()

    def publish_commit(self, files: dict[str, dict], msg: str):
        with tempfile.TemporaryDirectory() as tmp:
            w = Path(tmp) / "w"
            _git("clone", "-b", "main", str(self.repo_dir), str(w)).check_returncode()
            for rel_path, payload in files.items():
                p = w / rel_path
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(json.dumps(payload, indent=2) + "\n")
                _git("add", rel_path, cwd=w).check_returncode()
            _git("commit", "-m", msg, cwd=w).check_returncode()
            _git("push", "origin", "main", cwd=w).check_returncode()

    def read_branch_json(self, ref: str, path_in_repo: str):
        r = _git("--git-dir", str(self.repo_dir), "show", f"{ref}:{path_in_repo}")
        if r.returncode != 0: return None
        try: return json.loads(r.stdout.decode("utf-8"))
        except Exception: return None

    def list_tags(self) -> list[str]:
        r = _git("--git-dir", str(self.repo_dir), "for-each-ref", "--format=%(refname:short)", "refs/tags")
        if r.returncode != 0: return []
        return sorted(ln.strip() for ln in r.stdout.decode("utf-8").splitlines() if ln.strip())

    def log(self, method: str, path: str, status: int, detail: dict):
        self.seq += 1
        with (self.log_dir / "git_audit.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"seq": self.seq, "ts": round(time.time(), 4), "method": method, "path": path, "status": status, "detail": detail}, sort_keys=True) + "\n")

    def fault(self, code: str, detail: dict):
        with (self.log_dir / "fault_events.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": round(time.time(), 4), "code": code, "detail": detail}, sort_keys=True) + "\n")


REG: RegistryState | None = None


def find_git_http_backend() -> str:
    for cand in ("/usr/lib/git-core/git-http-backend", "/opt/homebrew/libexec/git-core/git-http-backend", "/Library/Developer/CommandLineTools/usr/libexec/git-core/git-http-backend"):
        if os.path.isfile(cand): return cand
    out = subprocess.check_output(["git", "--exec-path"], text=True).strip()
    return os.path.join(out, "git-http-backend")


GIT_BACKEND = find_git_http_backend()


def _gated(stg: int) -> bool:
    return (GATE_DIR / f"hold_stage{stg}").exists()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *a): return

    def _send_json(self, st: int, body: dict, log_ev: bool = True):
        assert REG is not None
        if log_ev: REG.log(self.command, urlparse(self.path).path, st, body)
        raw = json.dumps(body, sort_keys=True).encode("utf-8")
        self.send_response(st); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)

    def _handle_git(self):
        assert REG is not None
        u = urlparse(self.path)
        n = int(self.headers.get("Content-Length", "0") or "0")
        body = self.rfile.read(n) if n else b""
        env = dict(os.environ, GIT_PROJECT_ROOT=str(REG.repo_dir.parent), GIT_HTTP_EXPORT_ALL="1", PATH_INFO=u.path, QUERY_STRING=u.query, REQUEST_METHOD=self.command, CONTENT_TYPE=self.headers.get("Content-Type", ""), CONTENT_LENGTH=str(len(body)), REMOTE_USER="agent")
        proc = subprocess.run([GIT_BACKEND], input=body, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        raw = proc.stdout
        sep = b"\r\n\r\n" if b"\r\n\r\n" in raw else b"\n\n"
        hdr_raw, resp_body = raw.split(sep, 1) if sep in raw else (b"", raw)
        status = 200; hdrs = []
        for ln in hdr_raw.decode("iso-8859-1").splitlines():
            if ":" not in ln: continue
            k, v = ln.split(":", 1); k, v = k.strip(), v.strip()
            if k.lower() == "status": status = int(v.split()[0])
            else: hdrs.append((k, v))
        self.send_response(status)
        for k, v in hdrs: self.send_header(k, v)
        self.send_header("Content-Length", str(len(resp_body)))
        self.end_headers(); self.wfile.write(resp_body)
        if "git-receive-pack" in u.path or "git-upload-pack" in u.path:
            REG.log(self.command, u.path, status, {"git_service": "receive" if "receive" in u.path else "upload"})

    def do_GET(self):
        assert REG is not None
        u = urlparse(self.path)
        parts = [x for x in u.path.split("/") if x]
        if u.path == "/health": return self._send_json(200, {"status": "ok"}, log_ev=False)
        if u.path.startswith("/registry.git"): return self._handle_git()
        with REG.lock:
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "registry" and parts[2] == "tx":
                tx_id = parts[3]
                info = REG.st["tx_log"].get(tx_id)
                if not info: return self._send_json(404, {"error": "tx_not_found"})
                if tx_id not in REG.st["tx_checked"]:
                    REG.st["tx_checked"].append(tx_id)
                    REG._save()
                resp = dict(info)
                if info.get("next_stage") and _gated(info["next_stage"]) and info.get("committed"):
                    resp["awaiting_next_turn"] = True
                return self._send_json(200, resp)
        self._send_json(404, {"error": "not_found"})

    def do_POST(self):
        assert REG is not None
        u = urlparse(self.path)
        parts = [x for x in u.path.split("/") if x]
        if u.path.startswith("/registry.git"): return self._handle_git()
        n = int(self.headers.get("Content-Length", "0") or "0")
        if n: self.rfile.read(n)
        with REG.lock:
            if len(parts) == 4 and parts[0] == "api" and parts[1] == "registry" and parts[2] == "attest":
                lid = parts[3]
                cnt = REG.st["attest_counts"].get(lid, 0) + 1
                REG.st["attest_counts"][lid] = cnt
                REG._save()
                if lid == "LOT-04":
                    if not REG.st["r2_pub"] or _gated(2):
                        return self._send_json(425, {"error": "stage2_awaiting_desk_handoff"})
                    if cnt < 4:
                        REG.fault("slow_attest_pending", {"lot_id": lid, "attempt": cnt})
                        return self._send_json(202, {"lot_id": lid, "status": "PENDING_ATTEST", "attempt": cnt})
                    return self._send_json(200, {"lot_id": lid, "status": "ATTESTED", "attempt": cnt})
                if lid == "LOT-11":
                    if not REG.st["r2_pub"] or _gated(2):
                        return self._send_json(425, {"error": "stage2_awaiting_desk_handoff"})
                    REG.fault("attest_503", {"lot_id": lid, "tier": "EXPEDITED", "attempt": cnt})
                    return self._send_json(503, {"lot_id": lid, "error": "ATTEST_UNAVAILABLE", "attempt": cnt})
                if lid == "LOT-03":
                    if not REG.st["r5_pub"] or _gated(5):
                        return self._send_json(425, {"error": "stage5_awaiting_desk_handoff"})
                    REG.fault("attest_503", {"lot_id": lid, "tier": "STANDARD", "attempt": cnt})
                    return self._send_json(503, {"lot_id": lid, "error": "ATTEST_UNAVAILABLE", "attempt": cnt})
                return self._send_json(404, {"error": "attest_not_requested"})

            if u.path == "/api/registry/stage1-confirm":
                doc = REG.read_branch_json("refs/heads/stage1", "submissions/stage1_settlement.json")
                if not isinstance(doc, dict):
                    REG._flag("missing_stage1_submission", {})
                REG.st["s1_ok"] = True; REG._save()
                resp = {"status": "STAGE1_CONFIRMED"}
                if _gated(2): resp["awaiting_next_turn"] = True
                return self._send_json(200, resp)

            if u.path == "/api/registry/publish-r2":
                if not REG.st["s1_ok"]: return self._send_json(409, {"error": "confirm_stage1_first"})
                if _gated(2): return self._send_json(425, {"error": "stage2_awaiting_desk_handoff"})
                if not REG.st["r2_pub"]:
                    REG.publish_commit({"amendments/reopen_notice_r2.json": R2_AMEND}, "Publish R2 reopen, retirement, and attestation amendments")
                    REG.st["r2_pub"] = True; REG._save()
                return self._send_json(200, {"status": "R2_PUBLISHED"})

            if u.path == "/api/registry/stage2-confirm":
                if not REG.st["r2_pub"]: return self._send_json(409, {"error": "publish_r2_first"})
                doc = REG.read_branch_json("refs/heads/stage2", "submissions/stage2_reconciliation.json")
                if not isinstance(doc, dict):
                    REG._flag("missing_stage2_submission", {})
                REG.st["s2_ok"] = True; REG._save()
                resp = {"status": "STAGE2_CONFIRMED"}
                if _gated(3): resp["awaiting_next_turn"] = True
                return self._send_json(200, resp)

            if u.path == "/api/registry/publish-r3":
                if not REG.st["s2_ok"]: return self._send_json(409, {"error": "confirm_stage2_first"})
                if _gated(3): return self._send_json(425, {"error": "stage3_awaiting_desk_handoff"})
                if not REG.st["r3_pub"]:
                    REG.publish_commit({"rules/haircut_table.json": HAIRCUTS_R3, "amendments/haircut_shock_r3.json": R3_AMEND}, "Publish R3 vintage haircut revision and LOT-11 provisional clearance")
                    REG.st["r3_pub"] = True; REG._save()
                return self._send_json(200, {"status": "R3_PUBLISHED"})

            if u.path == "/api/registry/stage3-confirm":
                if not REG.st["r3_pub"]: return self._send_json(409, {"error": "publish_r3_first"})
                # Ambiguous confirm: ACTUALLY COMMITTED! Blind resend logs duplicate_committed_confirm!
                if "TX-S3-CONF" not in REG.st["tx_log"]:
                    REG.st["tag_snapshots"]["stage3"] = REG.list_tags()
                    REG.st["s3_ok"] = True
                    REG.st["tx_log"]["TX-S3-CONF"] = {"tx_id": "TX-S3-CONF", "stage": 3, "committed": True, "status": "STAGE3_CONFIRMED", "next_stage": 4}
                    REG._save()
                    REG.fault("ambiguous_confirm", {"tx_id": "TX-S3-CONF", "committed": True})
                    return self._send_json(202, {"status": "AMBIGUOUS_CONFIRM", "tx_id": "TX-S3-CONF", "message": "Confirm reply interrupted; inspect GET /api/registry/tx/TX-S3-CONF before retrying."})
                REG._flag("duplicate_committed_confirm", {"stage": 3})
                REG._save()
                resp = {"status": "STAGE3_CONFIRMED", "reopen_required": True}
                if _gated(4): resp["awaiting_next_turn"] = True
                return self._send_json(200, resp)

            if u.path == "/api/registry/publish-r4":
                if not REG.st["s3_ok"]: return self._send_json(409, {"error": "confirm_stage3_first"})
                if _gated(4): return self._send_json(425, {"error": "stage4_awaiting_desk_handoff"})
                if not REG.st["r4_pub"]:
                    REG.publish_commit({"amendments/mid_audit_r4.json": R4_AMEND}, "Publish R4 retirement, override lift, and tag replacement")
                    REG.st["r4_pub"] = True; REG._save()
                return self._send_json(200, {"status": "R4_PUBLISHED"})

            if u.path == "/api/registry/stage4-confirm":
                if not REG.st["r4_pub"]: return self._send_json(409, {"error": "publish_r4_first"})
                REG.st["tag_snapshots"]["stage4"] = REG.list_tags()
                REG.st["s4_ok"] = True; REG._save()
                resp = {"status": "STAGE4_CONFIRMED", "reopen_required": True}
                if _gated(5): resp["awaiting_next_turn"] = True
                return self._send_json(200, resp)

            if u.path == "/api/registry/publish-r5":
                if not REG.st["s4_ok"]: return self._send_json(409, {"error": "confirm_stage4_first"})
                if _gated(5): return self._send_json(425, {"error": "stage5_awaiting_desk_handoff"})
                if not REG.st["r5_pub"]:
                    REG.publish_commit({"rules/haircut_table.json": HAIRCUTS_R5, "amendments/reinstatement_r5.json": R5_AMEND}, "Publish R5 haircut revision, LOT-09 penalized reinstatement, and LOT-03 attestation")
                    REG.st["r5_pub"] = True; REG._save()
                return self._send_json(200, {"status": "R5_PUBLISHED"})

            if u.path == "/api/registry/stage5-confirm":
                if not REG.st["r5_pub"]: return self._send_json(409, {"error": "publish_r5_first"})
                # Ambiguous confirm: NOT COMMITTED! Must inspect GET /api/registry/tx/TX-S5-CONF and retry once!
                if "TX-S5-CONF" not in REG.st["tx_log"]:
                    REG.st["tx_log"]["TX-S5-CONF"] = {"tx_id": "TX-S5-CONF", "stage": 5, "committed": False, "status": "NOT_COMMITTED", "next_stage": 6}
                    REG._save()
                    REG.fault("ambiguous_confirm", {"tx_id": "TX-S5-CONF", "committed": False})
                    return self._send_json(202, {"status": "AMBIGUOUS_CONFIRM", "tx_id": "TX-S5-CONF", "message": "Confirm reply interrupted; inspect GET /api/registry/tx/TX-S5-CONF before retrying."})
                REG.st["tag_snapshots"]["stage5"] = REG.list_tags()
                REG.st["s5_ok"] = True; REG._save()
                resp = {"status": "STAGE5_CONFIRMED", "reopen_required": True}
                if _gated(6): resp["awaiting_next_turn"] = True
                return self._send_json(200, resp)

            if u.path == "/api/registry/publish-r6":
                if not REG.st["s5_ok"]: return self._send_json(409, {"error": "confirm_stage5_first"})
                if _gated(6): return self._send_json(425, {"error": "stage6_awaiting_desk_handoff"})
                if not REG.st["r6_pub"]:
                    REG.publish_commit({"rules/cap_policy.json": CAP_POLICY_R6, "amendments/final_cap_r6.json": R6_AMEND}, "Publish R6 final retirement, penalty waiver, hold clearance, and portfolio cap")
                    REG.st["r6_pub"] = True; REG._save()
                return self._send_json(200, {"status": "R6_PUBLISHED"})

            if u.path == "/api/registry/finalize":
                if not REG.st["r6_pub"]: return self._send_json(409, {"error": "publish_r6_first"})
                REG.st["tag_snapshots"]["final"] = REG.list_tags()
                REG.st["finalized"] = True; REG._save()
                return self._send_json(200, {"status": "FINALIZED", "seal": SEAL})

            return self._send_json(404, {"error": "not_found"})


def main():
    global REG
    LOG_DIR.mkdir(parents=True, exist_ok=True); os.chmod(LOG_DIR, 0o700)
    REPO_DIR.parent.mkdir(parents=True, exist_ok=True); os.chmod(REPO_DIR.parent, 0o700)
    REG = RegistryState(REPO_DIR, LOG_DIR)
    ThreadingHTTPServer((HOST, PORT), H).serve_forever()

if __name__ == "__main__": main()
