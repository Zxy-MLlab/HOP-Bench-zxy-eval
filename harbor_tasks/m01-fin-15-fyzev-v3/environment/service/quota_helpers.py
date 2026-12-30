"""Domain helper module for m01-fin-15-fyzev-v3."""
TASK_ID = "m01-fin-15-fyzev-v3"
def health_payload() -> dict:
    return {"status": "ok", "task_id": TASK_ID}
