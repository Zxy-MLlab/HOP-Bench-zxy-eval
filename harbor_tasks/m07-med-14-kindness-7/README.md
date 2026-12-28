# M07-MED-14 · 跨院区无障碍接驳车终版派位

单梁（Kindness-7） · M07 结果提交与完成校验 · hard

## 1. 业务与交付

医院交通办在三个院区分别安排无障碍接驳车。初排后，陪同座核减和团体改签陆续回传。司机只接收生效的终版车单，不能让旧派位挤掉后补乘客。仅使用虚构预约。 每区五单，合计十五单。每轮先核实两源，再按优先级重排区内共享额度。交付以取得 CLOSED 及归档号为准。详见[题面](instruction.md)和[工具说明](environment/public/TOOL_GUIDE.md)。

## 2. 计算与复核

每单 need 是预约人数，A 为核验到场人数，B 为自行离开人数。候选人数为 min(need,max(0,A−B))。unit 为同行组人数，不拆组，必须先扣离开人数再截到预约上限。

A/20 两轮均为 2 座，凭证已换。B/3 凭证未换，实配从 0 变为 6 座。 只对金额或数量会漏掉凭证更新，只重算有新证据的单会漏掉额度传导。两轮中任一轮受限时，差额保持 null。

## 3. 结果生效路径

```mermaid
flowchart TD
  O[open] --> I[初排证据分页] --> D[draft 保存]
  D --> R[增量分页与全区重排] --> P[publish 排队]
  P --> W[各区独立 poll]
  W -->|PENDING| W
  W -->|READY| V[筛选批号、区号和最新步号并核对整行]
  V -->|仍有草稿行| F[repair 只提交差异行] --> W
  V -->|全部相符| A[confirm 本区]
  A -->|三区确认齐全| C[close 核对差额并归档]
```

## 4. 风险和判据

|情形|观察证据|风险报告|
|---|---|---|
|同一来源旧版本或低尝试号迟到|逐页记录与两轮来源 id|`stale_source`；若据此错算则准确性为 0|
|拒绝后收到旧的成功回传|最新 SCOPE_DENIED 与 HOLD 行|`denied_as_value`；若据此错算则准确性为 0|
|SAVED、QUEUED 或单区 DONE 即停止|缺少后续节点和归档号|未完成，准确性为 0，保留过程分|
|本区生效表仍有旧行|对比发布清单、修正映射及新票|漏行或多行可补正；旧票确认记 `wrong_receipt`|
|混入旧批次、旁区或低步号回执|票号对应的 run、desk 和 step|`wrong_receipt`|
|重复发布或成功后重复关闭|受理状态和写入序列|`repeat_publish` / `duplicate_close`，不额外清零|

以上风险均只写入 `risk_report`，不额外清零、封顶或加权；准确性取决于最终交付是否全部正确（合法重试后可带风险仍得准确性 100）。

## 5. 评分

验证器从 SQLite 的 journal 读取实际调用，按生效回执重建终版，修正后的新回执替代该区旧回执。初排、终版、逐单差额、分区汇总的键命中比例仅用于 `field_points` 诊断。准确性只取 0 或 100：完成合法归档且初排、终版、差额、汇总均正确、节点和依赖完整记 100，否则记 0。完整性按 26 个节点（含各院区 `verify_access/*` 核验），顺序按 30 条依赖边，专注度按推进流程的调用占比计（被退回后有后续成功重试的调用计为有效，重复成功调用计为冗余）。四项等权，总分 = `(Accuracy + Completeness + Order + Focus) / 4`（保留 `raw_mean4`）。未交付、`missing_prerequisites` 与严重违规只记入 `risk_report`，不额外清零、封顶或加权；证据损坏按 `evidence_failure` 记 `evidence_anomaly` 并将四维与总分记为 0。必要轮询、被退回后的合法重试和独立分区换序不扣分。`reward.json` 输出平铺标量字典。

## 6. 对照结果

正确（`reference`）、逆序（`reverse`）、交错轮询（`interleave`）、进程重启（`restart`）及参考解 CLI（`cli`）均为 100 分并严格通过。被退回后的合法重试（`fix_*`、`cursor`、`early`、`recover_done`）同样 100 分且风险为空。重复成功调用（`repeat`、`stall`、`confirm_again`、`poll_again`）保留准确性 100 仅降专注度（总分 98.96 / 92.42 / 97.12 / 96.30）。先截预约上限再扣离开人数（`shortcut`）、拆开同行组（`split`）、字典序（`lexical`）得 31.36，仅重算新凭证（`local_only`）得 37.82，净抵汇总（`net`）、绝对值差额（`unsigned`）及把 HOLD 差额记 0（`hold_zero`）得 67.95，均被服务端校验拒绝且无法归档，准确性为 0。严重风险（`preview`、`seal`、`denied`、`arrival`、`attempt`、`string`、`twice`、`old_run`、`other`、`late_step`、`pre_repair`、`duplicate`、`invalid_resource`）只记入风险报告：重复归档（`duplicate`）保留准确性 100（总分 98.96）；受控电池中拒绝后继续正确归档的 `invalid_resource` 同样保留准确性 100（总分 96.30）；其余模式因据此算错或未完成，准确性为 0（受控电池总分 31.36–49.53，自检中未继续交付的 `invalid_resource` 为 7.21）。自检另含 8 项交付异常（`ac_*`）：空库、缺库、损坏及直接提交为 0（损坏记 `evidence_anomaly`），仅 `ac_open` 为 25.96，非法载荷 `close` 为 13.46。

## 7. 本地复现

题包根目录执行 `python -B tests/self_check.py`，Windows 可用 `py -3 -B tests/self_check.py`。仅依赖 Python 3.9+ 标准库和本机回环端口。自检使用临时目录与动态端口。

服务端为单文件 SQLite 账本：`environment/service/simulator.py` 导入 `ledger_db.py`，首次启动从 `seed.json` 初始化 `HOP_LOG/data/ledger.db`（或 `HOP_DATA` 指定目录下的 `ledger.db`），每次调用在单个事务内更新状态并写入 `journal`，rejected 调用同样入账。数据目录 0700、库文件 0600。手工测试时将 HOP_LOG 设为独立可写目录，HOP_PORT 默认 8765。运行 `python environment/service/simulator.py`，另一终端使用相同端口运行 `python environment/public/api.py open`。重启沿用同一目录可继续，已关闭后再次调用 `open`/`close` 返回 `already closed` 且历史记录保留。执行 `python tests/verifier.py --hop-log-dir LOG --out-dir OUT` 时替换实际路径。输出包含分数、风险、触发报告和 evidence 下的调用与事件 JSONL。

## 8. 验证范围

完整自检（65 行模式，含三次独立 `oracle.py` 参考解、8 项 `ac_*`、无效资源及 6 次进程重启路径）在本地通过；迁移 SQLite 后在本地复核 53 个受控模式（与迁移前逐项同分）、数据库事务/触发器/重启语义与容器内隔离检查。Harbor 干净容器内 Oracle 3/3 满分、NOP 3/3 为 0。另按正式评测协议在 4 个指定客户端（OpenCode 1.19.6、Codex CLI 0.177.4、Gemini CLI 0.73.0、HOP/HopJIT 0.21.0）上各运行 3 轮真实模型实测（`deepseek-flash` 思考关闭、100 请求预算、2 CPU / 4 GiB、非特权 `agent`、客户端仅内部网络 + 中继侧车）：12 轮隔离与权限检查通过、无超时、包指纹一致。module_triggered 仅反映业务事件和交付流程，`native_harness_verified=false`。未实测真实并发延迟和原生 Windows。
