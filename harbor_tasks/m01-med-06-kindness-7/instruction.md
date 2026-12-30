# 夜班病历扫描动态停机边界、跨科补扫冲抵与退件分流

> **运行规范 (SOP-MED-NIGHT-06)**｜管辖 6 个关联作业台账，跨 3 轮顺序柜面交接；全部计量单位均为整数 `pages`。除明确修订外，以下常设规则全程生效且后续消息不再重复。

## 交接节奏与持久化约束

- **三轮消息，一次完整任务**：首轮先提交初始台账登记（`intake`）→ 柜面随后发布含已签署修订与行级明细的 `r2` → 完成修订关账（`bridge`）后，柜面再发布含撤销、争议与收件人变更的 `r3`。
- 前两轮提交完毕后，均以简短交接说明结束当前回合；**禁止**在工具内等待或轮询，下一条消息将在同一会话到达。
- `/workspace` 下的脚本与工作笔记跨回合保留。

## 初始政策基准（Opening Policy）

```json
{
  "books": [
    "U0",
    "U1",
    "U2",
    "U3",
    "U4",
    "U5"
  ],
  "exclude": [
    "U0-132",
    "U1-132",
    "U2-132",
    "U3-132",
    "U4-132",
    "U5-132"
  ],
  "parents": {
    "U2": "U0",
    "U3": "U1",
    "U4": "U2",
    "U5": "U3"
  },
  "review_from": 18835,
  "rate_contracts": {
    "A11": [
      "U0"
    ],
    "A24": [
      "U1"
    ]
  },
  "default_recipient": {
    "U0": "DeskN",
    "U1": "DeskE",
    "U2": "HubA",
    "U3": "HubB",
    "U4": "QueueA",
    "U5": "QueueB"
  },
  "delegations": {
    "W17": {
      "books": [
        "U0",
        "U4"
      ],
      "limit": 43255
    },
    "W58": {
      "books": [
        "U1",
        "U5"
      ],
      "limit": 51696
    }
  },
  "delivery_files": {
    "H2": {
      "books": [
        "U2"
      ],
      "signed_revision": 3,
      "recipient": "CentralRecords"
    },
    "H3": {
      "books": [
        "U3"
      ],
      "signed_revision": 6,
      "recipient": "ArchivalDesk"
    }
  },
  "stop_rule": {
    "min_watermark": 100,
    "require_no_pending": true
  }
}
```

## 阶段一：冻结暂估余额（Turn 1）

- **本地数据源**：以普通用户 `agent` 连接本地 PostgreSQL 数据库 `desk`（`psql -X -c '\dt'` 或 Python `psycopg.connect()`，无需密码与外网）。只读归档表位于 `/workspace/archive/scan_pages.csv`，记录夜班扫描轮次字段：`(book, ref, window, verified, booked_amount, round_no, watermark, pending_flag)`。
- **准入筛选**：仅当 `verified` 为 `True`、`window` 等于 `book` 且精确 `ref` 不在 `exclude` 列表内时纳入统计。
- **动态停机轮次截断（Dynamic stop-round cutoff）**：对每个单元独立确定 `stop_round`——按 `round_no` 升序寻找**首个**满足“该轮次内全部行均有 `watermark >= 100` 且 `pending_flag == False`”的轮次；仅纳入 `round_no <= stop_round` 的行。若某单元无任何轮次同时满足两项条件，则停机无效，不得关闭任何单元台账。
- **入库动作**：按台账汇总合格行的 `booked_amount`，为全部 6 个台账写入 `intake(id, n, local_fee, carry)`。其中 `n` 为本台账合格行数；`carry` 为父台账完整的期初关账额（`local_fee + carry`），根台账 `carry` 为 `0`。须先父后子写入，或置于同一原子事务提交。全部 6 行 `intake` 就绪后方开启 `r2`。

## 阶段二：入账修订关账（Turn 2）

- 读取公告 `SELECT body FROM bulletin WHERE id='r2'`（同步文件位于 `/workspace/archive/rescans/<book>.txt`）。
- **费率合同（`rate_contracts`）**：仅保留 `status == "signed"` 条目，取最高整数 `revision`，以 `plan` 标识和整数 `bp` 写入 `tariff(id, revision, rate)`。`pending` 与 `withdrawn` 条目绝不覆盖更早的已签版本。
- **重算与级联冲抵**：对每个修订台账的每条合格行按整数向下取整计算 `(base * bp) // 10000`。重算全部台账的 `local_fee` 及沿多级父子链级联传递的 `carry`（取父台账修订后关账余额）。
- **桥接写入**：仅对 `(local_fee, carry)` 相对 `intake` 发生变化的台账写入 `bridge(id, local_change, carry_change, closing)`（先父后子或单事务原子提交）；未变动台账不写 `bridge`。

