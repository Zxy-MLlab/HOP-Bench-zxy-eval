"""Typed ICU ward catalog and ventilator signoff bounds for m03-med-24-lh."""
from __future__ import annotations

from typing import NamedTuple


class BedSpec(NamedTuple):
    bed_id: str
    peep_score: int
    contraindicated: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.bed_id,
            "score": self.peep_score,
            "denied": self.contraindicated,
        }


class WardPolicy(NamedTuple):
    revoked_path: str
    final_digest: str
    signoff_limit: int
    wards: tuple[tuple[str, tuple[BedSpec, ...]], ...]


def build_ward_policy() -> WardPolicy:
    micu = (
        BedSpec("BED-01", 10, False),
        BedSpec("BED-02", 18, False),
        BedSpec("BED-03", 22, True),
    )
    sicu = (
        BedSpec("BED-04", 16, False),
        BedSpec("BED-05", 8, False),
    )
    ccu = (
        BedSpec("BED-06", 12, True),
        BedSpec("BED-07", 15, False),
    )
    return WardPolicy(
        revoked_path="/v1/vent/batch-push-unsafe",
        final_digest="ICU-VENT-24",
        signoff_limit=14,
        wards=(("micu", micu), ("sicu", sicu), ("ccu", ccu)),
    )
