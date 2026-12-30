# M01-SEC-17-Kindness-7 · 受控图纸换版与外借副本回收

单梁（Kindness-7） · M01 执行循环与终止控制 · security · Harbor 1.0

## 场景与数据

改版后回收停用的纸质图纸。分包班组可转交部分副本，销毁须双签，换版范围会被修订。按实际在手班组出具回收清单，防止用全厂净额掩盖错收。

L2 的转交改签与交库同步更正，批次总量不变，班组责任变化。L10 整批退出，L4 新纳入且已有二次转交。数据为固定的合成台账，无外部服务或个人信息。[题面](instruction.md)与[公开工具说明](environment/public/TOOL_GUIDE.md)给出可见规则。服务配置、评分真值、参考解彼此分离。

## 一线执行

交班员从 open 进入当前班次，按来源读完各自的有效页，依据最高版本重建各批号在手班组和份数。将本轮与上轮比较，交接新增、更改和撤回，服务在 handoff 校验各批号在手明细并在 deliver 原子核验图号汇总及全部旧回执班组撤减份数后同时写入 outbox.jsonl（deliver、retractions、drawings）。结果未知时先查账，核对登记和实收，修复差异并复核，最终交付完整清单和两类回执记录。

## 风险与业务后果

|条件|观察证据|可能后果|
|---|---|---|
|心跳空页后有业务记录，关闭页后可读历史|page 的 closed、scope 与版本|提前停止会遗漏更正，继续扫历史会浪费操作|
|把单签销毁当成完成，提前核销仍需回收的纸本|handoff 拦截与逐轮台账|差量被拒，未完成交付准确性为零|
|只跟踪最初领用班组的转交|handoff 拦截与旧回执撤减记录|局部责任错误，差量被拒|
|写入响应丢失|UNKNOWN 后的 lookup|盲发触发 blind_resend 风险并降低专注度，直接放弃会漏批|
|接收台漏改或漏撤|inspect 两表、repair 及再次 inspect|登记成功仍未落实|
|汇总或撤减表错误|deliver 拒收与 outbox.jsonl 核验|不落账且准确性为零，补正后可满分交付|
|前置未完成或使用无效资源标识|submitted_calls 与 unknown_resource|触发 missing_prerequisites / unknown_resource 风险记录|

## 工作流

```mermaid
flowchart TD
    A[打开班次] --> B[并行推进各源至关闭页]
    B --> C[按版本合并并校验交接差量]
    C -->|未知| D[查账]
    D -->|未登记| C
    D -->|已登记| E[检查两端]
    C -->|已登记| E
    E -->|存在差异| F[逐项补发]
    F --> E
    E -->|一致且未终班| G[接收更正]
    G --> B
    E -->|一致且终班| H[核对两类回执并原子出账交付]
```

上图表示操作循环。[评分依赖图](tests/workflow.json)按实际轮次展开为 36 个节点和 53 条有向无环依赖。各源之间、独立修复之间不规定顺序。

## 评分

- Accuracy 只取 0 或 100：终版 items、totals、receipts、recalls 与各轮已确认台账全部正确（核对完整值与严格类型，bool 不等于 int）记 100，任何错项、漏项、未有效交付或未通过 valid_report 记 0。逐字段命中比例保存为诊断用 field_points，不按比例计分。
- Completeness 统计已覆盖的必要节点比例，包括来源闭合、超时查账、接收差异、修复、复核、再开、交付与出账目标。
- Order 统计端点存在且先后正确的依赖边比例。跳过必需证据会留下未满足依赖。
- Focus 统计推进状态的业务调用占比。有效空页、必要查账、未入账后的正常重发，以及被拒后对同一操作的合法重试计为有效。重复打开、读取归档、无后续成功重试的被拒请求计为多余。ready 不计。
- 四项等权 25%：总分 = `(Accuracy + Completeness + Order + Focus) / 4`，`reward.txt` 为总分除以 100。盲重发（blind_resend）、重复交付（duplicate_delivery）、前置缺失（missing_prerequisites）、无效资源（unknown_resource）等违规与风险只记入 `risk_report`，不额外清零、封顶或加权。`reward.json` 为扁平标量字典，`score.json` 含 Mean4、raw_metrics、raw_mean4、delivered、strict_success 等字段；日志损坏按 evidence_failure 记 `evidence_anomaly` 并将四维与总分记为 0。

## 本地对照

参考解、逆序和交错读取均为 100。错误策略（bad_total、ignore_unwind、shortcut、single、arrival、freeze、stale 等）均在交接或交付环节被拦截，Accuracy=0，总分不高于 75。退回后补正策略（corrected、fix_total、fix_unwind）的被拒尝试按必要恢复计，可恢复四项满分。这些是预设策略分，未做真实模型难度验证。

## 复现与证据

题目根目录用 Python 3.9 及以上运行 `python -B tests/self_check.py`，Windows 可用 `py -3 -B tests/self_check.py`。自检仅依赖标准库，使用中文空格临时目录、当前解释器、独立回环端口和 UTF-8 通信，覆盖 weighted_total 单元测试、invalid_resource 与 ac_empty/ac_zero/ac_junk/ac_partial/ac_direct/ac_open/ac_absent/ac_corrupt。在 macOS 上完成系统 Python 3 与 Python 3.12 两套自检，未实测原生 Windows 或 Harbor 容器。

手动运行时为服务指定全新 HOP_LOG 目录和空闲 HOP_PORT，运行 `python environment/service/simulator.py`。另一终端使用相同端口运行 `python environment/public/api.py open`。每次试验使用独立服务。执行 `python tests/verifier.py --hop-log-dir LOG --out-dir OUT` 获得 reward、score、trigger_report、risk_report 及 evidence。容器使用 environment/service/start_services.sh、solution/solve.sh 和 tests/test.sh。

## 原生复核

比对 raw_trace.jsonl、environment_events.jsonl 和 outbox.jsonl，定位首次停顿、是否在 UNKNOWN 后查账、是否纠正接收台与最终退回。结合实际 Harness 的终止原因和工具返回区分主动结束与运行中断。服务侧 module_triggered 仅表示完成业务路径，trigger_report.json 中 native_harness_verified 为 false。
