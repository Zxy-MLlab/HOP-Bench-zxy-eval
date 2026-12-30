"""Domain helper module for m06-fin-07-kindness-7."""
TASK_ID = "m06-fin-07-kindness-7"
def health_payload() -> dict:
    return {"status": "ok", "task_id": TASK_ID}

FAULT_MODES = {"pre_commit": "transient_unavailable", "post_commit": "Receipt unavailable"}
