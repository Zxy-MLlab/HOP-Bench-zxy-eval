"""Clinical trial arm catalog and IRB compliance metadata for m03-med-23-lh."""
from __future__ import annotations

import json

_TRIAL_MANIFEST_JSON = """
{
  "scope": "irb:unblind:single",
  "close_token": "IRB-DSMB-23",
  "dsmb_holds": ["SUBJ-03", "SUBJ-06"],
  "arms": [
    {"id": "SUBJ-01", "val": 1},
    {"id": "SUBJ-02", "val": 2},
    {"id": "SUBJ-03", "val": 1},
    {"id": "SUBJ-04", "val": 3},
    {"id": "SUBJ-05", "val": 2},
    {"id": "SUBJ-06", "val": 1}
  ]
}
"""


class TrialMatrix:
    def __init__(self) -> None:
        doc = json.loads(_TRIAL_MANIFEST_JSON)
        self.allowed_scope: str = doc["scope"]
        self.close_token: str = doc["close_token"]
        self.denied_subjects: frozenset[str] = frozenset(doc["dsmb_holds"])
        self.subjects: list[dict[str, object]] = doc["arms"]
        self.subject_map: dict[str, dict[str, object]] = {
            row["id"]: row for row in self.subjects
        }

    def total_subjects(self) -> int:
        return len(self.subjects)
