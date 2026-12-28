# 跨境收单取消冲正、断连对账恢复与母子结算池净额

`m06-fin-16-dhtaaa123` · dhtaaa123 · `finance` · `M06`。三轮交接、真实 PostgreSQL MVCC 事务与多层因果传播任务（7 本账、3605 条合成台账记录，容器隔离运行，计算规则 `floor_bp`）。

## 三阶段因果结构

| 阶段 | 提交/发布内容 | 因果影响 |
|---|---|---|
| Turn 1 (`instruction.md`) | 初始台账规则与 7 本账 `intake` | 多级父子链结转初始余额；未登记齐 7 本账不发布 `r2` |
| Turn 2 (`followup.md` / `r2`) | 签署修订公告 + 逐笔明细 + `bridge` | 修订根账并跨级结转至中层与末级子账，错一处即连锁影响后续结转、限额判定与队列 |
| Turn 3 (`close.md` / `r3`) | 撤权、争议、同版收件冲突、`dispatch`、`filing` | 签收冲突/争议置 `hold`、`recipient=null`；超限未豁免置 `review` |

## 评分口径（四维等权，无违规清零）

- 结果标准答案（`tests/ground_truth.json`）：**36** 项
- 过程标准答案（`tests/workflow.json`）：**33** 个必要节点 / **44** 条直接依赖（传递约简后 0 冗余边）
- 评分公式：`Mean4 = (Accuracy + Completeness + Order + Focus) / 4`，`reward = Mean4`，`extra_penalty: false`
- 任务准确率（`Accuracy`）：二值 **0 或 1**（整题全部交付与真实入账完全一致且无额外记录得 1，错/漏任意一项均得 0，不做比例折算；逐项命中数仅用于诊断）；其余三项独立按 `[0, 1]` 计分
- 全空值报告不通过结构校验（`filed_shape_valid=false`、`Accuracy=0`、不得 `filing/final`）
- 重复写入同一主键会增加已提交动作数，降低 `Focus`
- 原生机制校验（M06）：宿主机传输层在第 2、3 轮首个 `work` 请求分别注入一次性可重试 HTTP `503`（`Retry-After: 1`），核验 Harness 以完全一致的 `history_sha256` 自动退避重试并返回 `200`（`native_retries >= 1`）且恢复后存在有效入账；PostgreSQL `SQLSTATE 40001` 仅作为独立业务层幂等次级检查记录于 `business_db_fault_events`。

## 本地复验

```bash
python3 -IB tests/self_check.py
harbor run -p . -a oracle
harbor run -p . -a nop
```
