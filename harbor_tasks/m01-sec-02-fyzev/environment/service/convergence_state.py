"""Domain helper module for m01-sec-02-fyzev."""
TASK_ID = "m01-sec-02-fyzev"
def health_payload() -> dict:
    return {"status": "ok", "task_id": TASK_ID}
