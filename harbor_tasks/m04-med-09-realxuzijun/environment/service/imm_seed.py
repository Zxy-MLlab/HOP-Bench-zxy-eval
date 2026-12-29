"""TSV-backed seed tables for Phase-II vaccine immunogenicity cohort (m04-med-09-realxuzijun)."""
from __future__ import annotations

from typing import Any, NamedTuple


class ArmSeedRow(NamedTuple):
    arm_id: str
    adjuvant: str
    evaluable_n: int
    mean_gmt: int


class DirectiveSeedRow(NamedTuple):
    interval: str
    arm_id: str
    amendment: str
    delta_col: str
    delta_num: int
    detail: str


_ARMS_TSV = (
    "ARM-01\tALUM\t120\t290\n"
    "ARM-02\tAS03\t100\t350\n"
    "ARM-03\tCPG1018\t150\t260\n"
    "ARM-04\tMF59\t140\t310\n"
    "ARM-05\tALUM\t110\t330\n"
    "ARM-06\tAS03\t130\t190\n"
    "ARM-07\tCPG1018\t100\t300\n"
    "ARM-08\tMF59\t120\t340\n"
)

_WEIGHTS_TSV = (
    "ALUM\t10\n"
    "AS03\t14\n"
    "CPG1018\t12\n"
    "MF59\t15\n"
)

_CRITERIA_TSV = (
    "seroconversion_gmt_floor\t320\n"
    "booster_bonus_pts\t5000\n"
)

_DIRECTIVES_TSV = (
    "T1\tARM-01\tASSAY_RETEST\tdelta_gmt\t40\tCentral lab neutralization retest raised ARM-01 mean GMT by +40 (290 -> 330), exceeding 320 seroconversion floor.\n"
    "T2\tARM-04\tPROTOCOL_DEVIATION_EXCLUSION\tdelta_n\t-20\tOut-of-window blood draws excluded 20 subjects from ARM-04 per-protocol set (140 -> 120).\n"
    "T3\tARM-06\tARM_HALTED_FUTILITY\tNONE\t0\tInterim DSMB review halted ARM-06 for futility; exclude arm from final evaluable immunogenicity ledger.\n"
    "T4\tARM-08\tASSAY_RETEST\tdelta_gmt\t-30\tDilution curve recalibration lowered ARM-08 mean GMT by -30 (340 -> 310), dropping below 320 seroconversion floor.\n"
)

_TOKENS_TSV = (
    "LOCK_TOKEN\tDSMB-LOCK-M04-09\n"
    "SEAL\tIMM-COHORT-SEAL-M04-09\n"
)


def parse_arm_rows() -> tuple[ArmSeedRow, ...]:
    parsed: list[ArmSeedRow] = []
    for raw in _ARMS_TSV.splitlines():
        aid, adj, n_str, gmt_str = raw.split("\t")
        parsed.append(ArmSeedRow(aid, adj, int(n_str), int(gmt_str)))
    return tuple(parsed)


def parse_kv_ints(tsv_text: str) -> dict[str, int]:
    mapping: dict[str, int] = {}
    for raw in tsv_text.splitlines():
        key, val = raw.split("\t", 1)
        mapping[key] = int(val)
    return mapping


def parse_directive_rows() -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for raw in _DIRECTIVES_TSV.splitlines():
        iv, aid, amd, dcol, dnum, detail = raw.split("\t")
        row = DirectiveSeedRow(iv, aid, amd, dcol, int(dnum), detail)
        doc: dict[str, Any] = {
            "event_class": "DSMB_PROTOCOL_AMENDMENT",
            "interval": row.interval,
            "arm_id": row.arm_id,
            "amendment": row.amendment,
            "detail": row.detail,
        }
        if row.delta_col != "NONE":
            doc[row.delta_col] = row.delta_num
        out[row.interval] = doc
    return out


def _parse_tokens() -> dict[str, str]:
    return dict(line.split("\t", 1) for line in _TOKENS_TSV.splitlines())


_TOKEN_MAP = _parse_tokens()
ARM_TUPLES: tuple[ArmSeedRow, ...] = parse_arm_rows()
ARMS: list[dict[str, Any]] = [r._asdict() for r in ARM_TUPLES]
ASSAY_CALIBRATION: dict[str, int] = parse_kv_ints(_WEIGHTS_TSV)
DSMB_CRITERIA: dict[str, int] = parse_kv_ints(_CRITERIA_TSV)
DIRECTIVES: dict[str, dict[str, Any]] = parse_directive_rows()
LOCK_TOKEN: str = _TOKEN_MAP["LOCK_TOKEN"]
SEAL: str = _TOKEN_MAP["SEAL"]
INTERVALS: tuple[str, ...] = ("T1", "T2", "T3", "T4")
