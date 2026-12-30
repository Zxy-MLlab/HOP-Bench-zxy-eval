"""Regression: corrupted trusted evidence has numeric Harbor rewards and separate diagnostics."""
import json, math, tempfile
from pathlib import Path
import verifier

with tempfile.TemporaryDirectory() as directory:
    out = Path(directory)
    verifier._write_corrupted_evidence_outputs(out, Path(__file__).parents[1].name, "regression")
    reward = json.loads((out / "reward.json").read_text())
    assert reward and all(isinstance(v, (int, float)) and math.isfinite(v) for v in reward.values())
    assert reward["accuracy"] == 0 and not reward["evidence_valid"]
    assert reward["reward"] == sum(reward[k] for k in ("accuracy", "completeness", "order", "focus")) / 4
    assert float((out / "reward.txt").read_text()) == reward["reward"]
    score = json.loads((out / "score.json").read_text())
    assert score["evidence_status"] == "corrupted_jsonl"
print("PASS corrupted-evidence numeric reward schema")
