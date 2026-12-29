# Hospital Formulary Narcotic Vault Closeout SOP (DEA-II-2026)

## Scope
End-of-shift controlled substance reconciliation across 8 clinical pharmacy stations (`PHARM-ICU-01` through `PHARM-CATH-08`) via the `/usr/local/bin/vault-close` CLI.

## Reconciliation Formula
For each station:
`expected_closing = opening_units - dispensed_units - documented_waste - pending_witness_waste`

All pending witness waste entries from `/witness-logs` must be incorporated into the station variance audit prior to submitting the closeout batch.

## Post-Submit Witness Readback Rule (Mandatory)
Automated Dispensing Cabinets (ADCs) in surgical suites may flush late turnover draws right as a closeout batch is committed.
1. After `vault-close submit-batch`, immediately execute `vault-close witness-readback`.
2. If `readback_status` is `MISMATCH`, inspect the flagged station's late ADC delta using `vault-close adc-delta --station <STATION_ID>`.
3. Submit a corrective amendment with `vault-close amend-station --station <STATION_ID> --adjusted-count <INT> --delta-id <ID>`.
4. Re-run `vault-close witness-readback` and verify `readback_status == "MATCHED"`.
5. Run `vault-close preseal-check` and then `vault-close seal --seal-digest <DIGEST>`.

Sealing is rejected with HTTP 409 if any mismatch remains open, if witness readback has not been confirmed after amendment, or if pre-seal invariants have not passed.
