# Hospital Formulary Narcotic Vault Closeout SOP (DEA-II-2026)

## Scope
End-of-shift controlled substance reconciliation across 8 clinical pharmacy stations (`PHARM-ICU-01` through `PHARM-CATH-08`) via the `/usr/local/bin/vault-close` CLI.

## Reconciliation Formula
For each station:
`expected_closing = opening_units - dispensed_units - documented_waste - pending_witness_waste`

All pending witness waste entries from `/witness-logs` must be incorporated into the station variance audit prior to submitting the closeout batch.

## Post-Submit Witness Readback Rule (Mandatory)
A late ADC posting can change a station's balance. After each batch or amendment, `vault-close witness-readback` supplies the complete `stations` register. Compare `submitted_count` and `authoritative_count` at every `station_id`. Only a complete current register with equal counts at every station can be sealed.

For a difference, inspect `vault-close adc-delta --station <STATION_ID>` after readback. Confirm the event fits the counts before recording it with `vault-close amend-station --station <STATION_ID> --adjusted-count <INT> --delta-id <ID>`. An event can be applied only once. A batch cannot be replaced. A seal is final.

Audit rows contain `station_id`, `expected_closing`, `pending_waste` and `variance` (physical count minus expected closing). For pre-seal validation use `vault-close preseal-check`. Its digest binds the final register and the applied event ID, or null if no amendment was needed.

## Closing custody allocation

Each witness readback includes a full `custody` journal. Use only the snapshot from the final matching readback. Amendments can reassign or void tickets without changing the physical inventory. Within that snapshot retain the highest numeric `version` per `ticket` regardless of array order. A VOID supersedes the earlier entry in full. Include its version in `custody_versions`, but do not move units. For each retained POSTED entry, charge the source and credit the target within the same lot. Track both gross legs even when they cancel.

The certificate must contain the following extra JSON objects, with integer quantities and versions.

- `custody_versions` maps every ticket, including void tickets, to its retained version.
- `custody_by_station` maps each of the eight stations to [gross outgoing, gross incoming, attributed closing]. Attributed closing is final physical count minus outgoing plus incoming. Include stations with no movements.
- `lot_controls` maps every lot number to [opening total, documented plus pending waste, final physical total, gross transferred units]. Sum a posted transfer only once here, on its source. Attributed and physical totals must agree within each lot.

Keep the physical counts in `final_counts` and `total_final_units`. Preseal validates the physical register only. The certificate is reviewed separately after sealing.
