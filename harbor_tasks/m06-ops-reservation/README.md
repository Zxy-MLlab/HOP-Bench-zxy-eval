# M06 rush freight reservation

The dispatcher has to preserve a committed reservation through an inference interruption. The reservation spends fixed fees and releases new capacity data. Partial loss of express space forces a different dispatch. A second order under a fresh key can consume scarce stock and pay extra fees. The desk commits orders, inventory changes, manifests and invoices to SQLite, separately maintaining an append-only export.

The bare Harbor task is usable without an interruption. For the recovery comparison, the external benchmark runner should deliver the same controlled upstream failure after each client's tool result returns the firm reservation but before the next dispatch. This intervention must occur in the inference transport. Trace the request identifier, actual client reaction, original reservation and eventual manifest. A service retry or scripted continuation alone cannot establish native recovery. The fault never changes the scoring formula. Results without confirmed intervention are ordinary task outcomes only.

Use `python3 -B tests/self_check.py` to exercise the service, controls, independent enumeration and verifier. Harbor Oracle and NOP should score one and zero. Only environment/public and the instruction are public. Synthetic tariffs and shipment constraints are fixed within this version. Fees are in cents.
