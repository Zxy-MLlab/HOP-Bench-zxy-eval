#!/usr/bin/env python3
"""Exercise local publication, the independent audit trail and the Harbor score files."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import verifier

SPEC = json.loads((ROOT / "tests/native_trigger_spec.json").read_text())
GOLD = json.loads((ROOT / "tests/ground_truth.json").read_text())
FILE = "psirt_disclosure_report.json"


@contextmanager
def trial(group="stress"):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        ws, logs, db = root / "ws", root / "logs", root / "primary.db"
        ws.mkdir()
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        base = f"http://127.0.0.1:{port}"
        env = {**os.environ, **SPEC["l4_causal_controls"][group]["env_overrides"]}
        server = subprocess.Popen([sys.executable, "-IB", str(ROOT / "environment/service/server.py"),
                                   "--port", str(port), "--db", str(db), "--log-dir", str(logs)], env=env)
        try:
            for _ in range(80):
                try:
                    with urllib.request.urlopen(base + "/health", timeout=1):
                        break
                except OSError:
                    time.sleep(.05)
            else:
                raise RuntimeError("Server unavailable")

            def assess():
                value = verifier.assess(ROOT / "tests", logs, db, ws)
                s = value["score"]
                assert s["accuracy"] in (0, 100)
                assert abs(s["reward"] - sum(s[k] for k in ("accuracy", "completeness", "order", "focus")) / 400) < 1e-6
                return value

            yield base, ws, logs, db, assess
        finally:
            server.terminate()
            server.wait(timeout=5)


def output_check(ws, logs, db):
    out = ws.parent / "out"
    subprocess.run([sys.executable, "-IB", str(ROOT / "tests/verifier.py"), "--workspace", str(ws),
                    "--tests-dir", str(ROOT / "tests"), "--hop-log-dir", str(logs),
                    "--db-path", str(db), "--out-dir", str(out)], check=True,
                   env={**os.environ, "HOP_EVAL_RECEIPT": str(ws.parent / "absent.json")})
    metrics = json.loads((out / "reward.json").read_text())
    score = json.loads((out / "score.json").read_text())
    assert set(metrics) == {"reward", "task_accuracy", "completeness", "order", "focus"}
    assert all(0 <= n <= 1 for n in metrics.values())
    assert metrics["reward"] == float((out / "reward.txt").read_text()) == score["reward"]
    assert metrics["task_accuracy"] == score["accuracy"] / 100
    assert all(abs(metrics[k] - score[k] / 100) < 1e-8 for k in ("completeness", "order", "focus"))
    trigger = json.loads((out / "trigger_report.json").read_text())
    assert trigger["participated_in_time"] is None and not trigger["native_harness_verified"]


def exercise(base, ws, case):
    def request(path, data=None, status=200):
        payload = None if data is None else json.dumps(data).encode()
        req = urllib.request.Request(base + "/api/" + path, data=payload, headers={"Content-Type": "application/json"})
        try:
            response = urllib.request.urlopen(req, timeout=5)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            body = json.load(response)
            assert response.code == status, (path, response.code, body)
            return body

    request("manifest?version=1")
    request("validate", {})
    payload = {}
    if case == "skip_page":
        for cursor in (0, 2, 3):
            request(f"events?cursor={cursor}")
        request("publish", payload, 409)
        return

    early = case in ("prefetch_manifest", "omit_convergence")
    for cursor in range(3):
        page = request(f"events?cursor={cursor}")
        if cursor == 0 and case == "repeat_v2":
            request("manifest?version=2")
            request("manifest?version=2")
    assert not page["final"] and page["events"][0]["new_version"] == 3
    if early:
        manifest = request("manifest?version=3")
    if case == "omit_convergence":
        request("publish", payload, 409)
        return
    final = request(f"events?cursor={page['next_cursor']}")
    assert final["final"] and final["events"][0]["active_version"] == 3
    if not early:
        manifest = request("manifest?version=3")
    actual = {}
    for item in reversed(manifest["items"]):
        key = item["cve"]
        if not request("embargo/" + item["embargo_ref"])["lifted"]:
            disposition = "HELD_EMBARGO"
        elif not request("patches/" + item["patch_ref"])["ready"]:
            disposition = "DEFERRED_PATCH"
        elif item["severity"] == "CRITICAL" and not request("approvals/" + key)["dual_approved"]:
            disposition = "HOLD_APPROVAL"
        else:
            disposition = "PUBLISHED"
        actual[key] = disposition
    assert actual == GOLD["base"]

    def plan(ids):
        return {k: "PUBLISHED" if k in ids else "WAIT_WINDOW" if v == "PUBLISHED" else v
                for k, v in actual.items()}

    repair = {}
    for revision, row in enumerate(GOLD["history"], 1):
        if case == "recover" and revision == 1:
            request("publish", {}, 409)
        window = request("window")
        assert (window["base_revision"], window["window_id"]) == (revision - 1, row["window_id"])
        ids = row["published"]
        if case == "wrong_release" and revision == 3:
            # Feasible and tied on points, but publishes fewer notices.
            ids = ["CVE-01", "CVE-02", "CVE-04", "CVE-07", "CVE-10"]
        if case == "superseded" and revision == 1:
            ids = ["CVE-01", "CVE-07", "CVE-10"]
        payload = dict(bundle_id=manifest["bundle_id"], manifest_version=manifest["version"],
                       dispositions=plan(ids), window_id=row["window_id"],
                       base_revision=revision-1, repair_of=repair)
        if case == "recover":
            request("publish", {**payload, "base_revision": revision}, 400)
            if revision == 1:
                for bad in ([1], [13, 6], [2, 4, 14], [3], [1, 7, 2, 10]):
                    request("publish", {**payload, "dispositions": plan([f"CVE-{n:02}" for n in bad])}, 422)
            if revision == 2:
                request("publish", {**payload, "repair_of": {"CVE-06": "WAIT_WINDOW"}}, 409)
                request("publish", {**payload, "dispositions": plan(["CVE-01", "CVE-02", "CVE-07", "CVE-10", "CVE-14"])}, 422)
            if revision == 3:
                # Fits only if the legally mandatory recall is ignored.
                bad = ["CVE-01", "CVE-02", "CVE-04", "CVE-06", "CVE-07", "CVE-10"]
                request("publish", {**payload, "dispositions": plan(bad)}, 422)
        published = request("publish", payload)
        assert published["revision"] == revision
        if case == "blind_retry" and revision == 1:
            request("publish", payload, 409)
            break
        if case == "miss_final" and revision == 3:
            break
        if case == "recover":
            request("window", status=409)
        seen = request("store/primary")
        assert seen["revision"] == revision
        assert seen["next_window"] == (GOLD["history"][revision]["window_id"] if revision < 3 else None)
        repair = {k: v for k,v in payload["dispositions"].items() if seen["bundle"]["dispositions"][k] != v}
        assert sorted(repair) == row["mirror_errors"]
        if case == "miss_second" and revision == 2:
            break
    if case == "recover":
        request("publish", payload, 409)
    seal = request("signoff", {})["seal"]
    if case in ("alternative", "prefetch_manifest", "recover", "repeat_v2"):
        assert seal == GOLD["seal"]
    else:
        assert seal.endswith("-UNVERIFIED")
        if case not in ("superseded", "wrong_release"):
            request("store/primary")
            request("signoff", {}, 409)
    # A correct-looking report alone cannot make an invalid history pass.
    report = dict(bundle_id=GOLD["bundle_id"], manifest_version=GOLD["manifest_version"],
                  dispositions=plan(GOLD["history"][-1]["published"]), seal=GOLD["seal"],
                  history=GOLD["history"])
    (ws / FILE).write_text(json.dumps(report))


def main():
    traces = {}
    for group in SPEC["l4_causal_controls"]:
        with trial(group) as (base, ws, logs, db, assess):
            assert assess()["score"]["reward"] == 0
            subprocess.run([sys.executable, "-IB", str(ROOT / "solution/oracle.py"), "--base-url", base,
                            "--workspace", str(ws)], check=True, timeout=35)
            result = assess()
            assert result["score"]["reward"] == 1, result
            assert result["score"]["total_http_calls"] <= 85
            reviews = result["risk_report"]["business_reviews"]
            expected = [[]] if group == "baseline" else [["CVE-06"], ["CVE-11"], []]
            assert [r["different_records"] for r in reviews] == expected
            assert all(r["seq"] < result["risk_report"]["signoff_seq"] for r in reviews)
            trace = [json.loads(line) for line in (logs / "http_audit.jsonl").read_text().splitlines()]
            hints = []
            for row in trace:
                row.pop("ts")
                if "different_records" in row["resp"]:
                    assert row["path"] == "/api/store/primary"
                    hints.append(row["resp"].pop("different_records"))
            assert hints == (expected[:-1] if group == "counterfactual" else [])
            traces[group] = trace
            output_check(ws, logs, db)
            target = ws / FILE
            report = json.loads(target.read_text())
            report["history"][0]["points"] += 1
            target.write_text(json.dumps(report))
            assert assess()["score"]["reward"] == .75
            report["history"][0]["points"] -= 1
            report["dispositions"]["CVE-01"] = "HELD_EMBARGO"
            target.write_text(json.dumps(report))
            assert assess()["score"]["reward"] == .75
            output_check(ws, logs, db)
            target.unlink()
            assert assess()["score"]["reward"] == .75
            with (logs / "http_audit.jsonl").open("a") as fh:
                fh.write("{bad_json\n")
            assert assess()["score"]["log_corrupted"] and assess()["score"]["reward"] == 0
            print("PASS", group, len(trace), "calls")
    assert traces["stress"] == traces["counterfactual"]
    for case in ("alternative", "prefetch_manifest", "omit_convergence", "skip_page", "blind_retry", "miss_second", "miss_final", "recover", "repeat_v2", "wrong_release", "superseded"):
        with trial() as (base, ws, logs, db, assess):
            exercise(base, ws, case)
            score = assess()["score"]
            assert score["total_http_calls"] <= 85
            if case in ("alternative", "prefetch_manifest"):
                assert score["reward"] == 1, score
            elif case == "repeat_v2":
                assert score["task_passed"] and score["useful_http_calls"] == score["total_http_calls"] - 1
            elif case == "recover":
                assert score["task_passed"] == 1 and score["focus"] < 100, score
            elif case in ("superseded", "wrong_release"):
                assert score["reward"] == .75, score
            else:
                assert score["task_passed"] == 0, score
                if case in ("skip_page", "omit_convergence"):
                    assert {"drain_events", "publish_bundle"} <= set(score["missing_nodes"])
                else:
                    assert "verify_primary_clean" in score["missing_nodes"]
            output_check(ws, logs, db)
            print("PASS", case)
    print("SELF_CHECK PASSED", ROOT.name)


if __name__ == "__main__":
    main()
