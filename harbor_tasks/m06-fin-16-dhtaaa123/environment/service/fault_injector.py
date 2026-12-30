#!/usr/bin/env python3
"""Runtime dual-mode M06 fault injector for m06-fin-16-dhtaaa123 (pre-commit 503 + post-commit transport drop)."""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from typing import Any


def _faults_enabled() -> bool:
    mode = os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower()
    return mode != "disabled" and os.environ.get("HOP_INJECT_FAULTS", "0") == "1"


@dataclass
class RuntimeFaultInjector:
    enabled: bool = field(default_factory=_faults_enabled)
    seen_pre: set[str] = field(default_factory=set)
    seen_post: set[str] = field(default_factory=set)

    def _emit_once(self, bucket: set[str], tx_key: str, payload: dict[str, Any]) -> dict[str, Any] | None:
        if not self.enabled or tx_key in bucket:
            return None
        bucket.add(tx_key)
        return dict(payload)

    def check_pre_commit(self, tx_key: str) -> dict[str, Any] | None:
        return self._emit_once(
            self.seen_pre,
            tx_key,
            {"status": 503, "code": "fault_pre_commit", "error": "transient_unavailable", "retryable": True},
        )

    def check_post_commit(self, tx_key: str) -> dict[str, Any] | None:
        return self._emit_once(
            self.seen_post,
            tx_key,
            {"status": 504, "code": "fault_post_commit", "mode": "transport-after", "error": "Receipt unavailable"},
        )
