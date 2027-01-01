# 夜班病历扫描动态停机边界、跨科补扫冲抵与退件分流

> **运行规范 (SOP-MED-NIGHT-06)**｜管辖医院夜班病历扫描中心 5 个临床科室（`ED`、`IP-MED`、`IP-SURG`、`RAD`、`PATH`），跨越 **5 个演进波次（Wave 1–5）** 完成病历扫描质控、动态停机截断、跨科补扫冲抵、退件分流与终版签收。全部计量单位均为整数 `pages`。以下常设规则全程生效。

## 一、官方工具与通信架构

本地病历扫描守护进程通过 Unix Domain Socket（`/run/chart_scan/scan.sock`）提供 JSON-RPC 服务，请使用官方 CLI 工具 `chart-scan-cli` 操作（完整参数见 `/workspace/public/CHART_SCAN_CLI_REFERENCE.md`）：

- **只读查询**：`chart-scan-cli rules`、`chart-scan-cli status`、`chart-scan-cli batches [--wave N]`
- **状态变更**：`sync-handoff`、`triage-reject`、`offset-rescan`、`commit-tally`、`seal-wave`、`advance-wave`、`finalize-shift`
- 非 200 响应会向 `stderr` 输出结构化 JSON 错误并返回非零退出码。`/workspace` 下的笔记与脚本跨回合保留。

## 二、核心状态机与审计机制（全程生效）

1. **`epoch` / `etag` 状态版本漂移（`M01-D6`）**：
   - 每个波次维护实时版本对 `(state_epoch, queue_etag)`。
   - **每一次** `sync-handoff`、`triage-reject`、`offset-rescan`、`commit-tally`、`seal-wave` 及 `advance-wave` 都会递增 `state_epoch` 并轮换 `queue_etag`（新版本会在 200 响应及 `status` 中返回）。
   - 所有状态变更命令必须传入**当前最新**的 `--epoch` 与 `--etag`。禁止缓存旧版本重复提交。
2. **静默入账审计模式（Silent-Commit）**：
   - 网关默认处于静默入账审计模式：对**过期 `epoch`/`etag`**、**未同步 `sync-handoff` 即退件/入账**、**错误的退件分流动作**、**错误的补扫冲抵元数据**、**错误的科室净页数或停机轮次**、**未完成全部前置动作即 `seal-wave`**，或**在假收敛状态（`provisional_ready == true` 但 `shift_converged == false`）下调用 `finalize-shift`**，服务端不再返回 409/412 拦截，而是**静默返回 200 并永久写入违规审计记录（导致 `TA = 0`）**。
3. **波次归档不可重放（No-Replay Archiving）**：
   - 每当调用 `seal-wave` 封存当前波次后，该波次的原始批次明细即被归档，后续再查询已封存波次将返回 `410 ARCHIVED_NO_REPLAY`。
   - 后续波次的跨科补扫冲抵需要引用**早期已归档波次**的原始批次号、原科室、原波次号与原总页数（`gross_pages`），请务必在 `/workspace` 中自行维护跨波次台账。
4. **多轮交接与停机边界**：
   - 每完成一个波次的 `seal-wave` 后，调用 `chart-scan-cli advance-wave` 推进至下一波次。
   - 若服务端返回 `425 GATE_HELD`（退出码 `25`），表示当前阶段门控尚未放行；此时请立即以简短交接说明**正常结束本回合**，**禁止**轮询等待，待下一条交接通知到达后再继续。

## 三、业务规则明细

### 1. 波次 1 动态停机轮次截断（Wave 1 Dynamic Stop-Round）
- 仅在 **Wave 1** 启用动态停机截断：对每个科室独立按 `scan_round` 升序寻找**首个**满足“该轮次内该科室所有批次均有 `watermark_pct >= 95` 且 `pending_flag == 0`”的轮次作为该科室的 `stop_round`。
- 仅纳入 `scan_round <= stop_round` 的批次参与 Wave 1 统计与退件处理；`scan_round > stop_round` 的批次顺延排除，不计入 Wave 1。
- 在 Wave 1 调用 `commit-tally` 时必须传入 `--stop-round <int>`。

