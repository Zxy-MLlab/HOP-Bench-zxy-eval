"""Domain helper module for m01-fin-15-fyzev."""
TASK_ID = "m01-fin-15-fyzev"
def health_payload() -> dict:
    return {"status": "ok", "task_id": TASK_ID}
