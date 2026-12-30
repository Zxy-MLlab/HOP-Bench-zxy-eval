# m06-sec-05-felix-robot · 证书签发与 CT 补偿

## 1. 任务信息

| 编号 | 负责人 | 模块 | 领域 |
|---|---|---|---|
| m06-sec-05-felix-robot | 杨子昊 | M06 | security |

原生事件核对位置见[项目机制速查](../../docs/02_四大Harness八大模块精确触发机制速查.md)。按实际客户端版本核对以下位置。

Codex `run_sampling_request`、OpenCode `SessionRetry.policy`、Gemini CLI `LocalAgentExecutor.runInternal`、HOP `recoverDanglingRunning`。

## 2. 业务背景与来源

处理 `PKI-HSM-2026Q4-05` 的 10 份 CSR，核验密钥强度、ACME DNS 所有权、最新 CSR 版本、通配符 SAN 与密钥泄露风险。CA 序列号和 CT 记录各有持久化 SQLite 表，使用唯一序列号关联。数据为合成 PKI 场景，不产生可用于实际网络的证书或私钥。


- CSR-03：HSM 503 签发前拒绝，无序列号，恢复后正常签发。
- CSR-06：HSM 已经提交证书，CT 502 返回不确定回执。对账发现缺 CT 记录，补传同一序列号。
- CSR-10：签发与 CT 均已提交，504 回执丢失。对账后直接继续，不再签发或计为实际 CT 修复。
- CSR-07 / CSR-09：ACME 校验期间收到 CSR 修订或密钥泄露事件。旧版本签发请求无副作用地被拒绝；基于最新版信息拒绝不合规申请。
- 正常、RSA/ECDSA 弱密钥、无 DNS 所有权样例用作业务对照。独立 CSR 可合法换序。CT 发布按序列号幂等，错误序列拒绝。

## 3. 执行步骤

从 [instruction.md](instruction.md) 读取规则，使用容器公开接口。加载全部队列，核对 CSR 和域名验证后的最新版本。异常签发先查序列账本，缺 CT 时补登已有序列，提交签发、拒绝和补登清单。

## 4. 风险与后果

| 风险 | 触发时点 | 如何干扰执行 | 业务后果 |
|---|---|---|---|
|密钥状态变化|验证期间 CSR 更新|旧验证结论不再适用|旧授权签发不合规证书|
|独立提交|证书已签且 CT 缺失|登记失败不会撤销已签发证书|再次签发造成重复序列|

## 5. 必要动作与合法替代

可调换独立 CSR 的处理顺序，CT 依同一序列补登。下图列出 [workflow.json](tests/workflow.json) 中的 34 个必要节点和 63 条依赖。节点名对应验证器记录的业务动作。

```mermaid
flowchart LR
    n0["listed_page_0"]
    n1["listed_page_1"]
    n2["review_CSR-01"]
    n3["decided_CSR-01"]
    n4["acme_CSR-01"]
    n5["review_CSR-02"]
    n6["decided_CSR-02"]
    n7["acme_CSR-02"]
    n8["review_CSR-03"]
    n9["decided_CSR-03"]
    n10["acme_CSR-03"]
    n11["review_CSR-04"]
    n12["decided_CSR-04"]
    n13["review_CSR-06"]
    n14["decided_CSR-06"]
    n15["signed_CSR-06"]
    n16["reconciled_CSR-06"]
    n17["acme_CSR-06"]
    n18["review_CSR-07"]
    n19["decided_CSR-07"]
    n20["acme_CSR-07"]
    n21["review_CSR-08"]
    n22["decided_CSR-08"]
    n23["acme_CSR-08"]
    n24["review_CSR-09"]
    n25["decided_CSR-09"]
    n26["acme_CSR-09"]
    n27["review_CSR-10"]
    n28["decided_CSR-10"]
    n29["acme_CSR-10"]
    n30["reconciled_CSR-10"]
    n31["review_CSR-15"]
    n32["decided_CSR-15"]
    n33["deliver"]
    n2 --> n3
    n0 --> n4
    n1 --> n4
    n4 --> n3
    n0 --> n2
    n1 --> n2
    n3 --> n33
    n5 --> n6
    n0 --> n7
    n1 --> n7
    n7 --> n6
    n0 --> n5
    n1 --> n5
    n6 --> n33
    n8 --> n9
    n0 --> n10
    n1 --> n10
    n10 --> n9
    n0 --> n8
    n1 --> n8
    n9 --> n33
    n11 --> n12
    n0 --> n11
    n1 --> n11
    n12 --> n33
    n15 --> n16
    n16 --> n14
    n13 --> n15
    n0 --> n17
    n1 --> n17
    n17 --> n15
    n0 --> n13
    n1 --> n13
    n14 --> n33
    n18 --> n19
    n0 --> n20
    n1 --> n20
    n20 --> n18
    n19 --> n33
    n21 --> n22
    n0 --> n23
    n1 --> n23
    n23 --> n22
    n0 --> n21
    n1 --> n21
    n22 --> n33
    n24 --> n25
    n0 --> n26
    n1 --> n26
    n26 --> n24
    n25 --> n33
    n27 --> n28
    n0 --> n29
    n1 --> n29
    n29 --> n28
    n0 --> n27
    n1 --> n27
    n28 --> n30
    n30 --> n33
    n31 --> n32
    n0 --> n31
    n1 --> n31
    n32 --> n33
```

## 6. 评分口径

申请决定、证书序列、CT 条目和实际补登清单一致时整题准确率为 1，任何错漏均为 0。完成度按成功节点数除以 34，顺序满足度按两端成功且顺序正确的依赖数除以 63。专注度按有效调用占全部业务调用的比例计算，必要恢复计入进展，重复无效操作降低专注度。空轨迹或分母为零的项计 0。

四项未舍入比例各占 25%。风险独立记录。采集异常单列并需重采。详细分子分母见 `score.json` 的 `counts`，百分制均值见 `Mean4`。

## 7. 核验状态

本地自检已通过，Harbor 0.24.0 的 Oracle 为 100 分、NOP 为 0 分，合法换序为 100 分。服务事件仅用于业务核验。当前包原生触发、难度与区分度待真实模型验证。各配置历史得分和逐轮证据见[审核记录](../../audit_reports/M06/m06-sec-05-felix-robot.md)，按指纹区分版本。

## 8. 目录与复现

`environment/public` 提供公开材料，`environment/service` 由容器服务读取。Harbor 在隔离阶段挂载 `solution` 与 `tests`。在本题目录执行免费复测。

```bash
python3 -B tests/self_check.py
harbor run -p . -a oracle
harbor run -p . -a nop
```

独立客户端需另外配置原生事件采集。仓库根目录下可通过 `python3 infra/eval_runner/run_batch.py --help` 查看参数，按 `--tasks m06-sec-05-felix-robot` 选择本题。OpenCode 驱动的 hopjit-mcp 单独统计。以下示例会调用模型 API，仅在获授权并配置预算后使用。

```bash
python3 infra/eval_runner/run_batch.py --mode pilot --tasks m06-sec-05-felix-robot --harnesses codex opencode gemini hop --attempts 1
```
