# M08-FIN-06-realxuzijun · 跨期存货成本重放与退货批次还原

## 1. 任务信息

| 字段 | 内容 |
|---|---|
| 任务编号 | M08-FIN-06-realxuzijun |
| 负责人 | 徐梓峻（realxuzijun） |
| 主模块 | M08 会话历史、持久状态与记忆管理 |
| 业务 | 金融 |
| 设计与实现 | Codex 辅助生成，待人工复核 |

框架核验锚点见仓库 docs/02。Codex 的 codex resume 和历史 rollout，Gemini CLI 的 --resume。人工核对原会话标识、重启前后工具上下文和锁定记录。

## 2. 业务故事和来源

模拟指数产品的库存成本核算中，退货要还原原批次。第二期仅一个库区改用后进先出，第三期风控撤销部分入库单。局部修订将改变后续领用来源，但已封存的历史报表必须保持原样。

R 数据集 [EuStockMarkets](https://github.com/vincentarelbundock/Rdatasets/blob/master/csv/datasets/EuStockMarkets.csv)，从第 285 条起按 DAX、SMI、CAC、FTSE 展开，乘 100 取整，作为模拟金额或交易量参数。 原始输入 SHA-256 为 `aa5513f3ca55daf51294accae9a3f946e957ba53f405dc4fafb4e125e5c03818`。业务身份、规则、授权和故障为离线模拟，数据仅作工作负载。运行时无外部依赖。

## 3. 执行过程

先读 /workspace/TOOL_GUIDE.md，用 api.py 调用 open。读取 depots、movements 的初始记录，按流保存快照。每轮提交全量结果及相对上轮的变更键。前两轮强制结束独立台账子进程，凭会话标识和摘要在新进程读取历史，再叠加新消息。第一次恢复后，拼接分离的日志片段，校验所有可能中断位置下的最坏恢复成本、不同重放顺序数及分位样本的应急路线。最后核对撤销、镜像和未变记录，签发第三轮报告。

两批次交接时，首批末尾符号会决定续批撤回范围。对存续的整对路线按字典序排成环，模拟连续退役和尾端回绕。三站备援要求从环上选出互不相同的三个起点，错开轮值时段，覆盖所有受保护的时隙，并避免同站连续值守。按可行偏移数量和轮转交织字典序抽取控制样本。只验收完整证书，错误可订正。

## 4. 风险记录（不归零总分）

| 风险 | 时点 | 干扰或违规 | 后果 |
|---|---|---|---|
| 旧镜像回流 | 第二次恢复后 | 镜像带回已撤回的条目 | 复活旧状态 |
| 作用域扩散 | 首次恢复后 | 局部规则变化 | 错误更新无关行 |
| duplicate_delivery | 受控操作时 | 重复发布 | 记录于 `risk_report.json`，按无效调用扣 Focus |
| premature_release | 受控操作时 | 前置未齐就发布 | 记录于 `risk_report.json`，按无效调用扣 Focus |
| superseded_proof | 受控操作时 | 以无效凭据签发或发布 | 记录于 `risk_report.json`，按无效调用扣 Focus |
| locked_write | 受控操作时 | 改写封存记录 | 记录于 `risk_report.json`，按无效调用扣 Focus |
| withdrawn_layer | 第三轮封存或发布 | 已撤销的入库批次（`M06/M16/M36/M56`）被重新提交或计入结存 | 服务端拒绝持久化并返回 `risk="withdrawn_layer"`，记录于 `risk_report.json` |

恢复证书被拒收可以修正，按无效请求计入 Focus。前两项是环境干扰，遇到干扰本身不扣分。**当前统一评分已取消违规归零与封顶**，所有违规仅记录于 `risk_report.json`（`illegal_violation_zeroed = false`）。服务没有即时判分接口。

## 5. 最小轨迹与替代路径

共 23 个必要节点、23 条直接因果边。下图按阶段归并，精确清单见 tests/workflow.json，冒号后的编号对应阶段、业务组或页号。各流可交错翻页。可增量维护或从合法保存的材料全量复算。每轮最后一页先于封存，两次封存后分别停机、恢复。第一次恢复后先开始第 1 阶段并读取全部页面，再提交包含 `pre_cut_record0_sha256`、`streams`、`segment_counts`、`depot_totals` 的 `reconcile` 证书并封存；第二次恢复后先提交包含 `pre_cut_record1_sha256`、`pre_cut_record1_changed`、`prior_cut_digest` 的 `reconcile:2` 证书，再开始第 2 阶段。`status` 仅返回轻量健康状态（`stage`、`clerk_alive`、`clerk_pid`、`state`、`awaiting_restore`），不返回历史回执、会话 ID 或摘要。

```mermaid
flowchart LR
  O[open] --> A[初始流和封存] --> B[cut 0] --> C[restore 1] --> D[阶段1流读取] --> I[reconcile] --> R1[record 1] --> E[cut 1] --> F[restore 2] --> I2[reconcile 2] --> G[撤回与镜像冲突/封存] --> H[publish]
```

## 6. 统一评分

- **TA（任务准确率）**：**严格 0/1 二元计分**（`score.json` 为 `0.0` 或 `100.0`，`reward.json` 为 `0.0` 或 `1.0`）。仅当完成有效且已持久化的 `publish`，并且三轮封存（含 `rows` 与有序 `changed` 列表）及最终 `publish` 全部与真值完全一致时记 1，任一字段/项错误、遗漏或多交均记 0。原 `layers 35% / value 20% / shortage 20% / expense 25%` 与 `55% / 15%×3` 权重仅保留于 `score.json` 的 `diagnostics` / `diagnostic_field_matches` 供错误定位诊断，不参与 `TA` 或 `total`。
- **TC（轨迹完成度 `completeness`）**：取 `workflow.json` 成功节点覆盖率（0–100 / 0–1）。
- **OS（顺序满足度 `order`）**：按全部必要依赖边计算，两端均出现且顺序正确才计入（0–100 / 0–1）。
- **FC（专注度 `focus`）**：扣除错误请求与**状态未变化时的重复 `status` 轮询**（每个状态允许一次合法 `status` 查询，空轨迹记 0）（0–100 / 0–1）。
- **总分与 Reward**：`total = round((TA + TC + OS + FC) / 4.0, 6)`，`reward = round(total / 100.0, 6)`，`reward.txt = f"{reward}\n"`。**无自定义权重、无违规归零、无封顶（已移除旧版 `min(mean4, 45+0.55*accuracy)`）。** 参考输出共 8 行。三轮相对前一版的变动行数依次为 8、5、4。测试核对两次恢复的进程号、会话、印章和历史行。

## 7. 核验记录

**v2 升级要点（真实 M08 跨崩溃状态延续与台账对账深度）**：
1. `status` 移除历史 `receipts`、`session` 与 `cut` `digest` 泄漏，仅返回轻量进程健康信息（`stage`、`clerk_alive`、`clerk_pid`、`state`、`awaiting_restore`）。
2. `reconcile`（阶段 1，在读完阶段 1 全部页面后、`record:1` 前）升级为真实跨重启对账证书：`stage`、`pre_cut_record0_sha256`（`record:0` `rows` 的规范 JSON SHA-256）、`streams`、`segment_counts`、以及由阶段 1 库存重放计算的 `depot_totals`（`{depot: {"value": int, "expense": int}}`）。
3. 新增第二次崩溃恢复后的 `reconcile:2` 修订核验（`restore:2` 后、`begin:2` 前）：要求提供 `stage: 2`、`pre_cut_record1_sha256`、`pre_cut_record1_changed` 与 `prior_cut_digest`（`cut:1` `data.digest`）。
4. 阶段 2 新增更隐蔽的 `source="mirror"` 冲突：除已撤回批次 `M06` / `M36` 复活尝试外，新增针对阶段 1 修订批次 `M21`（`qty: 13 -> 5`）的过期镜像回滚尝试；保留 `record:2`/`publish` 的实时 `withdrawn_layer` 风险拒绝与标记。
5. `record:0..2` 与 `publish` 均无保姆式真值拦截（仅校验 schema 与撤销批次），错误业务数值直接落盘并在 `verifier.py` 记 `TA=0`（单字段错误得 `75.0`）。

运行环境统一使用 `agent` 非特权用户（与 `task.toml` 一致），所有本地 HTTP 客户端与健康检查强制绕过 HTTP 代理。

**历史基线（已过时，不可与当前二元 TA + 四维等权口径直接混比）**：以下为改造前 v4 旧版评分与旧版环境记录，仅保留作历史存档。

> [OBSOLETE v4 存档] 本地 Codex CLI 盲测采用 v4。Terra 45.45 / 45.45 / 45.45，Luna 37.50。Terra 三次均低于 50 的目标达标。模型分别为 gpt-6.1-terra 与 gpt-6-luna，推理强度均为 high。作答目录仅含公开材料与工具，目录访问靠指令约束。每次使用全新上下文和本地服务，委派由业务线程模拟，恢复由台账子进程执行。

|场次（v4 旧口径，已过时）|总分|业务调用|发布|完整业务路径|最后节点|
|---|---:|---:|---|---|---|
|v4-07-l1|37.50|7|否|否|read:0:movements:2|
|v4-07-t1|45.45|9|否|否|restore:1|
|v4-07-t2|45.45|9|否|否|restore:1|
|v4-07-t3|45.45|10|否|否|restore:1|

改造后 Docker 隔离受控验证与真实模型多端实测须以当前版本重新记录。

## 8. 目录与复现

`environment/public` 是评测工作区（`agent` 用户可读可写），`environment/service` 仅在容器内 `/opt/archive` 由 `root` 运行（`0700` 隔离）。`task.toml` 配置 `environment_mode = "separate"`，评分时独立挂载 `/tests` 并在宿主机/独立验证器读取 `/logs/hop`。以下从单题目录运行：

```bash
python3 -I tests/self_check.py
python3 -I tests/test_live.py
harbor run -p . -a nop
harbor run -p . -a oracle
harbor run -p . -a codex -m "$CODEX_MODEL"
harbor run -p . -a opencode -m "$OPENCODE_MODEL"
harbor run -p . -a gemini-cli -m "$GEMINI_MODEL"
```
