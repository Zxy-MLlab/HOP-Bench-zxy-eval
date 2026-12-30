# ONC-304 interim database lock

The DSMB needs a single, auditable lock of the trial's serious adverse event (SAE) data before unblinding. Reconcile the eight centers using the local study service at `http://127.0.0.1:8991`. The API contract and the required lock dossier are in [the DSMB protocol](/workspace/public/DSMB_PROTOCOL.md).

Use the signed cutoff feeds and the DSMB's published hold priority to partition the roster. The cutoff decision and the final SAE total answer different questions. A signed safety report arriving in staging can change the count for an eligible site without changing eligibility. A filing receipt confirms only that the batch was accepted.

Do not lock a partial or outdated snapshot. Late reports can arrive while an amendment is being processed. Establish that **every** staged count agrees with the live safety register on the same current revision before committing the one final lock. Archive its receipt and the actual amendment history in `/workspace/dsmb_ae_lock_dossier.json`.
