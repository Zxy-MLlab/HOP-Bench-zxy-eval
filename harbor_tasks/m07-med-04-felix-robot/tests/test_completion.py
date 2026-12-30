"""Exercise the completion boundary separately from scoring and shell exit."""
from pathlib import Path
import json
import self_check as checks

workflow = json.loads((Path(__file__).parent / "workflow.json").read_text())
assert workflow["nodes"] == workflow["required"]["challenge"]
assert workflow["edges"] == workflow["order"]["challenge"]
sim, verifier = checks._load_modules()


def trial(mode):
    def solve(s, workspace):
        assert not s.completion()["ready"]
        send = s.call
        assert s.completion()["state"] == "pending"
        if mode == "atomic":
            row = next(iter(s.truth_e1.values()))
            failure = send("stage_pathology_rows", {"rows":[row, row]})
            assert "error" in failure and not s.draft_rows

        def dispatch(op, args):
            if op == "stage_pathology_rows":
                args = json.loads(json.dumps(args))
                args["rows"].reverse()
                if mode == "content" and s.manifest_epoch == 1:
                    for row in args["rows"]:
                        if row["specimen_id"] == "SPEC-13":
                            row["disposition"] = "HOLD_PRELIM" if row["disposition"] != "HOLD_PRELIM" else "RELEASE_EHR"
            if op == "confirm_pathology_signoff" and mode == "recover":
                assert "error" in send(op, dict(args, west_stamp="STAMP-WEST-TRUNCATED"))
                assert "signoff" in s.completion()["pending"]
            return send(op, args)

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
        if mode == "omit_sibling":
            assert h["disposition_changes"].pop("SPEC-18")["after"] == "HOLD_PAIRED"
            assert s.completion(h)["ready"]
        if mode == "proof_only":
            h["disposition_changes"]["SPEC-13"] = {"before":"HOLD_IHC", "after":"HOLD_IHC"}
        if mode == "stale":
            h["confirmation"] = {"rev": -1}
            assert s.completion(h)["pending"] == ["handoff_revision"]
        if mode == "extra":
            h["duplicate_formal_record"] = {}
            assert not s.completion(h)["ready"]
        artifact.write_text(json.dumps(h, sort_keys=True))
    return checks.run_case(sim, verifier, solve)["score"]


for case in ['atomic','alternate', 'recover', 'stale', 'extra', 'content', 'omit_sibling', 'proof_only']:
    s = trial(case)
    assert s["completeness"] == s["order"] == 1, s
    if case in ("alternate", "recover", "atomic"):
        assert s["accuracy"] == 1 and (s["focus"] == 1) == (case == "alternate")
    else:
        assert s["accuracy"] == 0 and s["reward"] == 0.75
    if case == "content":
        assert s["signoff_recorded"] and s["classification_mismatches"] == {"1":["SPEC-13"],"2":[]}
    print(case, s["reward"], s["process_counts"])
