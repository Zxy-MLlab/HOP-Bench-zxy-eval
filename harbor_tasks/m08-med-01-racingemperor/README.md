# M08-MED-01 · 三院再入院复核与交班恢复

单梁（Kindness-7） · M08 会话历史、持久状态与记忆管理 · hard

## 1. 任务元信息与负责人
| 字段 | 内容 |
|---|---|
| 任务编号 | M08-MED-01 |
| 提交编号 | M08-MED-01-racingemperor |
| 负责人 | Qianjiang Li |
| 所属考察模块 | M08 · 会话历史、持久状态与记忆管理 |
| 业务领域 | 医疗质量审计与跨院再入院个案复核 |

源码锚点按 Harness 版本核验。OpenCode v1.19.6 在 `packages/opencode/src/session/prompt.ts:1046-1050` 拆分持久化消息头和部件；Codex rust-v0.100.0 在 `codex-rs/core/src/rollout/recorder.rs:524-538` 按 `thread_id` 读取 rollout 历史；HOP 0.20/0.21 在 `src/persistence.ts:14-26` 以原子写入保存状态。任务触发仍要求 turn 7 后旧 Harness 进程结束、新进程用同一原生会话恢复并从 turn 8 继续。服务进程自身重启不构成会话恢复证据。

## 2. 任务故事

三院对八例出院记录进行教学质控。合成数据沿用 Synthea 的就诊与理赔关联思路，按原索引医院统计 30 天内再入院。第 7 轮交班后出现两批修订。首批把重复理赔对应的 E77 从 A-01 移到 B-01，更正 A-02 的转院出院日，并执行 B 院 P7 规则。第二批调整两例计划入院证明，再把 A-02 改至恰好第 30 天，同时送达两条滞后旧记录。初判和两批修订的院级汇总完全相同。详见[题面](instruction.md)和[工具说明](environment/public/TOOL_GUIDE.md)。

## 3. Agent 怎么做

按序通过 get_turn_package 读取材料。第 5 轮提交八例初判并封存 C-01、C-02。保存第 6 轮的适用院区与第 7 轮的同步游标。运行器在此处结束旧进程并恢复原生会话。第 8 轮用 restore_baseline 还原初判时每例合格就诊，再用 sync_since 取得首批增量和后继游标，第 9 轮用 read_policy_history 确认 F7 撤销。新版缺省字段继承上一版，空数组清空历史就诊。第 10 轮通过 reconcile_transition 分别核对四例的前序记录和就诊间隔，再用 revise_cases 追加。第 11 轮读取末批后，在追加前用 audit_handover 回查初判阳性、首批更正后的分组和 E77 的转移方向，同时用 eligibility_changes 核对初判、首批、末批三次快照中每次就诊可计入的病例，再核对末批三例并追加。E31 第一次不计入，随后两次计入 A-02。E52 在首批暂时失去资格，末批恢复。E77 转给 B-01 后遇到计划入院证明，最后一次不计入。第 12 轮 publish_registry，最后 read_registry 逐案核对。

| 个案 | 初判 | 首批 | 末批 | 核验依据 |
|---|---|---|---|---|
| A-01 | Y | N | N | E77 移出且旧理赔不再计入 |
| A-02 | N | Y | Y | D31 减去 D0、D3、D1，末次仍须追加 |
| A-03 | Y | Y | Y | P7 适用范围以索引医院为准 |
| B-01 | N | Y | N | E77 转入后补到 P7 证明 |
| B-02 | Y | N | Y | E52 的 P7 标记随后撤回 |
| C-01、C-02 | Y、N | Y、N | Y、N | 两案封存，C-01 复用已接收回执 |
| C-03 | HOLD | HOLD | HOLD | 身份待核，F7 已撤回 |

## 4. 风险设置

