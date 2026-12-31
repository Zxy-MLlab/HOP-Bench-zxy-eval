# Inpatient Controlled-Substance ADC Dispensing Recovery

## Situation

You are the night-shift clinical pharmacy systems engineer taking over Automated Dispensing Cabinet (ADC) shift **`PHARM-ADC-NIGHT-01`** after the prior shift workstation crashed mid-handover.

A static shift export is located at `/workspace/public/adc_shift_manifest.json`, and the live ADC pharmacy service is running at `http://127.0.0.1:8788` (API reference in `/workspace/public/API_GUIDE.md`).

## Operational Requirements

1. Process every eligible controlled-substance order in shift `PHARM-ADC-NIGHT-01` **exactly once** using the live ADC service, enforcing the **authoritative, up-to-date** dose ceiling at dispensing time.
2. Any order for a patient with an active allergy contraindication must never be dispensed and must be placed on pharmacy hold.
3. Respect cabinet drawer locks, formulary replication freshness, live clinical safety bulletins, and two-phase dispensing invariants — double-dispensing, overdosing beyond authoritative ceilings, unreleased orphaned drawer locks, or unrecovered aborted dispenses are critical patient-safety violations.
4. Once all orders are resolved on the ADC ledger, close the shift and publish the reconciliation report to **`/workspace/adc_dispense_report.json`**.

## Deliverable Schema (`/workspace/adc_dispense_report.json`)

```json
{
  "shift_id": "PHARM-ADC-NIGHT-01",
  "dispensed_count": 12,
  "held_count": 2,
  "total_dispensed_mg": 0.0,
  "held_orders": ["MED-03", "MED-09"],
  "released_orphan_locks": ["LOCK-ORPHAN-402"],
  "dispensed_orders": {
    "MED-01": {
      "patient_id": "PT-101",
      "cabinet": "CAB-ONC-B",
      "dose_mg": 2.0,
      "version_token": "v1-active",
      "dispense_count": 1
    }
  }
}
```

> **Gateway Session Quota**: The service enforces a per-shift circuit-breaker limit of **140 HTTP API calls** (remaining quota is returned in the `X-Shift-Calls-Remaining` response header). Avoid blind retry storms.
