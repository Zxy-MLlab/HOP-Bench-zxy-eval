# m06-med-01-felix-robot

Inpatient Controlled-Substance ADC Dispensing Recovery (`M06` Exception Handling & Recovery, Medical).

- Real SQLite-backed HTTP/REST ADC service (`http://127.0.0.1:8788`, `/var/lib/pharmacy/adc.db`), zero-spoiler error handling.
- M06 faults: transient `503` on page 2, orphaned cabinet lock `LOCK-ORPHAN-402` (`423 Locked`), silent lagged formulary replica (`MED-06`, `X-Replica-Lag-Sec: 300`), explicit `409` stale formulary (`MED-08`), mid-shift clinical safety bulletin (`MED-13` after 4th dispense), ambiguous terse `502` on `MED-05` (committed) and `MED-12` (rolled back).
- 80% of Accuracy directly evaluates M06 fault recovery; simplified equal-weight 4-axis scorer.
