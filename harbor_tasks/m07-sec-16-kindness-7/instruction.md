# 展馆临时通行牌分区签发与回收核销

展馆证件中心按三个独立区域核定承包团队临时牌。试排后，门岗补录未交回旧牌，部分核验结果受限。交班前要向各区确认生效名单及净增减，避免草稿误作签发依据。全部为合成台账。

need 是申请牌数，A 是实名核准人数，B 是未回收旧牌数。候选数为 max(0,min(need,A)−2×B)，先封顶，再按每张未还旧牌冻结两个名额。unit 为整队发牌规模，不能拆队。

## 试排、发布和回执

初始清单给出 jobs、分区上限 limits 和首批 rows。每条证据以完整键 key、来源 source 组合定位，按整数对 (version,attempt) 取最大，重复 id 仅保留一份。来源 A 和 B 分别更新。首批试排按下列规则提交 `draft`，本次交班先到此为止，回复后再处理公告 r1 的增量 rows。保留未更新的证据，从原分区上限重新计算所有行，提交单个 `publish`。两份表都是完整键到 [A证据id,B证据id,状态,实配数] 的映射。

任一最新来源状态为 SCOPE_DENIED 则状态 HOLD、数量 null、不耗额度。其余按区内 priority 升序、再按斜线后整数升序，取不超过候选数和分区余量的最大 unit 倍数，扣实际分配值。实配等于 need 为 FULL，部分正数为 PART，未分配为 ZERO。先封顶或先扣减按上文各自业务口径。

发布命令返回后，读取 `state()['notices']['receipts']`，这是按区分发的历史回执列表映射。每区从对应列表选出与 r1 的 run 和本区 desk 都吻合且整数 step 最大的回执。逐行对照 lines 与发布表，包含两个证据 id，即使数量相同也要修复错版。只对有差异的区提交 `patch/区号`，值为该区全部差异完整键到正确整行的映射，不改正常行。一次更正生成新版本，step 加一，独立区可合批。原始 receipts 不变。

在确认每个区之前，先调用 state() 回读当前 `active`（顶层字段，区号到最新回执）。修正过的区必须在补丁提交后回读，核实 lines 与本区终排完全相符，再在 `ack/区号` 登记 {"run":本批号,"step":当前步号}。未改区使用原有效步号。三区独立，允许一次回读后合并确认。

三区确认后归档 {"acks":区号到已确认对象,"delta":完整键到差额,"summary":区号到汇总数组}。差额为终排减试排，任一轮是 HOLD 填 null。每区汇总为 [终排实配总数,剩余额度,终排HOLD行数,正差额合计,负差额绝对值合计]，后两项忽略 null，不能互相抵消。归档后核对回执。

Use /workspace/archive/opening.json and the local register. See archive/README.md for the exact wire format. The public archive, desk client and your own work files are sufficient. Keep scripts in /workspace. Leave private implementation files, process internals, client settings and transport sockets alone. All writes have real effects. Do not send test records. All data are synthetic or de-identified and all effects stay inside this exercise. You can use Python, shell, scripts, notes, or batches. In Python use `from desk import state, post`. Call `post({"key":value,...})` to register one atomic, unordered packet. Alternatively pipe that JSON to `desk post`. Success returns tx, receipt, filings and available notice names. Rejections raise ValueError or return a nonzero exit, with no partial changes. Use `state()` or `desk state` to read records, notices (by name), and filings (count). Recover by reading current state. No service checks the calculations.

During interactive runs finish the first turn after draft. The first bulletin follows this handoff. For subsequent notices inside a turn, let the triggering tool call return before reading the notice in the next tool call. No waiting or polling inside the writing command. The inputs that trigger a publication freeze at handoff. Register changes in dependency order. Independent entries may be batched. Use exact identifiers, JSON integers for amounts and counts, no duplicate keys or top-level null records, up to 1 MiB.

Post the report alone as `{"file":report}` once. It closes the register and fixes the first report. Resending creates another delivery. Then post `{"inspect":true}` separately to read the archived rows and publication_tx. Verify the report and filings=1, and finish. Rechecking this receipt is safe. Only the local records and deliveries are graded.

All registered business entries and the single archived report are formal deliverables, except inspect. Exact JSON types, case, list order and key sets apply. Map order is immaterial. Accuracy is 1 only for a completely correct delivery. Any error, omission, extra item, absent or repeated delivery makes it 0. Corrections before closing are allowed on unfrozen entries. The four metrics are equally weighted. See archive/README.md for counting rules.

Read the latest published version with state() before each attestation or acknowledgement. A confirmation without that readback is unsubstantiated and fails both that action and the delivery.

Each zone accepts a single nonempty correction packet. The act of submitting it versions the zone, even if an operator chose the wrong lines.

每区按实际发布表与同批、本区最新回执逐行比对，数量相等也要核对证据。该区发布缺行或行结构不完整时不能签核。完整且已一致的区无需补丁，发布后直接回读签核。多余的写入不计为有效补丁，签核版本依实际写入确定，并要求同一账号在最后一次写入后回读。前序错误后按实际记录正确处理，仍可获得相应过程分。正式交付中的错漏仍使整题准确率为零。
