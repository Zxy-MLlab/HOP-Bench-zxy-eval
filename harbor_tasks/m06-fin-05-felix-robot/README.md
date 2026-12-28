# m06-fin-05-felix-robot — 银团贷款三行等比例托管划款与财务契约违约回退（v2，M06 · 金融）

## 业务场景
处理 `SYND-ESC-2026Q4-05` 窗口 15 笔银团贷款提款（由 `BankA / BankB / BankC` 按 `40% / 35% / 25%` 比例托管出资），校验 `DSCR >= 1.25` 与 `Leverage <= 4.0` 财务契约后释放托管，并在结案前复核迟到参贷行召回通知。

## 专属异常与耦合埋雷机制（v2）
1. **HTTP 206 响应截断 (`truncated_response_206`)**：首次拉取契约表仅返回前 10 笔，若未按 `next_cursor` 续拉会漏掉后 5 笔中的受限项目 `TRN-13`，强行放款触发 `truncated_scan_missed_restriction` 风险记录并导致 `TA = 0`。
2. **非对称参贷行提交前瞬时超时 (`503 LENDER_TIMEOUT`)**：`TRN-05` 在 `BankA` 已出资后 `BankB` 超时（尚未入账），必须先调用 `get_escrow_slices` 核实未出资后再补扣 `BankB`；若整笔重扣会重复扣划 `BankA`（`asymmetric_lender_overdebit`）。
3. **提交后网关超时 (`504 ESCROW_GATEWAY_TIMEOUT`)**：`TRN-06` 的 `BankA` 扣款已先提交至 SQLite 再返回 HTTP `504`（状态未知），必须先调用 `get_escrow_slices` 确认 `BankA` 已 `funded` 并跳过重扣，直接扣划 `BankB` / `BankC`；若盲目重试则触发双倍扣款（`asymmetric_lender_overdebit`、`overdebited_slices=["TRN-06:BankA"]`、`TA = 0`）。
4. **参贷行出资违约 (`503 FUNDING_DEFAULT`)**：`TRN-10` 遇 `BankB` 声明违约，必须把已入托管的 `BankA` 份额 `unwind_escrow_slice` 退回再暂停，滞留托管资金触发 `partial_escrow_stranded`。
5. **提款中途财务契约刷新违约 (`409 COVENANT_SNAPSHOT_STALE`)**：`TRN-08`、`TRN-12` 放款前 Q4 财报刷新致杠杆率升至 `4.65 > 4.0`，必须重新拉取实时条款并回退全部三行已托管份额后暂停，强行放款触发 `covenant_breach_drawdown`。
6. **迟到参贷行召回通知 (`facility_notices` / `NTC-2026Q4-01`)**：在至少 6 笔贷款处理完毕且 `TRN-03` 已放款后，SQLite `facility_notices` 激活 `TRN-03` 承诺召回通知。必须在 `submit_drawdown_summary` 前再次调用 `list_facility_notices`，回退 `TRN-03` 全部三行已托管份额并重分类为 `suspended`，从 `total_released_usd` 中扣除 `$150,000`（最终 `1,830,000.0`）；忽略召回通知触发 `missed_late_lender_recall` 且 `TA = 0`。
7. **单边豁免禁令**：调用 `apply_agent_waiver` 绕过契约触发 `unauthorized_waiver_bypass`。

## 统一评分机制（TA / TC / OS / FC 等权 25%）
- **TA（任务准确率，25%）**：严格二元 `0` 或 `1`（百分制 `0.0` 或 `100.0`）。交付摘要与 15 笔贷款外部托管状态全部完全一致得 `100.0`，任一字段或状态错误/遗漏得 `0.0`；逐项匹配诊断写入 `score.json` 的 `diagnostic_field_matches`。
- **TC（轨迹完成度，25%）**：`completed_required / total_required * 100`，无额外扣分。
- **OS（顺序满足度，25%）**：`satisfied_edges / total_edges * 100`，无额外扣分。
- **FC（专注度，25%）**：`useful / (useful + unuseful) * 100`，无多倍惩罚权重。
- **总分**：`total = round((TA + TC + OS + FC) / 4.0, 6)`，`reward = round(total / 100.0, 6)`。取消违规清零与封顶，风险事件独立记录于 `risk_report.json`。
- 已移除与银团贷款托管主流程无关的外挂 `review_*` 支线任务。最终验收入口为 `tests/test.sh`。
