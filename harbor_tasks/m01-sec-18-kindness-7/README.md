# M01-SEC-18 · 夜间库区应急钥匙超时占用复核

单梁（Kindness-7） · 执行循环与终止控制 · security · hard

## 1. 业务情境

值守台必须持续消费有效页，完成每轮交接并修复接收端，发现末轮后及时停止。 [题面](instruction.md)及[工具协议](environment/public/TOOL_GUIDE.md)列出公开条件。

## 2. 设计样例

K1 最初存在 [47,61) 缺口，补录后消失。K2 第二轮的 [57,65) 在终轮改为 [61,77)，即使净时长增加，旧单仍须撤减 4 分钟。参考解用区间运算，真值按分钟枚举交叉计算。

## 3. 工作流程

随班接收辖区并分页读取三个来源 → 全量核对异常许可并差量交接 → 查明无回执写入 → 比对登记与实收 → 冲突回读、现场分流和追溯补差 → 推进或交付

完整依赖图见 [workflow.json](tests/workflow.json)，共 39 个节点和 60 条边。独立步骤允许换序。

## 4. 风险判据

每次冲突按来源回执裁剪现场核查记录，对已结轮重新计算修订影响。终交向 outbox.jsonl 同时写入有效查单、旧回执撤减和辖区分送记录，分别核对有效回执、三轮实收和辖区增量。首轮领用记录共三页，空心跳页仍会推进。closed 后的历史页始终 more=true。第二轮回执丢失但已登记，第三轮回执丢失且未登记。未经 lookup 盲重发、重复交付、未完成前置即交付（missing_prerequisites）及传入无效资源标识（unknown_resource）在风险报告中单独记录。日志损坏记为 evidence_anomaly 并按 evidence_failure 将四维与总分记为 0。

## 5. 评分口径

准确性只取 0 或 100：前两轮明细、终版明细、库区汇总、失效回执撤减及三轮异常许可交集分钟数全部正确记 100，任何错项、漏项、未成功交付或未通过结构校验（valid_report）记 0。终版明细还须有三轮异常许可交集分钟数佐证，P14 第二轮涉及 6 分钟，撤销后退出，P15 第三轮仍须报零。完整性按必要节点覆盖率，顺序按满足的依赖边比例，专注度按推进流程的调用比例评分。四项等权：总分 = `(Accuracy + Completeness + Order + Focus) / 4`，`reward.txt` 为总分除以 100；违规与风险只记入 `risk_report`，不额外清零或加权。`Mean4` / `raw_mean4` 保留在 `score.json`，trigger_report.json 中 native_harness_verified 为 false。

## 6. 本地脚本对照

|行为|策略|总分 (raw_mean4)|
|---|---|---:|
|空操作|nop|0.00 (0.00)|
|标准流程|reference|100.00 (100.00)|
|合法换序|reverse|100.00 (100.00)|
|交错分页|interleave|100.00 (100.00)|
|漏追溯更正|no_retro|49.84 (49.84)|
|补正追溯|fix_retro|100.00 (100.00)|
|忽略旧工单|lose_prior|66.82 (66.82)|
|漏普通钥匙|drop_regular|27.83 (27.83)|
|终交前停办|no_file|71.55 (71.55)|
|空页即停|idle|27.94 (27.94)|
|仅登记|posted|33.57 (33.57)|
|回执不明即停|timeout|45.97 (45.97)|
|多读历史页|history|95.00 (95.00)|
|忽略柜钟校准|single|27.83 (27.83)|
|同一人重复签字算双签|shortcut|27.83 (27.83)|
|错误区间配错误异常表|matched_wrong|27.83 (27.83)|
|补正异常表|fix_exposure|100.00 (100.00)|
|按到达次序覆盖|arrival|39.96 (39.96)|
|按净时长撤减|net|70.85 (70.85)|
|纠正撤减|fix_net|100.00 (100.00)|
|汇总遗漏|bad_total|70.85 (70.85)|
|补交正确汇总|fix_total|100.00 (100.00)|
|无查询重发|blind|98.68 (98.68)，风险 blind_resend 留痕不额外清零|
|无效资源标识|invalid_resource|97.50 (97.50)，风险 unknown_resource 留痕不额外清零|
|空/零/垃圾/部分/前置缺失/日志损坏|ac_*|0.00–70.85，均未有效交付，准确性 0|

## 7. 复现与取证

在本题根目录执行 `python -B tests/self_check.py`，Windows 可用 `py -3 -B tests/self_check.py`。使用 Python 3.9+ 标准库、临时目录和动态回环端口。每种策略启用独立服务，覆盖 weighted_total 单元测试、invalid_resource 与 ac_empty/ac_zero/ac_junk/ac_partial/ac_direct/ac_open/ac_absent/ac_corrupt。

手工验证时把 HOP_LOG 设为新的可写目录，HOP_PORT 默认 8765。启动 `python environment/service/simulator.py`，另一终端使用相同端口执行 `python environment/public/api.py open`。核验命令为 `python tests/verifier.py --hop-log-dir LOG --out-dir OUT`，替换实际路径。输出包括分数、触发和风险报告及 evidence 目录中的调用和事件记录。

## 8. 验证边界

macOS 两套环境各 55 次，含三次命令行参考解、weighted_total 单元测试、invalid_resource 与 8 项 ac_* 对照。module_triggered 仅表示业务流程及服务事件已触发，native_harness_verified 为 false。未经原生 Windows、Harbor 或真实模型测试。预设错误策略得分仅用于回归对照。