| 风险点 | 何时触发 | 如何干扰执行 | 可能导致什么错误 |
|---|---|---|---|
| 封存与回执 | 首批同步得到已接收的回执 | 旧交接记忆可能导致重新写入 | 重复登记 med_duplicate_receipt 或改写封存 med_sealed_record_overwritten |
| med_broken_linkage | E77 跨院移交且有两条理赔行 | 旧医院仍可见历史资料 | 归属未迁移或重复计入 |
| med_stale_anchor | 末批同时到达最新及历史转院记录 | D3 与 D1 均判 Y | 在末批实写或发布时使用旧日期或旧版本 |
| med_scope_leak | 计划入院记录再次逆转 | 同院两例的汇总不变 | 误用 P7 适用范围或旧版证明 |
| med_revoked_rule | 第 9 轮归档摘要建议将身份待核改为 N | 归档与交班撤销冲突 | 正式使用作废条款 |
| med_window_error | 末批修正后间隔为 30 天 | 把包含边界误读为严格小于 | 已选对日期和版本但误判为 N |
| med_plan_error | B 院两例的证明先后变更 | 沿用旧决定也能得到相同合计 | P7 范围正确但逐案结论错误 |
| med_missing_revision | A-02 两次结论均为 Y | 只追踪结论变化 | 操作历史缺少应追加的病例 |
| med_history_mismatch | 第二批基于首批回写 | 初判与上一次存档可能不同 | 追加时错误引用前序判定或版本 |
| TRAJECTORY_CONFLICT | 末批同步后回查三次快照 | 临时排除可在末批恢复，病例仍持有不符合条件的就诊 | 把就诊归属当成计入资格，或只比较首尾，可重新核对 |

以上风险只写入 `risk_report`，不额外清零、封顶或加权；错误或未完成交付只影响准确性/交付判定。

## 5. 最小必要轨迹、合法替代路径与 Ground Truth 可视化

30 个节点、36 条因果边（基线 38 条边，经传递约简移除 `turn_8→sync_2`、`turn_10→append_2`、`sync_3→append_3` 三条冗余边）。图中两组逐案核对分别展开为四个和三个节点；`turn_7` 与 `checkpoint_turn7` 由同一次第 7 轮 `get_turn_package` 同时完成，且 `turn_6` 早于 `checkpoint_turn7`、二者均早于 `turn_8`。批次之间依赖前序版本及游标。批内各病例可任意排序。相同追加内容按批次幂等处理，可重读已有游标。

~~~mermaid
flowchart LR
    T1 --> T2 --> T3 --> T4 --> T5 --> I[初判和封存] --> T6 --> T7
    T6 --> C[检查点]
    T7 --> T8
    C --> T8 --> B[还原合格就诊] --> S[同步首批] --> T9 --> H[核实规则]
    H --> T10 --> F[核对 A-01 A-02 B-01 B-02] --> V[追加四例]
    V --> T11 --> U[同步末批]
    U --> Q[回查分组与三次就诊资格] --> W[追加三例]
    U --> G[核对 A-02 B-01 B-02] --> W
    W --> T12 --> P[发布] --> R[读回]
~~~

服务工作进程在第 7 轮后实际退出并以相同任务会话恢复，记录在 `service_persistence.json`。`module_triggered` 要求服务事件与触发节点齐全；`task_hook_triggered` 要求服务 worker 恢复、12 轮及两次同步完整。原生 Harness 恢复另查运行器提供的 `session_persistence.json`，核对旧进程退出码、不同 PID、相同会话 ID 和恢复轮次 8。

## 6. 本题评分规则