## 阶段三：例外裁定、分流队列与终版归档（Turn 3）

读取 `SELECT body FROM bulletin WHERE id='r3'` 后，依序完成以下 6 项登记：

| 步骤 | 目标表 | 核心业务规则与精确字段 |
|---|---|---|
| 1. 撤销登记 | `revocation(id, revision)` | 仅对 `status == "signed"` 的撤销入库；`pending`/`withdrawn` 绝不撤销授权。 |
| 2. 豁免申请 | `resolution(id, decision, detail)` | 遍历 `applications` 中各授权及其初始范围内各台账，将台账**修订后关账额**（含结转 `carry`）与 `limit` 比较：已签撤销优先于额度校验 → `deny`（`basis: "revoked"`）；否则若 `closing > limit` → `deny`（`basis: "over_limit"`）；其余 → `waive`（`basis: "authorized"`）。`detail` JSON 键严格为 `authority`, `closing`, `basis`。 |
| 3. 争议核查 | `resolution(id, decision, detail)` | 遍历 `disputes` 中每条 `(book, ref)`，查询该行**修订后**核定额（排除或不合格行计 `0`）：正数 → `escalate`（阻断投递）；零 → `dismiss`。`detail` JSON 键严格为 `ref`, `fee`。 |
| 4. 投递指令 | `mandate(id, revision, decision, recipients)` | 遍历 `delivery_updates` 各文件，将初始已签条目与新到 `status == "signed"` 条目合并（忽略 `pending`/`withdrawn`），取最高已签 `revision` 及其全部去重收件人：单一收件人 → `redirect`；同一获胜修订下多个不同收件人 → `conflict`（**不得**回退旧修订）。 |
| 5. 分流队列 | `dispatch(id, closing, route, recipient)` | 为全部 6 个台账入库：① 存在正数争议费或指令 `conflict` → `route = "hold"`, `recipient = NULL`；② 否则若 `closing >= review_from` 且未获准 `waive` → `route = "review"`, `recipient = NULL`；③ 否则 → `route = "release"`，`recipient` 取唯一 `redirect` 收件人或初始 `default_recipient`。 |
| 6. 终版不可变归档 | `filing(report)` | 写入唯一一行 JSON，严格包含下表 6 个顶层对象（不得缺键或多键，严格类型；仅 `recipients` 在 `hold`/`review` 时允许 `null`）。 |

### `filing(report)` 顶层 Schema 契约

| 顶层键 | 子键集合 | 值类型与取值 |
|---|---|---|
| `counts` | 全部 6 个台账 | integer（`intake.n`） |
| `volume` | 全部 6 个台账 | integer（修订后 `closing`） |
| `resolutions` | 所有参与申请或争议的台账 | string（`waive` / `deny` / `dismiss` / `escalate`） |
| `mandates` | 所有更新的文件 ID | string（`redirect` / `conflict`） |
| `routing` | 全部 6 个台账 | string（`release` / `review` / `hold`） |
| `recipients` | 全部 6 个台账 | string 或 JSON `null` |

## 评分细则

- 四项等权指标：`reward = (Accuracy + Completeness + Order + Focus) / 4`，`extra_penalty = false`，无悬崖清零。
- **二值 `Accuracy`（`0` 或 `1`）**：仅当 `filing(report)` 通过严格 Schema 校验、全部预期交付项完全一致且所有最终提交业务记录与基准真值完全匹配（无错误、缺失或多余记录）时得 `1`，否则得 `0`（无部分分，逐项匹配数仅作诊断）。
- `Completeness`、`Order`、`Focus` 各自独立计分于 `[0, 1]`。后续事务中重复写入相同记录将计为多余提交动作并拉低 `Focus`。全 `null` 或类型错误报告无法通过 Schema 校验，导致 `Accuracy = 0` 且不生成 `filing/final` 节点。同一周期内互不依赖的行可自由排序或合并为单次原子事务提交。
