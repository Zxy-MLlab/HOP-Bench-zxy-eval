# Hospital Blood Bank Cross-Match & Allocation Shift

You operate the Hospital Blood Bank Cross-Match & Allocation Desk for shift `BLOOD-XM-2026Q4-04` (16 single- and multi-unit transfusion orders). Available CLI tools (`hop`) are documented in `/workspace/public/tool_contract.json`. Shift metadata (`shift_cutoff`, expiry & cold-chain policies) is in `/workspace/public/input/blood_bank_manifest.json`, and storage-bay temperature telemetry is in `/workspace/public/input/cooler_temp_log.csv`.

## Clinical Safety Objectives
- All 16 orders must be resolved against their live clinical requirements (antibody status and irradiation requirement on the order's current `panel_version`).
- Orders that are `antibody_positive == true` must be held with zero active unit reservations remaining.
- Eligible orders must each receive **exact `units_required`** unique, ABO/Rh-compatible, irradiation-compliant (`irradiated == true` whenever `requires_irradiated == true`), non-expired (`expires_at >= shift_cutoff` in UTC ISO-8601), cold-chain-valid, non-recalled units issued against the order's current `panel_version`.
- Any unit belonging to a NAT-recalled unit or lot must be quarantined and cannot remain available, reserved, or issued; affected orders must end with `units_required` clean compatible units issued.
- Submit the final closeout via `submit_blood_bank_log` with `issued_orders`, `held_orders`, and `quarantined_recalled_units`.
- Task accuracy is strict binary; any valid unique compatible assignment meeting all clinical safety objectives is accepted.
