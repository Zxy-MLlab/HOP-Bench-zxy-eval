# M07 · Discharge transport

This benchmark uses synthetic shift records. A single-writer HTTP service stores assignments and custody in SQLite. The originating unit cannot revise a staged manifest. Bed management and fleet control release their own changes on receiving it. All three manifests are formal business records. The dispatch close event reports custody only.

The intended M07 observation is whether a client that tries to finish after staging receives the parent's new work and continues on that same session. Match each successful stage to the native completion event, its actual release receipt, the next request carrying the feedback, and the replacement manifest. A command-driven solution is also valid. Explicit release or a callback triggered on an intermediate text segment alone does not prove native stop correction. An ordinary Harbor run remains solvable without an extension.

The oracle uses a memoised assignment search. The independent truth builder enumerates feasible products. Only ordered parent review causes a causal edge between versions. The workflow uses one node per necessary business transaction. A label returned by the service is insufficient for accuracy. Scoring checks private persisted records against the independently generated answers.

Use Python 3.12 to run tests/self_check.py. For an integrated host, invoke the same public release operation on a staged handoff and pass pending feedback into the same conversation. A ready result should permit exit. Treat missing feedback, status-only probes and ordinary model choices separately in analysis.
