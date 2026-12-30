# `img-stream` CLI Reference

- `img-stream policy` — returns `layer_weight` and canonical sprint list (`SP1..SP4`).
- `img-stream repos` — returns the 8 baseline container repositories (`repo_id`, `registry`, `critical_cves`, `waiver_days`, `unpatched_layers`).
- `img-stream stream-sprint <SP1|SP2|SP3|SP4>` — streams SBOM/Trivy events with one embedded `WAIVER_DIRECTIVE`.
- `img-stream ack-sprint <SP1|SP2|SP3|SP4> --waiver-id <id>` — acknowledges the extracted `waiver_id` on the daemon.
- `img-stream verify-waivers --total <int> --active <csv>` — records reconciled active repositories and total waiver exposure.
- `img-stream seal-audit --total <int>` — seals the waiver audit and returns `audit_seal`.
