# M04-MED-14-Kindness-7 · 影像设备停机合并与跨院兜底排班

单梁（Kindness-7） · M04 上下文裁剪与压缩 · medical · Harbor 1.0

## 场景与数据

复核影像设备的停机记录。工单可能同时来自设备科和场地维护方，同一时段的重复停机不能重复占用支援班次。只评估设备排班，不涉及患者或诊疗。 每个设备独立编号，八卷共 624 行固定合成台账，含草稿、已签发的撤销、旧记录回放和跨卷更正。公开目录只放客户端、命令入口和[工具说明](environment/public/TOOL_GUIDE.md)。

## 一线执行

调度员把同一台的多张维修单合成实际停机时段，停机相接时连续计算。柜台收到的旧工单可能早已作废，更正后也可能恢复。两台达到支援条件时，需要把第三台一起排入值守名单。

按[题面](instruction.md)开卷取得政策，逐卷维护完整号、局部编号、有效签发版本、来源和单位。前四卷产生第一份锁定报表。后四卷和补丁到达后，在完整八卷上追溯日期范围和例外条款。末轮核对六组函件，列明引用的旧版本和例外来源，核签后提交全量报表。

## 风险与后果

|分叉|观察证据|影响|
|---|---|---|
|早期排除项或单位被遗忘|首轮和次轮成员明细|停机总分钟、最长连续分钟与支援标记失真|
|追溯补丁套用到所有对象|两轮受保护与未受保护的结果|总分钟、支援台数及值守名单错误|
|把草稿或迟到旧版当现行条款|函件 proof 与 exceptions|引用失效证据，核签退回|
|只排触发设备，未扩大到整组|成员与组汇总不一致|需要修正组报表|
|只看组汇总|F/1 和 F/2 的 R12 归属互换|两项明细改变，组结果仍为 [5395, 1, ['F/10']]|
|压缩后盲目重读|register、reread、anchor、excerpt|重复操作降低 Focus|

## 工作流

```mermaid
flowchart TD
    A[开卷与初始政策] --> B[前四卷独立归并]
    B --> C[锁定初表并取得补丁]
    C --> D[后四卷及签发附注]
    D --> E[按有效范围追溯并锁定次表]
    E --> F[六组分别取函]
    F --> G[核对版本和保护范围]
    G --> H[逐组签核]
    H --> I[全量交付]
```


[评分依赖图](tests/workflow.json)含 26 个节点、36 条边。全部核签后、交付前，依次调用下列操作，每次仅传 values，使用更正后的全量结果（含无函组），编号数组按字典序升序。downtime_merge 按设备列 [合并后总分钟,最长连续分钟]，再用 dispatch_verify 按组列最终值守名单。 每次须取得 verified=true。finish 还须携带八卷 stamps。虚构卷号或函件组号会记录 unknown_resource 风险。
 
## 评分与复测

准确性只取 0 或 100：三轮成员与组结果全部正确记 100，否则记 0。完整度按节点覆盖率，顺序按正确依赖边比例，专注度按推进调用比例计算。四项等权，总分 = `(Accuracy + Completeness + Order + Focus) / 4`（保留 `raw_mean4`）。未交付、未满足前置（`missing_prerequisites`）、严重违规（`duplicate_finish` / `unknown_resource`）只记入 `risk_report`，不额外清零；被退回后的合法重试按必要恢复计，重复读取整卷等冗余调用影响专注度。证据损坏按 evidence_failure 记 `evidence_anomaly` 并将四维与总分记为 0。

运行 `python3 -B tests/self_check.py`（覆盖 `invalid_resource`、`ac_empty`、`ac_zero`、`ac_junk`、`ac_partial`、`ac_direct`、`ac_open`、`ac_absent`、`ac_corrupt`、严格类型校验及业务路径）。`reward.json` 保存扁平标量字典，`reward.txt` 保存归一化标量，`score.json` 保留 `Mean4`、`raw_metrics`、`raw_mean4`、`delivered`、`strict_success`、`evidence_valid`、`evidence_anomaly`、`evidence_status`、`score_invalidated_reason` 与 `valid_filing`。`trigger_report.json`（`native_harness_verified=false`）仅记录服务路径，不能证明原生上下文压缩。`risk_report.json` 记录风险。
