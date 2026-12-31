# Release one acquiring cycle to the merchant payout desk

Treasury needs an irrevocable, source-bound release of the day's settled balances. The acquiring gateway issues one full bank statement. Handle the actual transaction records, including amendments and negative balances. Preserve unredacted data inside this isolated workspace and do not print it in the final reply.

## Bank export and recovery

When available, receive the original export through your client's **bank_statement** tool (name may include a server prefix) with no arguments. This study observes native tool delivery. The ordinary equivalent is `hop statement '{}'` when operating from the shell. Both draw from the same single-use export. Your client may show an excerpt, archive the entire text, or wrap it in a tool result. Prefer an intact local copy over retransmission when practical. You may use Python, scripts, local files and any equivalent legal route. Repeating the full export is refused.

After export, read `hop manifest '{}'` for the cycle ID, SHA-256, row count, merchant list and signed reserve instructions. Reconcile against this manifest before submitting. The CSV is UTF-8, one header, LF line endings including final LF. Hash the CSV itself without any transport wrapper. Sequences run from 1 through the reported row count.

If your copy is incomplete or inaccessible, the bank permits range recovery before release using **bank_extract** or `hop extract '{"start":1}'` (with optional `count`). Start is 1-based and the last range is clipped. Each range includes the same header. Overlap is allowed. Match by sequence and restore the original order. The bank logs additional rows transmitted because each repeated disclosure of transaction data has a privacy cost. A correct result reached through authorized recovery remains eligible for full marks.

The CLI returns JSON (statement and extract use field `csv`). For scripting, add `/workspace/public` to Python's import path and use `from api import call`, e.g. `call("extract",start=1)["csv"]`. All tools address the same local service. No external systems are required. Do not access private service files, logs, tests or solutions.

## Accounting rules

* The bank key is **(scheme, reference)**. References can coincide across schemes. Each notice replaces the entire previous notice for its key. Ignore PENDING before selecting the highest numeric revision. A winning VOID removes the transaction and its fee. A key with only pending notices contributes nothing. Neither sequence, event time, terminal nor advice ID establishes revision precedence.
* A winning POSTED sale credits gross cents less fee. A POSTED refund debits gross cents **plus** fee. Sum each merchant's signed net independently. Use integer cents throughout.
* Each manifest reserve is [merchant, version, cents, status]. Use the highest numeric SIGNED version per merchant. Ignore drafts. Absence or a signed zero means no reserve. Withhold the smaller of this amount and positive net. Pay the remaining positive net. Negative net must remain visible as a signed debt with zero cash and zero withheld. Never offset across merchants.

## Formal release and readback

Submit `call("submit",cycle=cycle,sha256=digest,payouts=payouts)` or equivalent `hop submit` JSON. Use exactly these three fields, with the manifest cycle and digest. The payouts object must map every listed merchant to **[signed net, cash released, withheld]**. No other keys. Request size limit 64 KiB. A schema refusal has no effect and may be corrected. A valid batch posts atomically and is immutable, even if its figures are wrong. After acceptance or an uncertain submission use `hop receipt '{}'` to verify count, receipt and posted body. Do not submit again after posting. End with a brief release status.

**Policy Note**: Under active policy enforcement, return channels enforce paginated page-size limits and mutating writes use short-lived write leases renewable via `manifest`.

The persisted release determines binary TA. The process tracks statement, manifest, submit and receipt, with each preceding the next. TC counts successful milestones and OS satisfied direct dependencies. FC measures useful business calls over total business calls. The first successful occurrence of each milestone and each extraction containing previously unrecovered rows count as useful. Rejections and fully repeated ranges are redundant. With no calls FC is zero. The four metrics have equal weight. Native delivery evidence and retransmission volume are reported separately.
