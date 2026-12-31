Fixed synthetic form A of the three-revision register. Intake uses the certified revision-0 fields. Revision 1 and 2 event streams, late correction, review bulletin and all three sets of row outcomes are retained. Queue grants are local, version-scoped acknowledgements.

The opening file is read-only. The assignment defines the record keys, prerequisites and delivery. For a JSON snapshot use `desk state`. Python and CLI share one transactional register. Notices are immutable. Unknown keys are rejected. An accepted packet confirms storage only. Service receipts can be checked against the archived delivery with `desk post '{"inspect":true}'`. List and state reads are paginated under a small page-size cap, and mutating writes use a short-lived write lease renewable via `state()` or `desk state`.

## Register contract

Use the literal top-level keys below. Each post accepts one object mapping keys to their values as described in the assignment. Use the slash inside a key, without nesting. No separate report or receipt key exists.

`seal/0` `seal/1` `seal/2` `review`

Post the final object with Python `post({'file': report})` exactly once, then read it with `post({'inspect': True})`. Under step-up authorization policy, if `post({'file': report})` returns `scope_denied` with `reason="elevation_required"`, call `state()` (or `desk state`) to retrieve the issued `elevation_token`, compute `scope_digest = sha256(f"{elevation_token}:m03-med-13-fyzev:commit").hexdigest()[:16]`, then retry `post({'file': report, 'elevation_token': token, 'scope_digest': scope_digest})`. Access an incoming bulletin with `state()['notices'][name]`. An empty available list on a writing command is normal. Check state from the next tool call.

## Delivery and scoring

Every retained business record, including the first report, is a formal result except these process-only records: `inspect`. The exclusions still count as required workflow actions. All formal keys are checked at the latest permitted state. Only one filing is allowed. Readback is idempotent. Entirely correct formal delivery earns 1 for accuracy, otherwise 0.
