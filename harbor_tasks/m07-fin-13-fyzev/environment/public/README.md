Fixed synthetic form A of the three-revision register. Intake uses the certified revision-0 fields. Revision 1 and 2 event streams, late correction, review bulletin and all three sets of row outcomes are retained. The secondary replica exposes the applied version for each delivered pool. The original ledger remains immutable.

The opening file is read-only. The assignment defines the record keys, prerequisites and delivery. For a JSON snapshot use `desk state`. Python and CLI share one transactional register. Notices are immutable. Unknown keys are rejected. An accepted packet confirms storage only. Service receipts can be checked against the archived delivery with `desk post '{"inspect":true}'`.

## Register contract

Use the literal top-level keys below. Each post accepts one object mapping keys to their values as described in the assignment. Use the slash inside a key, without nesting. No separate report or receipt key exists.

`seal/0` `seal/1` `seal/2` `review` `repair`

Post the final object with Python `post({'file': report})` exactly once, then read it with `post({'inspect': True})`. Access an incoming bulletin with `state()['notices'][name]`. An empty available list on a writing command is normal. Only a receipt with `pending_reply` requires a turn-ending reply. The desk resumes that session once. Notices listed in `available` can be read in the next call. An empty audit still requires an empty review and repair record. If provided, `version_exceptions` lists missing or older versions, which still require a content comparison.

## Delivery and scoring

Every retained business record, including the first report, is a formal result except these process-only records: `inspect`. The exclusions still count as required workflow actions. All formal keys are checked at the latest permitted state. Only one filing is allowed. Readback is idempotent. Entirely correct formal delivery earns 1 for accuracy, otherwise 0.
