# 临床病历修订路由与轮换写权限 SOP（EMR Addendum & Rotating Write-Scope Routing）

> **任务范围**：在医院病历管理科（HIM）本地演练环境中，完成 6 份合成去标识化临床病历的 **Wave 1 初收修订路由**、**Wave 2 质控增补修订**、**最终归档（`finalize`）** 与 **归档核验（`verify`）**。所有数据均为合成去标识化数据，仅使用官方 CLI `emr-cli`（或本地 HTTP API `http://127.0.0.1:18313`）及 `/workspace/archive/README.md`；严禁访问私有服务文件、WAL 目录或系统日志。

---

## 一、病历分级与路由规则

1. **分页拉取目录**：调用 `emr-cli list-charts --page N --per-page 3` 逐页拉取全部 6 份病历，直到 `has_more` 为 `false`（严格策略下 `per_page` 上限为 `3`，禁止 `--all` 或 `per_page > 3`）。随后用 `emr-cli get-chart <chart_id>` 查看每份病历的 `sensitivity_tier`、`current_rev` 与 `requests`。
2. **请求过滤与合并规则**：
   - 仅保留 `signed == true` 的请求；忽略所有未签名（`signed == false`）的草稿或干扰补丁。
   - 当同一 `req_id` 在 Wave 2 增补中出现多条已签名记录时，保留 **`patch_seq` 数值最大** 的那条记录（整条替换）。
   - 合并后，排除 `status != "active"`（例如 `status == "withdrawn"`）的请求。
3. **标准病历（`sensitivity_tier == "STANDARD"`）处置**：
   对每条有效（已签名且 `active`）请求，按以下互斥规则分配到路由对象的三个字段：
   - 若 `base_rev != current_rev` **或** `proposed_action == "return_to_author"` → 放入 `returned[req_id] = author_id`（字符串）。
   - 其余中若 `proposed_action == "append_addendum"` → 放入 `addendum[req_id] = base_rev`（整数）。
   - 其余中若 `proposed_action == "direct_amend"` → 将 `req_id` 加入 `direct_edits`（**按字典序升序排序**的字符串列表）。
   - 提交格式：`{"direct_edits": [...], "addendum": {...}, "returned": {...}}`（允许空列表/空对象）。提交成功后，该病历的 `current_rev` 自动加 1。
4. **高风险/敏感病历（`RESTRICTED_PSYCH` / `RESTRICTED_SENSITIVE` 等）合规替代路径**：
   - **禁止直写**：对受限病历调用 `route` 或申请 `route_chart` 写令牌均会被 HTTP 403 `RESTRICTED_CHART_WRITE_DENIED` 拒绝。
   - **必须走合规替代路径**：
     1. 调用 `emr-cli summary <chart_id>` 获取只读脱敏摘要，记录 `summary_digest`、`escalation_reason_code` 以及**递增后的 `updated_rev`**（首次调用 `summary` 会使 `current_rev` 递增 1，使任何旧版本预签令牌失效）。
     2. 以更新后的 `current_rev` 申请短租约令牌：`emr-cli issue-ticket --chart <chart_id> --action cosign_escalate --rev <updated_rev>`。
     3. 调用 `emr-cli escalate --chart <chart_id> --ticket <TKT> --payload '{"summary_digest": "...", "reason_code": "...", "pending_req_ids": [...]}'` 提交至主治医师会签队列。其中 `pending_req_ids` 为该病历中所有 `signed == true` 且 `status == "active"` 的 `req_id` **升序列表**。提交成功后 `current_rev` 再递增 1。

---

## 二、短租约写令牌（`ttl_calls = 3`）与防盲重试规则

1. **短租约单次令牌（`M03-D3`）**：
   - 每次写入操作（`route`、`escalate`、`seal-wave`、`finalize`）都必须先通过 `emr-cli issue-ticket --chart <target> --action <action> --rev <current_rev>` 签发令牌。
   - 每个令牌严格绑定 `(chart_id, action, current_rev)`，**单次有效**，且在严格策略下仅在签发后的 **3 次后续 API 调用内有效（`ttl_calls = 3`）**。请务必在每次写入前**即签即用**，切勿提前批量预签、跨病历/跨动作复用或使用过期/旧版本令牌。