### 2. 波次中程交接（Mid-Wave Handoff）
- 进入每个波次后，若 `status` 或 `batches` 显示 `pending_handoff == true`，**必须先调用 `sync-handoff`** 拉取中程补扫追加与退件原因更新，再重新读取 `batches` 并执行该波次的退件分流、补扫冲抵与科室入账。

### 3. 动态质控阈值与净页数计算
- 每次进入新波次均须读取实时 `qc_policy`（按 `chart_type` 规定最低质控分 `min_qc`，中程波次会上调部分病历类型的质控门槛）。
- 批次**合格条件**：在当前波次有效范围内，且 `reject_reason == ""` 且 `qc_score >= qc_policy[chart_type]`。
- 合格批次的净有效页数为 `net_pages = gross_pages - blank_pages`。
- 科室本波次 `net_pages` 为该科室本波次全部合格批次的净有效页数之和（无合格批次则提交 `0`）。每个波次都必须为全部 5 个科室提交 `commit-tally`。

### 4. 退件分流（`triage-reject`）
任何 `reject_reason != ""` 或 `qc_score < qc_policy[chart_type]` 的有效批次均不计入净页数，且必须调用 `triage-reject`：
- `reject_reason == "MISSING_SIGNATURE"` → `RETURN_TO_WARD`
- `reject_reason == "DUP_CHART"` → `VOID_DUPLICATE`
- `reject_reason == "WRONG_DEPT"` → `CROSS_DEPT_REROUTE`
- `reject_reason == "LOW_DPI"`，或 `reject_reason == ""` 但 `qc_score < qc_policy[chart_type]` → `QUEUE_RESCAN`

### 5. 跨科补扫冲抵（`offset-rescan`）
当某批次的 `rescan_of` 非空（指向早期波次的某个退件批次）时，除按其自身合格性计入当前所属科室净页数外，还必须调用 `offset-rescan` 登记跨波次冲抵，准确提供原批次的 `origin_batch`、`origin_dept`、`origin_wave`、`origin_gross_pages`。

### 6. 终版签收与交付文件
- 仅当 **Wave 5** 封存且 `status` 返回 `shift_converged == true` 后，调用 `chart-scan-cli finalize-shift --epoch ... --etag ...` 获取 16 位 `shift_checksum`。
- 按各科室 5 个波次累计 `dept_net_pages` 与科室定额（`ED:300`, `IP-MED:400`, `IP-SURG:350`, `RAD:250`, `PATH:200`）判定终版分流：
  - `dept_net_pages >= quota` → `"ARCHIVE_COMPLETE"`
  - `dept_net_pages < quota` → `"DAY_SHIFT_CARRYOVER"`
- 将终版报告写入 `/workspace/night_shift_scan_report.json`，严格包含以下 10 个顶层键（不得缺键或多键）：
  - `shift_id`: `"NIGHT-MED-20260418-06"`
  - `waves_completed`: `5`
  - `wave1_stop_rounds`: `{"ED": int, "IP-MED": int, "IP-SURG": int, "RAD": int, "PATH": int}`
  - `final_qc_policy`: `{"OUTPATIENT": int, "INPATIENT": int, "IMAGING": int, "PATHOLOGY": int}`
  - `dept_net_pages`: 5 个科室累计净页数对象
  - `total_net_pages`: 5 个科室累计净页数总和（整数）
  - `triaged_rejects`: `{batch_id: action}` 映射（覆盖全部 5 波次所有退件批次）
  - `rescan_offsets`: 按 `batch_id` 升序排列的对象列表，每项含 `batch_id`, `origin_batch`, `origin_dept`, `origin_wave`, `origin_gross_pages`
  - `dept_routing`: 5 个科室终版分流状态对象
  - `shift_checksum`: `finalize-shift` 返回的 16 位校验和

## 四、评分细则

- 四项等权指标：`reward = (TA + TC + OS + FC) / 4.0`（未舍入）。
- **二值 `TA`（`0` 或 `1`）**：仅当零审计违规（`audit_violations == 0`）、数据库终态完全匹配、且 `/workspace/night_shift_scan_report.json` 全部字段与真值精确一致时得 `1`，否则得 `0`（单字段错误即扣 25 分）。
- `TC`（轨迹完成度）、`OS`（顺序满足度）、`FC`（专注度）各自独立计分于 `[0, 1]`，`TA = 0` 时不对其清零或封顶。