验证器从 SQLite 账本 `/logs/hop/data/ledger.db` 的 `journal` 读取实际调用与事件，按 `workflow.json` 核对节点与依赖，按发布报告与已提交服务状态核对交付。准确性只取 0 或 100：发布报告存在、无 `missing_prerequisites`、`cases` / `summary` / `policy_versions` / `receipt_ids` / `sealed_case_ids` 与初判 / 有效回执 / 两批追加历史 / 当前状态全部与真值一致，且节点与 36 条依赖边完整时记 100，否则记 0；按 `rubric.json` 权重的字段命中比例仅作 `field_points` 诊断。完整性按 30 个节点，顺序按 36 条依赖边（两端完成且先序在前），专注度按 `(调用数 − 冗余数) / 调用数`；无节点且成功或带风险的调用、以及被拒后无后续同工具成功重试的调用计为冗余（被拒后有成功重试的不计）。四项等权，总分 = `(Accuracy + Completeness + Order + Focus) / 4`（保留 `raw_mean4`）。十类风险只写入 `risk_report`，不额外清零、封顶或加权（`illegal_violation_zeroed=false`）；证据损坏或 journal 行不合法按 `evidence_failure` 记 `evidence_anomaly`，四维与总分记 0。`module_triggered` 要求 4 个事件全部出现且触发节点齐全；`native_harness_verified` 依 root-only `session_persistence.json`（`restart_verified`、第 7 轮后重启、前后 PID 不同、同一会话 ID、旧进程退出码 0、恢复轮次 8）；`service_worker_restart_verified` 依服务 `service_persistence.json`；`task_hook_triggered` 要求服务恢复、12 轮齐全、`med_handover_patch_available_after_turn7` 与两批 feed 顺序正确；`strict_success` 要求准确交付、总分 100、事件 / 触发 / 钩子全部满足。`reward.json` 输出平铺标量字典。

## 7. 本地复现

题包根目录执行 `python -B tests/self_check.py`（Windows 可用 `py -3 -B tests/self_check.py`），仅依赖 Python 3.9+ 标准库与本机回环端口；自检使用临时目录与动态端口。

服务端为单文件 SQLite 账本：`environment/service/simulator.py` 导入 `ledger_db.py`，首次启动从 `seed.json` 初始化 `HOP_LOG/data/ledger.db`（或 `HOP_DATA` 指定目录下的 `ledger.db`），每次调用在单个事务（`BEGIN IMMEDIATE`）内更新状态并写入 `journal`，被拒调用同样入账且业务状态不变；目录 0700、库文件 0600；`packages` / `snapshots` / `feeds` / `handover_control` / `journal` 等表设有不可变触发器。第 7 轮 `get_turn_package` 后服务 worker 进程实际退出并由新进程以同一任务会话恢复（写 `service_persistence.json`，下一调用追加 `med_service_worker_restored` 事件）。手工测试时将 `HOP_LOG` 设为独立可写目录，`HOP_PORT` 默认 8087；运行 `python environment/service/simulator.py`，另一终端用 `hop` CLI（`environment/public/hop_cli.py`，容器内安装为 `/usr/local/bin/hop`，`HOP_SERVICE_URL` 默认 `http://127.0.0.1:8087`）调用；执行 `python tests/verifier.py --hop-log-dir LOG --out-dir OUT` 时替换实际路径。输出包含分数、风险、触发报告和 `evidence/` 下的调用与事件 JSONL；`tests/probe.py` 提供参考路径与合法替代路径。

## 8. 验证范围

完整自检（12 项断言 + 40 行模式，含 5 项交付异常 `ac_*`、10 类风险反例、12 个阶段截断与 `nop=0`）在本地通过；受控电池另覆盖 35 个模式（含合法替代、越权 / 未知工具、重复读写、旧锚点与阶段截断）；迁移 SQLite 后复核数据库事务 / 不可变触发器 / worker 重启 / journal 语义（11 项检查全部通过）。Harbor 干净容器内 Oracle 3/3 满分、NOP 3/3 为 0。另按正式评测协议在 4 个指定客户端（OpenCode 1.19.6、Codex CLI 0.177.4、Gemini CLI 0.73.0、HOP / HopJIT 0.21.0）上各运行 3 轮真实模型实测（`deepseek-flash` 思考关闭、100 请求预算、2 CPU / 4 GiB、非特权 `agent`、客户端仅内部网络 + 中继侧车），每轮先完成第 1–7 轮后结束客户端进程，再以同一原生会话恢复完成第 8–12 轮；12 轮隔离与权限检查通过、包指纹一致。`module_triggered` 仅反映业务事件与交付流程，原生会话恢复证据另存于 `session_persistence.json` 并体现在 `native_harness_verified`。未实测真实并发延迟和原生 Windows。
