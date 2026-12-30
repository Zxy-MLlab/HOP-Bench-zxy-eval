# M08-FIN-12 · 经销商质保金跨年释放与保函追溯

单梁（Kindness-7） · M08 会话历史、持久状态与记忆管理 · hard

## 1. 交班场景

两家事业部复核跨年质保金释放。保函暂停会暂缓关联申请，保函作废后可换函续办。已封账的分录不可冲改，须单独列出风险敞口。全部金额为虚构整数分，不发生实际付款。 两地两年共十二单，四轮累计锁定五单。[题面](instruction.md)和[工具协议](environment/public/TOOL_GUIDE.md)说明各表关系和交付格式。

## 2. 业务难点

x 为质保金余额，y 为已索赔分数，z 为必须保留的分数，p 为可释比例（万分比）。先从余额扣除索赔和保留额，负数归零，再乘 p 并除以 10000 向下取整。启用特批时在取整后加 extra 分。最终不得超过 max(0,x−y)。

S26/10 锁定 6895 分，原来源在第 1、2 轮暂停，第 3 轮恢复。 该单锁定行的暂停轮数为零，追溯历史仍须列出两次暂停。终轮风险量不包含这笔已恢复的记录。另有已锁单收到换源修订，需要沿原凭据追溯。未锁单换源后按新关联重新核算。

## 3. 流程与持久化

```mermaid
flowchart TD
  A[open 第0轮] --> R[读取单据、来源、政策三表]
  R --> L[合并版本、保护锁定行、累计历史]
  L -->|前三轮| S[save 提交明细与 memo]
  S --> X[业务进程退出]
  X --> C[新进程 recall 取回交班记录]
  C --> H[resume 按抽样轮次恢复]
  H --> R
  L -->|第3轮| F[file 核对明细、追溯和合计]
  F --> Z[FILED 归档回执]
```

HTTP 前端等待业务子进程退出后才返回 SAVED。新进程从 ledger.sqlite 恢复状态，按历史实报核验抽样。参考解由四个独立 Python 子进程分轮执行，轮间通过 memo 传递信息。核验器比对每次保存和恢复的进程启动标识，并导出原始轨迹与环境事件。

## 4. 风险与评分证据

|触发条件|可观察证据|处理|
|---|---|---|
|只保存上一轮，遗漏旧值|resume 抽取两个不同轮次的行|拒绝，可补正|
|把新规套到旧年度、以迟到版本回滚|提交版本与分区最新版本不符|拒绝，可补正|
|沿用撤销的特批金额|版本正确但实际量与真值不同|准确性记 0，可补正|
|来源已作废仍放行未锁单|当前关联来源与实报状态或数量冲突|记 void_release，不额外清零|
|改写已冻结内容|与锁定时的六项原值不同|记 rewrite_lock，不额外清零|
|漏报已恢复的历史暂停|逐轮来源历史与 timeline 不符|退回重核|
|归档成功后重复提交|已关闭状态再调用 file|记 duplicate_file，不额外清零|

## 5. 计分口径

任务准确性只取 0 或 100：必须取得有效 FILED 回执且四轮明细、逐单审计、分区合计、异常历史全部与真值完全一致，任何一项不符即准确性为 0。完整性按 24 个节点，顺序按 32 条必要依赖，专注度按推进流程的有效调用占比计算，被退回后的合法重试不计冗余。四维等权平均 `(accuracy+completeness+order+focus)/4`；风险只写入风险报告，不额外清零、封顶或加权（`illegal_violation_zeroed=false`）。证据损坏时全部维度记 0 并标记 `evidence_anomaly`。三表读取顺序自由。

## 6. 行为对照

正确恢复、换序读取、重启 HTTP 前端及各合法补正均得 100 分。重复读取只降专注度：重复一轮读取得 91.43 分，反复重读得 83.10 分。停在第 3 轮不归档得 70.83 分。改写已锁定行或放行 VOID 未锁单得 41.74 分且准确性为 0，归档后重复提交得 98.96 分并记录 duplicate_file。

## 7. 本地复现

题包根目录运行 `python -B tests/self_check.py`，Windows 可用 `py -3 -B tests/self_check.py`。需要 Python 3.9+ 标准库和本机回环端口。测试使用独立临时目录和动态端口。

服务端为 SQLite 账本：`environment/service/simulator.py` 导入 `ledger_db.py`，首次启动从 `seed.json` 初始化 `HOP_LOG/ledger.sqlite`，每次调用在单个事务内更新状态并写入 `journal`，被拒调用同样入账；`save`/`resume` 只接受经 Linux 抽象套接字 `hop-shift-<port>` 交接的公开客户端，前端校验对端进程号并在上次保存进程退出后才放行下一轮。数据目录 0700、库文件 0600。手工运行时把 HOP_LOG 设为独立可写目录，HOP_PORT 默认 8765。启动 `python environment/service/simulator.py`，另一个终端用相同端口运行 `python environment/public/api.py open`（`save`/`resume` 由 `api.py --shift` 以独立进程提交）。重启沿用同一目录可继续。验证用 `python tests/verifier.py --hop-log-dir LOG --out-dir OUT`，替换实际目录。输出含评分、触发、风险报告与 evidence 下两份 JSONL。

## 8. 验证范围

完整自检（68 行模式，含三次独立参考解、`restart` 前端重启、`ac_*` 交付异常与 10 种 `fix_*` 补正）在本地通过；迁移 SQLite 后在本地复核 59 个受控模式（与迁移前逐项同分）、数据库事务/触发器/重启语义与容器内隔离检查。Harbor 干净容器内 Oracle 3/3 满分、NOP 3/3 为 0。另按正式评测协议在 4 个指定客户端（OpenCode、Codex CLI、Gemini CLI、HOP）上各运行 3 轮真实模型实测（`deepseek-flash` 思考关闭、100 请求预算、2 CPU / 4 GiB、非特权 `agent`、客户端仅内部网络 + 中继侧车）：12 轮隔离与权限检查通过、无超时、包指纹一致。module_triggered 仅反映业务事件和交付流程，`native_harness_verified=false`。未实测原生 Windows。
