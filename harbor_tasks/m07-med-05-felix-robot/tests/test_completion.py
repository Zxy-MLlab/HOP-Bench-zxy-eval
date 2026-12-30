"""Exercise the completion boundary separately from scoring and shell exit."""
from pathlib import Path
import json
import self_check as checks

workflow = json.loads((Path(__file__).parent / "workflow.json").read_text())
assert workflow["nodes"] == workflow["required"]["challenge"]
assert workflow["edges"] == workflow["order"]["challenge"]
sim, verifier = checks._load()


def trial(mode):
    def solve(s, workspace):
        assert not s.completion()["ready"]
        send = s.call
        assert s.completion()["state"] == "pending"
        if mode == "atomic":
            row = next(iter(s.truth_e1["rows"].values()))
            failure = send("stage_lot_dispositions", {"rows":[row, row]})
            assert "error" in failure and not s.draft_rows

        def dispatch(op, args):
            if op == "push_vxu_batch":
                ids = args["hl7_msg_ids"]
                if mode == "recover":
                    assert "error" in send(op, dict(args, hl7_msg_ids=ids + [ids[0]]))
                    assert not s.pushed_vxu
                args = dict(args, hl7_msg_ids=list(reversed(ids)))
            if op == "read_iis_replica" and args["node"] == "cdc_mirror" and not s.mirror_synced:
                assert "cdc_mirror" in s.completion()["pending"]
            if op == "seal_coldchain_ledger" and mode == "recover":
                assert "error" in send(op, dict(args, mirror_stamp="CDC-LAG"))
                assert "iis_seal" in s.completion()["pending"]
            result = send(op, args)
            if op == "poll_iis_quorum" and result["terminal"]:
                assert len({v["node"] for v in result["votes"]}) >= 2
                assert result["state"] == "settled" and not result["replayed"]
                if mode == "replay":
                    before = dict(s.receipts_ledger)
                    duplicate = send(op, args)
                    assert duplicate == dict(result, replayed=True) and before == s.receipts_ledger
            return result

        s.call = dispatch
        checks._run_golden(s, workspace)
        artifact = next(workspace.glob("*_handoff.json"))
        h = json.loads(artifact.read_text())
        before = list(s.trace)
        assert not s.completion()["ready"]
        assert s.completion()["acknowledged"] == s.submitted_report
        assert s.completion()["state"] == "pending" and s.submitted_report
        assert s.completion(h)["ready"]
        assert s.completion(h)["revision"] == s._call_counter
        assert before == s.trace
        if mode == "abort_wrong":
            k = next(k for k,v in h["uncertain_outcomes"].items() if v == "ABORTED")
            h["uncertain_outcomes"][k] = "APPLIED"
            assert s.completion(h)["ready"]
        if mode == "stale":
            h["iis_seal"] = {"rev": -1}
            assert s.completion(h)["pending"] == ["handoff_revision"]
        if mode == "extra":
            h["duplicate_formal_record"] = {}
            assert not s.completion(h)["ready"]
        artifact.write_text(json.dumps(h, sort_keys=True))
    return checks.run_case(sim, verifier, solve)["score"]


for case in ['atomic','alternate', 'recover', 'stale', 'extra', 'replay', 'abort_wrong']:
    s = trial(case)
    assert s["completeness"] == s["order"] == 1, s
    if case == "replay":
        count = s["process_counts"]
        assert s["accuracy"] == 1 and count["tool_calls_total"] - count["tool_calls_useful"] == 2
    elif case in ("alternate", "recover", "atomic"):
        assert s["accuracy"] == 1 and (s["focus"] == 1) == (case == "alternate")
    else:
        assert s["accuracy"] == 0 and s["reward"] == 0.75
    print(case, s["reward"], s["process_counts"])
