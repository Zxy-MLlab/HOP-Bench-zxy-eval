# Operations Interface

Call `hop <op>` with one JSON object as `argv[2]` or via stdin (omit for parameterless ops). Full schemas are in `/workspace/public/tool_contract.json`.

| Operation | Arguments | Behavior |
| --- | --- | --- |
| `open` | `{}` | Return job brief (`job`, `record_cutoff_utc`, `scope`, `banks`, `deliverable_keys`). |
| `start` | `{}` | Issue the initial registration snapshot request. |
| `retry` | `{"job": str}` | Re-issue a timed-out job; returns `pending` queued completions. |
| `receive` | `{}` | Drain one queued completion message (`id`, `job`, `attempt`, `snapshot`). |
| `resolve` | `{"id": str, "action": "adopt"\|"quarantine"}` | Record disposition for a received snapshot message. Editable prior to publication. |
| `custody` | `{"bank": str}` | Return live record-date custody freeze status per account for the bank. |
| `stage` | `{"id": str, "units": {str: int}, "held": [str]}` | Submit the initial conversion register revision (`rev=1`). |
| `inspect` | `{"rev": int}` | Read back persisted register state for `rev` (`units`, `held`, `source_id`, `version`). |
| `replace` | `{"rev": int, "units": {str: int}, "held": [str]}` | Replace the latest unpublished revision `rev`, creating `rev + 1`. |
| `publish` | `{"rev": int}` | Permanently seal revision `rev` as the closing register. |
| `submit` | `{"report": {...}}` | Seal the final close report once after publication. |
