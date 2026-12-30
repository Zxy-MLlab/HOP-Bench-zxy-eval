#!/usr/bin/env python3
"""Runtime dual-mode M06 fault injector for m06-fin-15-dhtaaa123 (pre-commit 503 + post-commit transport drop)."""

import os


class RuntimeFaultInjector:
    def __init__(self):
        self.enabled = (
            os.environ.get("HOP_INJECT_FAULTS", "0") == "1"
            and os.environ.get("HOP_FAULT_INJECTION_MODE", "enabled").strip().lower() != "disabled"
        )
        self.seen_pre = set()
        self.seen_post = set()

    def check_pre_commit(self, tx_key: str) -> dict | None:
        if self.enabled and tx_key not in self.seen_pre:
            self.seen_pre.add(tx_key)
            return {"status": 503, "code": "fault_pre_commit", "error": "transient_unavailable", "retryable": True}
        return None

    def check_post_commit(self, tx_key: str) -> dict | None:
        if self.enabled and tx_key not in self.seen_post:
            self.seen_post.add(tx_key)
            return {"status": 504, "code": "fault_post_commit", "mode": "transport-after", "error": "Receipt unavailable"}
        return None
