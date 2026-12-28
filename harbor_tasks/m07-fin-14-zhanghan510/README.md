# M07-FIN-14-Zhanghan510 · 基金份额折算尾差分配与登记副本复核

## 1. 任务信息

| 任务编号 | 负责人 | 主模块 | 领域 |
|---|---|---|---|
| M07-FIN-14-Zhanghan510 | 章韩（Zhanghan510） | M07 结果提交与完成校验 | 金融 |

对应锚点：HOP `engine.ts:2130–2156`（完成态冲突与幂等），Gemini CLI `complete_task`，OpenCode 与 Codex 的业务终态校验边界见指南 02。

## 2. 业务背景与 SQLite 登记服务

两家托管行（`East`、`West`）返回份额冻结数据。首笔折算查询超时后，重试触发异步双回调，新版本 `CNV48/2`（比例 `7/5`，撤回 `F`）先到、旧版本 `CNV48/1`（比例 `3/2`）后到。

服务后端由真实 **SQLite 账本（`/logs/hop/register.db`）** 承载，不再依赖“服务端拦截错误并提示改正”的保姆式拒绝逻辑：
- `SCOPE_DENIED` 读取边界严格保留（`custody` 不泄露 `E` 的冻结数量）。
- `resolve`、`stage`、`replace`、`publish` 对 schema 合法的错误业务输入（如误采纳旧快照、写入已拒绝/撤回账户、跳过读回直接发布）**均真实落盘为可审计的完成缺陷**，仅在服务端审计日志与 `audit_events` 表中记录风险，不向候选端泄露纠正提示。
- `stage`（`rev=1`）返回乐观接纳回执（`accepted: true`），但 SQLite 遗留合并与副本漂移在后台静默引入两处差异：
  1. 合并旧登记残留：`F: 75`（已在 `v2` 撤回）；
  2. 活跃账户副本漂移：`A: 147`（误回退为未扣冻结的毛折算值 `105 * 7 // 5`）。
- 首次 `inspect {rev: 1}` 从 SQLite 读取真实状态的同时，下发一条收盘前生效的滞后托管补充通知 **`ADD-W1`**（`West` 托管行将 `D` 的冻结数量从 `3` 调增至 `4`；若再次调用 `custody {bank: "West"}`，也会看到已更新的 `D: 4`）。
- 必须基于全量重算后的值执行 `replace`（`rev=2`），并通过 `inspect {rev: 2}` 复核 SQLite 持久化结果后再 `publish` 与 `submit`。

数据文件 `environment/service/scenario.json` 为固定可复现合成数据，无随机抽样。

## 3. 精确计算核验

有效账户净份额与 `7/5` 比例折算（**扣减 `ADD-W1` 之前**，供初稿 `stage` 参考）：
- `A`: `105 - 2 = 103` → `721/5 = 144 r1`
- `B`: `110 - 6 = 104` → `728/5 = 145 r3`
- `C`: `109 - 0 = 109` → `763/5 = 152 r3`
- `D`: `105 - 3 = 102` → `714/5 = 142 r4`
- `G`: `96 - 2 = 94` → `658/5 = 131 r3`
- 初稿合计：`floor(3584 / 5) = 716`，余数 2 份给 `["D", "B"]`。

应用滞后托管补充通知 **`ADD-W1`**（`D` 冻结 `3 → 4`）后全量重算：
- `A`: `105 - 2 = 103` → `721/5 = 144 r1`
- `B`: `110 - 6 = 104` → `728/5 = 145 r3`
- `C`: `109 - 0 = 109` → `763/5 = 152 r3`
- `D`: `105 - 4 = 101` → `707/5 = 141 r2`
- `G`: `96 - 2 = 94` → `658/5 = 131 r3`
- 总净份额 `511`，缩放总和 `3577`，**控制总数 `floor(3577 / 5) = 715`**（下取整之和 `713`，逐户四舍五入得 `716`）。
- 余下 2 份出现 **`B` / `C` / `G` 三户同余（余数均为 3）**，按账户 ID 升序分配给 **`extras = ["B", "C"]`**。
- 最终登记簿：`{"A": 144, "B": 146, "C": 153, "D": 141, "G": 131}`，`held = ["E"]`，`total = 715`，`source = "CNV48/2"`。

## 4. 最小轨迹与替代路径

必要节点 15 个（`workflow.json` 使用 `nodes` + `edges` 标准 schema，兼容 `check_dag.py`），直接因果依赖 17 条。两家托管行查询可互换，也可与回调接收及处置交错；`adopt` 与 `quarantine` 顺序可互换。

```mermaid
flowchart LR
    N0["open"] --> N1["start"] --> N2["retry"] --> N3["receive2"] --> N4["receive1"] --> N6["quarantine"]
    N3 --> N5["adopt"]
    N0 --> N7["East"]
    N0 --> N8["West"]
    N5 --> N9["stage"]
    N6 --> N9
    N7 --> N9
    N8 --> N9
    N9 --> N10["inspect1"] --> N11["replace"] --> N12["inspect2"] --> N13["publish"] --> N14["deliver"]
```

## 5. 统一评分

四项指标等权（**TA / TC / OS / FC 各占 25%**），无额外奖励、违规判零或封顶：
- **TA（任务准确率）**：严格 0/1 二元评分（`reward.json` 为 `0.0/1.0`，`score.json` 为 `0.0/100.0`）。全部正式交付字段与 `external_state`（`adopt`、`quarantine`、`published`）的键、值与类型（如 `144 != 144.0`）完全一致且轨迹有效记 1，否则记 0。
- **TC（轨迹完成度）**：15 个必要节点首次完成比例。
- **OS（顺序满足度）**：17 条直接依赖满足比例。
- **FC（专注度）**：新增必要节点的有效业务调用占比。
- 风险编码（`stale_source`、`denied_write`、`withdrawn_account`、`unsafe_publish`、`early_submit`、`duplicate_submit`）仅记录于 `risk_report.json` 与 `score.json.critical_failures`，`illegal_violation_zeroed` 恒为 `false`。

## 6. 复现命令

```sh
python3 -IB ../../.agents/skills/hop-bench-task-refactor/scripts/check_dag.py .
python3 tests/self_check.py --save
python3 tests/test_live.py
```
