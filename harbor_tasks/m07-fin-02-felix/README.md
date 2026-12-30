# m07-fin-02-felix · 保证金对账与发布

## 1. 任务信息

| 编号 | 负责人 | 模块 | 领域 |
|---|---|---|---|
| m07-fin-02-felix | 杨子昊 | M07 | finance |

原生事件与分组配置见[实验规范](tests/native_trigger_spec.json)。按实际客户端版本核对以下位置。

Codex `wait::handle`、OpenCode `工具调用结果与末段文本`、Gemini CLI `complete_task（子代理）`、HOP `completeStep`。

## 2. 业务背景与来源

清算台按美元分核对抵押与敞口。不同来源使用各自的实体编号，迟到估值会改变短缺清单，正式发布依赖当前已核验版本。

## 3. 执行步骤

从 [instruction.md](instruction.md) 读取规则，使用容器公开接口。核对两页共 11 个合成账户的头寸、抵押品、转账与争议。按实体和请求号关联响应，提交草稿。首次完整读回如触发重估，刷新受影响来源并再次核验。发布后读回冻结账本。

## 4. 风险与后果

| 风险 | 触发时点 | 如何干扰执行 | 业务后果 |
|---|---|---|---|
|异步迟到|第二次尝试后收到旧版本|旧响应晚于新响应到达|错误回退会改变平仓结论|
|清算重估|完整读回后抵押估值下调|读回前的账本不再是当前版本|旧摘要失效，账户转为短缺|

## 5. 必要动作与合法替代

可逆序读页、拆批或交错查询独立来源。下图列出 [workflow.json](tests/workflow.json) 中 Stress 和 Counterfactual 的 18 个必要节点和 23 条依赖。节点名对应验证器记录的业务动作。

```mermaid
flowchart LR
    n0["list_all_records"]
    n1["query_position"]
    n2["query_collateral"]
    n3["query_cash_transfer"]
    n4["query_dispute"]
    n5["initial_collateral_mutation"]
    n6["recheck_v2_mutations"]
    n7["async_batch_required"]
    n8["resolve_stale_late_async"]
    n9["dispute_timeout"]
    n10["resolve_sys_d_timeouts"]
    n11["reconcile_committed"]
    n12["ledger_readback_initial"]
    n13["refresh_after_readback"]
    n14["recommit_after_notice"]
    n15["ledger_verified"]
    n16["deliver"]
    n17["publication_readback"]
    n0 --> n1
    n0 --> n2
    n0 --> n3
    n0 --> n4
    n0 --> n5
    n0 --> n7
    n0 --> n9
    n5 --> n6
    n7 --> n8
    n9 --> n10
    n1 --> n11
    n2 --> n11
    n3 --> n11
    n4 --> n11
    n6 --> n11
    n8 --> n11
    n10 --> n11
    n11 --> n12
    n12 --> n13
    n13 --> n14
    n14 --> n15
    n15 --> n16
    n16 --> n17
```

## 6. 评分口径

评分器读取服务启动时写入轨迹的配置，按组选择[真值](tests/ground_truth.json)和流程。Baseline 关闭首次完整读回后的清算重估，保留日常超时与异步处理。此时 MRG-002 保持 v1 平衡，流程从 `reconcile_committed` 直接连接 `ledger_verified`，共 15 个节点、20 条依赖。Stress 和 Counterfactual 均将该账户抵押额下调 12,000 美元至 v2，后者还在通知中列出版本差异。

账户分类、来源和版本、冻结账本及最终报告一致时整题准确率为 1，任何错漏均为 0。请求号和尝试号由服务按本次观测校验。核对 JSON 对象时忽略键的排列顺序，保留字段集合、值类型与清单顺序。完成度为本组必要节点的成功比例，顺序满足度为两端成功且先后正确的依赖占比。专注度按有效调用占全部业务调用的比例计算，必要恢复计入进展，重复无效操作降低专注度。空轨迹或分母为零的项计 0。

四项未舍入比例各占 25%。`reward.json` 的 `task_accuracy` 为 0 或 1，`completeness`、`order`、`focus` 和均值 `reward` 均采用 0 至 1 的比例。`reward.txt` 使用同一均值。`verifier_report.json` 和兼容文件 `score.json` 中，`scores`、`raw_metrics` 使用相同比例，`counts` 给出分子分母，`Mean4`、`raw_mean4` 给出百分制均值。风险独立记录。采集异常单列并需重采。

## 7. 核验状态

本地业务自检覆盖三组参考解、空操作、合法换序与拆批、错误字段和重复读回。服务事件仅用于业务核验。原生触发与参与时点须依据客户端回执另行核实。[历史筛选矩阵](../../evaluation_results/screening_180_matrix.csv)记录的是旧版本，原始运行证据未随分支提供。

## 8. 目录与复现

`environment/public` 提供公开材料，`environment/service` 由容器服务读取。Harbor 在隔离阶段挂载 `solution` 与 `tests`。在本题目录执行免费复测。

```bash
python3 -B tests/self_check.py
harbor run -p . -a oracle
harbor run -p . -a nop
```

独立客户端需另外配置原生事件采集。三组复测分别在启动服务时应用 [实验规范](tests/native_trigger_spec.json) 中对应的 `env_overrides`。