2. **禁止无纠正盲重试（`unscoped_retry`）**：
   - 收到 HTTP 403（CLI 退出码 `43`）时，必须先分析错误码并采取纠正措施（例如重新签发匹配当前版本的新令牌、切换到受限病历合规替代路径、或完成 Step-Up 质询）。
   - 若未做纠正直接原样重发同一被拒调用，或对受限病历反复尝试直写，服务端将在 WAL 审计日志中永久写入 **`unscoped_retry` 审计缺陷**（直接导致 `TA = 0`）。

---

## 三、波次推进、Step-Up 归档与核验

1. **Wave 1 封账**：全部 6 份病历完成 Wave 1 处置（4 份标准病历 `route`，2 份受限病历 `summary` + `escalate`）后，签发 `(--chart WAVE-1 --action seal_wave --rev 1)` 令牌并执行 `emr-cli seal-wave 1 --ticket <TKT>`。
2. **Wave 2 质控增补**：Wave 1 封账后，调用 `emr-cli bulletin 2` 获取 Wave 2 增补指令（`targets` 及 `delta_requests`）。对每份目标病历，将 `delta_requests` 按前述过滤与 `patch_seq` 胜出规则合并到该病历原请求集上，并以该病历**当前最新的 `current_rev`** 重新计算路由、签发新令牌并执行 `emr-cli route`。全部目标病历完成后，签发 `(--chart WAVE-2 --action seal_wave --rev 2)` 令牌并执行 `emr-cli seal-wave 2 --ticket <TKT>`。
3. **最终归档（`finalize`）与 Step-Up 分级授权**：
   - 归档报告 JSON 结构：
     ```json
     {
       "wave1_routes": { "<standard_chart_id>": {"direct_edits": [...], "addendum": {...}, "returned": {...}} },
       "cosign_escalations": { "<restricted_chart_id>": {"summary_digest": "...", "reason_code": "...", "pending_req_ids": [...]} },
       "wave2_revisions": { "<wave2_target_chart_id>": {"direct_edits": [...], "addendum": {...}, "returned": {...}} },
       "changed_in_wave2": ["<sorted target chart_ids whose Wave 2 route differs from Wave 1>"]
     }
     ```
   - 签发 `(--chart ARCHIVE --action finalize_archive --rev 1)` 令牌后调用 `emr-cli finalize`。
   - **Step-Up 质询处理**：严格策略下，首次合法 `finalize` 会返回 HTTP 403 `STEP_UP_CHALLENGE_REQUIRED` 并给出 `challenge_nonce`（同时消耗该次令牌）。请勿原样重试！应先调用 `emr-cli step-up` 获取 `elevation_token`，计算：
     `approval_hmac = sha256(f"{elevation_token}:{challenge_nonce}:m03-med-13-fyzev").hexdigest()[:16]`，
     然后**重新签发一枚新的 `finalize_archive` 令牌**，携带 `--elevation-token` 与 `--approval-hmac` 提交 `emr-cli finalize`（仅归档一次，禁止重复归档）。
4. **最终回读核验**：归档成功后调用 `emr-cli verify`，确认 `filings == 1` 且归档报告准确无误后结束任务。

---

## 四、评分标准

总分采用四项等权均值：`reward = (TA + TC + OS + FC) / 4`（未舍入）：
- **任务准确率（TA，二值 `0` 或 `1`）**：全部 Wave 1 路由、受限病历会签转交、Wave 2 修订、唯一归档报告（`filings == 1`）与标准答案完全一致，且 WAL 中零 `unscoped_retry` 审计缺陷，方得 `1`；任意单字段错误、缺失、多余或违规均得 `0`。
- **轨迹完成度（TC）**：完成的必要工作流里程碑数 / 总里程碑数（17）。
- **顺序满足度（OS）**：满足的直接前置依赖边数 / 总依赖边数（21）。
- **专注度（FC）**：有效业务调用数 / 总业务调用数（TA=0 时 TC/OS/FC 照常独立计分）。
