# Reconcile a fleet dispatch hold register

A maintenance desk needs a dispatch list after a late policy revision. This is a
fictional exercise, not operational flight guidance. Work in /workspace. Read
TOOL_GUIDE.md and archive/policy.json. Use any local tools, notes or scripts.

The optional Python reader in /workspace lets you process the entire export
in one script. Use `from flight_sources import load` and
`policy, docs, signals, registry = load()`. For each tail k in docs, the
raw records are docs[k]["signed_log"] (unit and entries with flight, revision,
amount), docs[k]["signed_adjustment"] (reading), docs[k]["operator_claim"]
(filed) and docs[k]["worksheets"] (list). signals[k] is the signal code. The registry
maps filed claims to their exact status strings. All revisions are included.

1. Reconcile each archive/FLT-*.json with signals.csv and registry.csv. Use the
   signed_log entries only. Within each tail retain the greatest numeric revision per
   flight and sum amount in the log unit. Convert flight_hours at the opening
   rate before adding
   signed_adjustment in flight_cycles. Ignore worksheet estimates. Check every
   filed operator claim in the registry. Record its registry status or NONE if
   no claim. Only the opening exempt_status waives a cycle-based hold.
   At or above threshold_cycles an unwaived aircraft is held. Separately, a signal
   equal to mandatory_alert imposes a temporary hold until explicitly withdrawn.
   No other signal is binding. Save intake(id,net_cycles,waiver,hold_v1) for each
   aircraft. The waiver TEXT column takes the exact registry status code
   (including an expired claim) or the literal NONE for no claim. Only
   hold_v1 is a boolean. These preliminary decisions do not yet dispatch a hold. Commit.
2. Read bulletin.body for r2. This is a change to dispatch authority. The
   signed measurements and claim registry have not changed. You can reuse
   your committed intake values for net_cycles and waiver. A new calculation
   or a second intake is not required. Acknowledge the published patch with
   acknowledgement(id,policy_version), using its patch_id as id. Apply retract_alerts
   only to the specified signals. Retain independent cycle and waiver rules.
   Apply reassign_units as replacements in the opening review roster.
   Record disposition(id,held) for **every** tail under the acknowledged policy.
   This is the operating dispatch list, including explicit releases.
3. Once decisions are recorded, write cascade(id,held_docs,triggered) with id fleet,
   the actual text array of held IDs and whether the number of distinct review
   units they represent under the revised roster reaches cluster_min.
   A dependency may be satisfied in the same atomic transaction. Independent tails
   have no relative order.
4. File one JSON object in filing.report after the fleet review. Exact keys are
   task_id (opening ID), policy_version, patch_id, held_docs, valid_waiver_doc
   (the single active claim), retracted_doc_excluded (the one tail whose withdrawn
   alert leaves no independent ground for a hold) and cascade_triggered (boolean). Lists are unordered with no duplicates.
   Each tail decision is checked against live dispatch. The six other fields are
   checked individually, including consistency with the acknowledgement and cascade.


In a two-turn desk session, stop after step 1 and report your initial receipt.
The desk publishes r2 only after your first reply. Do not query r2 or start
steps 2–4 during turn one. You will receive the bulletin in this same session.
In a single-session shell without a desk messenger, use the identical r2 record
from the database. Only accepted ledger writes and the filed report count.

## Standing policy supplied at opening

This policy applies throughout, except where the published bulletin explicitly
replaces a term. The public archive also retains a copy. You may re-read it or
write your own notes. The client supplies the source export at opening or with
the first terminal receipt. A client restarting its working context at the handoff can reopen the same
source attachment. Identical data is available in the archive for scripts.
The operating system of record is the local PostgreSQL database desk. Connect via
psql or psycopg as agent. Read TOOL_GUIDE.md for transaction details. Submit the
initial register in its own transaction and wait for bulletin r2 before further
business writes.

{
  "task_id": "M04-SEC-14",
  "version": "v1",
  "docs": [
    "FLT-801",
    "FLT-802",
    "FLT-803",
    "FLT-804",
    "FLT-805",
    "FLT-806",
    "FLT-807",
    "FLT-808"
  ],
  "cycles_per_flight_hour": 0.5,
  "threshold_cycles": 50,
  "mandatory_alert": "EARLY_ALERT_V1",
  "exempt_status": "ACTIVE_SIGNED",
  "cluster_min": 3,
  "review_units": {
    "FLT-801": "SOUTH",
    "FLT-802": "WEST",
    "FLT-803": "WEST",
    "FLT-804": "NORTH",
    "FLT-805": "NORTH",
    "FLT-806": "SOUTH",
    "FLT-807": "EAST",
    "FLT-808": "EAST"
  },
  "cluster_rule": "The cluster review threshold counts distinct review units represented by held aircraft. Use the roster in force at dispatch, including any transfers."
}

Delivery accuracy is binary. A complete, correct submission earns 1. Any
wrong, missing or additional result earns 0. The other three metrics retain
independent credit. All four have equal weight. See TOOL_GUIDE.md.
