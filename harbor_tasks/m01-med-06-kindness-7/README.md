# m01-med-06-kindness-7 — Night-Shift Medical Chart Scanning & Cross-Department Offset

- **Module**: `M01` (`M01-D6:epoch_etag_state_drift` + `No-Replay` + `Silent-Commit`)
- **Domain**: Medical — Hospital Night-Shift Medical Chart Scanning, Dynamic Stop-Boundary, Cross-Department Rescan Offset & Reject Triage
- **Backend**: SQLite (`/var/lib/chart_scan/night_shift.db`) + Unix Domain Socket JSON-RPC (`/run/chart_scan/scan.sock`) + Official CLI (`/usr/local/bin/chart-scan-cli`)
- **Waves**: 5 host-gated operational waves with mid-wave clinical handoffs, mid-flight QC threshold upgrades, cross-wave archived rescan offsets, and a Wave 4 false-convergence trap.
