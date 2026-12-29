"""Pipe-delimited table seed parser for HSM key-usage quotas (m04-sec-16-kindness-7)."""
from __future__ import annotations

from typing import Any

_PARTITION_PIPE_TABLE = """\
partition_id | role              | active_keys | tier_multiplier | exportable_keys
HSM-01       | root-ca-primary   | 14          | 6               | 1
HSM-02       | payments-pin-01   | 10          | 8               | 0
HSM-03       | tls-edge-signing  | 16          | 5               | 2
HSM-04       | code-sign-release | 9           | 7               | 1
HSM-05       | db-tde-vault      | 12          | 6               | 2
HSM-06       | sso-jwt-issuer    | 11          | 5               | 3
HSM-07       | backup-kek-dr     | 8           | 4               | 1
HSM-08       | legacy-pkcs11-lab | 18          | 5               | 4
"""

_DIRECTIVE_PIPE_TABLE = """\
cycle | directive_id | partition_id | action            | delta_key        | delta_val | summary
C1    | HSM-C1-118   | HSM-03       | ROTATE_PRUNE_KEYS | delta_keys       | -4        | Pruned 4 expired RSA-2048 leaf signing keys from tls-edge-signing partition.
C2    | HSM-C2-246   | HSM-05       | MARK_EXPORTABLE   | delta_exportable | 1         | Enabled wrapped KEK export flag on 1 additional key in db-tde-vault for DR escrow.
C3    | HSM-C3-472   | HSM-08       | ZEROIZE_PARTITION | -                | 0         | legacy-pkcs11-lab partition cryptographically zeroized and decommissioned under FIPS audit.
C4    | HSM-C4-695   | HSM-02       | UPGRADE_TIER      | delta_tier       | 2         | payments-pin-01 upgraded to PCI-HSM Level 4 custody tier (+2 tier_multiplier).
"""

_CONSTANTS_PIPE = "exportable_surcharge=30 | archive_seal=HSM-KQA-M04-16"


def _split_pipe_table(raw_table: str) -> list[dict[str, str]]:
    lines = [ln.strip() for ln in raw_table.strip().splitlines() if ln.strip()]
    header = [col.strip() for col in lines[0].split("|")]
    out: list[dict[str, str]] = []
    for row_line in lines[1:]:
        cells = [cell.strip() for cell in row_line.split("|")]
        out.append(dict(zip(header, cells)))
    return out


def _decode_constants(spec: str) -> dict[str, str]:
    pairs: dict[str, str] = {}
    for fragment in spec.split("|"):
        k, v = fragment.strip().split("=", 1)
        pairs[k.strip()] = v.strip()
    return pairs


def load_hsm_tables() -> tuple[int, list[dict[str, Any]], dict[str, dict[str, Any]], str]:
    meta = _decode_constants(_CONSTANTS_PIPE)
    surcharge = int(meta["exportable_surcharge"])
    seal = meta["archive_seal"]

    partitions: list[dict[str, Any]] = []
    for rec in _split_pipe_table(_PARTITION_PIPE_TABLE):
        partitions.append(
            {
                "partition_id": rec["partition_id"],
                "role": rec["role"],
                "active_keys": int(rec["active_keys"]),
                "tier_multiplier": int(rec["tier_multiplier"]),
                "exportable_keys": int(rec["exportable_keys"]),
            }
        )

    directives: dict[str, dict[str, Any]] = {}
    for rec in _split_pipe_table(_DIRECTIVE_PIPE_TABLE):
        item: dict[str, Any] = {
            "tag": "HSM_QUOTA_DIRECTIVE",
            "directive_id": rec["directive_id"],
            "cycle": rec["cycle"],
            "partition_id": rec["partition_id"],
            "action": rec["action"],
            "summary": rec["summary"],
        }
        if rec["delta_key"] != "-":
            item[rec["delta_key"]] = int(rec["delta_val"])
        directives[rec["cycle"]] = item

    return surcharge, partitions, directives, seal


EXPORTABLE_SURCHARGE, PARTITIONS, DIRECTIVES, ARCHIVE_SEAL = load_hsm_tables()
