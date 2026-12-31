"""Immutable HSM key catalog and ceremony settings for m03-sec-23-lh."""
from __future__ import annotations

from types import MappingProxyType

_KEY_SPECS: tuple[tuple[str, int], ...] = (
    ("KEY-01", 256),
    ("KEY-02", 256),
    ("KEY-03", 384),
    ("KEY-04", 256),
    ("KEY-05", 512),
)

CEREMONY_SETTINGS = MappingProxyType(
    {
        "required_scope": "kms:rotate:hsm",
        "tamper_quarantine": frozenset(("KEY-02", "KEY-04")),
        "ceremony_seal": "HSM-CEREMONY-23",
    }
)


def key_inventory() -> list[dict[str, object]]:
    return [{"id": kid, "val": bits} for kid, bits in _KEY_SPECS]


def key_index() -> MappingProxyType[str, int]:
    return MappingProxyType(dict(_KEY_SPECS))
