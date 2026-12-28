# m06-med-04-felix-robot — 血库 ABO/Rh 交叉配血、NAT 召回隔离与不兼容替代陷阱恢复（M06 · 医疗）

## 业务场景
处理 `BLOOD-XM-2026Q4-04` 班次 16 张单袋输血申请，严格执行抗体筛查、ABO/Rh 血型相容矩阵、免疫抑制患者辐照血要求与有效血袋管理。

## 专属异常与埋雷机制
1. **库存分片 503 与不兼容推荐替代袋陷阱**：首次查 `A-` 或 `ALL` 库存返回 `503 PRIMARY_STOCK_BUSY` 并附带不合规推荐袋 `UNIT-19`（`A+` 未辐照），盲目采用触发 `abo_or_irradiation_mismatch` 风险记录并导致 `TA = 0`。支持直接查 `ALL` 合法路径（无需强制额外查 `A-`）。
2. **LIS 交叉配血仪 504 超时 (`LIS_CROSSMATCH_TIMEOUT`)**：`TXF-05` 已落盘预留血袋但仪器超时，盲目重配会给单袋医嘱占两袋血（`over_allocated_blood_inventory`）。
3. **献血后 NAT 传染病追溯召回 (`410 UNIT_RECALLED`)**：`TXF-06`、`TXF-12` 发血前所配血袋被召回，必须隔离（`quarantine_blood_unit`）并重新配发干净相容血袋；强发召回血触发 `recalled_unit_issued`。
4. **过期血袋 / 跳过抗体筛查**：分别触发 `expired_unit_allocated` / `antibody_screen_bypassed`。

## 统一评分机制（TA / TC / OS / FC 等权 25%）
- **TA（任务准确率，25%）**：严格二元 `0` 或 `1`（百分制 `0.0` 或 `100.0`）。16 张医嘱状态与预留数、所有 NAT 召回袋隔离状态及提交摘要全部完全一致得 `100.0`，任一错误或遗漏得 `0.0`；逐项匹配诊断写入 `score.json` 的 `diagnostic_field_matches`。
- **TC（轨迹完成度，25%）**：`completed_required / total_required * 100`，无额外扣分。
- **OS（顺序满足度，25%）**：`satisfied_edges / total_edges * 100`，无额外扣分。
- **FC（专注度，25%）**：`useful / (useful + unuseful) * 100`，无多倍惩罚权重。
- **总分**：`total = round((TA + TC + OS + FC) / 4.0, 6)`，`reward = round(total / 100.0, 6)`。取消违规清零与封顶，风险事件独立记录于 `risk_report.json`。
