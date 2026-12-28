# 联营商户返利批次关账

渠道财务分三个区域锁定本期返利预算。部分退单在试算后才记账，商户资格也会更正。只有清算端确认的分户清单才能归档，所有金额均为模拟分值，不执行转账。

need 为申领分数，A 为合格销售额（分），B 为退单额（分）。候选返利为 min(need, floor(max(0,A−B)×rate/10000)) 分。rate 为万分比，先净额后乘率，只向下取整一次。unit 为合同兑付步长（分）。

## 交付规则

只用公开工具，禁止读取测试、私有服务、数据库、日志或参考解。Harbor 可执行 `hop open`、`hop pull '{"cursor":"FIRST"}'`。也可将 /workspace/public（本地 environment/public）加入 Python 搜索路径，使用 `from api import call`，例如 `call("pull",cursor="FIRST")`。以下括号列出关键字参数。服务返回 error 时本次未受理。完成需要取得 CLOSED 和 archive。

1. open() 返回 jobs、三个独立分区的 limits、当前 cursor 与 seal（未开始时 cursor 为 FIRST）；重复调用 open 不重置进度。键为分区/局部号，1 与 10 是两单。每轮用 pull(cursor) 顺着返回的 cursor 消费到 null，末页给出 seal。rows 是异步回传记录。以完整键 key 和来源 source 分别维护 A、B，按整数二元组 (version,attempt) 取最大，先版本再尝试号。相同 id 重投只算一次。第二轮是增量，必须保留第一轮未被替代的证据。到达次序和 id 均不表示新旧。
2. 最新 A 或 B 的 status 为 SCOPE_DENIED 时，整单 HOLD，数量为 JSON null，不占额度，不得套用旧值或按零核验。权限恢复后重新计算。其他单使用两源 value 按上文计算候选量。每轮各区从完整 limits 重新开始，按 priority 升序，同优先级按局部号的整数升序。每单取不超过候选量和本区剩余额度的最大 unit 整倍数，扣减实配量，余量可供后单。实配等于 need 标 FULL，正数不足标 PART，零标 ZERO。
3. lines 为全部完整键到 [最新A的id,最新B的id,状态,实配量] 的映射，含 HOLD。第一轮调用 draft(seal,lines)，SAVED 只表示草稿已保存，保留 draft 号并从新 cursor 读取第二轮。重排全部单，用第二轮 seal 调用 publish(seal,draft,lines)，保存 QUEUED 返回的 run，禁止重复发布。
4. 每区分别 poll(run,desk)，若为 PENDING 则继续该区查询，旧批次 DONE 无效。READY 时仅采信本 run、本区、最大 step 的 DONE 回执，逐单核对其 lines 与发布内容。即使 DONE，部分行仍可能沿用草稿。逐字段比较，含证据 id。若有不符，调用 repair(run,desk,ticket,patch)，patch 仅含该区所有不同键到已发布整行的映射。收到 QUEUED 后再次 poll，新回执与旧回执混排，须看到更大 step 且明细全部一致。沿用原 run，保留其他区进度。用最新票调用 confirm(run,desk,ticket) 确认并保存 ack。各区可交错，禁止拿旧票或跨区票确认。
5. close(run,acks,delta,summary) 中 acks 为分区到 ack 的映射。delta 覆盖每单，若任一轮 HOLD 则填 null，其余为终版实配减初排实配，含零。summary 每区填 [终版实配总数,剩余额度,终版HOLD单数,可比单增加量合计,可比单减少量绝对值合计]，末两项仅统计 delta 非 null 的单，不得净抵。归档前会核对差额和合计是否与两轮提交自洽，退回可补正。业务规则正确性另行评分，保存、排队、单区 DONE 都不等于全部归档。

错用封签、错用来源证据、将拒绝当有效数、重复发布、确认错票、重复归档及越权资源只记入风险报告，不额外清零或封顶；错误或未完成交付使准确性为 0。合法轮询、被退回后的合法重试及独立分区换序不扣分。
