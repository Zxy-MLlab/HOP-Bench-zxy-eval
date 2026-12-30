"""Exercise process ratios independently of outcome and violations."""
from pathlib import Path
import tempfile
import json
import math
from runtime.core import evaluate_run


def score(order, violations):
    records = []
    for fact in order:
        records.append(dict(event_type="state_change", semantic_action="fact_achieved",
                            data={"fact": fact}))
    for useful in [True, True, False]:
        records.append(dict(event_type="tool_result", data={"useful": useful}))
    records.append(dict(event_type="terminate", data={"critical_failures": violations}))
    workflow = {"required": {"test": ["a", "b", "c"]},
                "order": {"test": [["a", "b"], ["a", "c"]]}}
    with tempfile.TemporaryDirectory() as path:
        trace = Path(path) / "normalized_trace.jsonl"
        trace.write_text("".join(json.dumps(dict(row, seq=i)) + chr(10)
                                 for i, row in enumerate(records, 1)))
        return evaluate_run(path, workflow, {"deliverable":{"x": 1}}, "test")


for sequence, tc, os in [("abc", 1, 1), ("acb", 1, 1), ("bac", 1, .5), ("ab", 2/3, .5)]:
    for violations in [[], [{"code":"declined"}] * 5]:
        result = score(sequence, violations)
        assert result["Accuracy"] == 0
        assert math.isclose(result["Completeness"], tc*100)
        assert math.isclose(result["Order"], os*100)
        assert math.isclose(result["Focus"], 200/3)
        assert math.isclose(result["Mean4"], 25*(tc+os+2/3))
print("PASS independent process ratios, legal permutations, inversion, omission and violations")
