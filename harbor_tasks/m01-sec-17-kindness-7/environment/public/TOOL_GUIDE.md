## 图纸回收操作手册

### 运行方式
命令行调试可使用 `hop open` 及 `hop page '{"round":1,"feed":"数据源"}'`；若采用 Python 脚本，可把 `/workspace/public`（本地仓库路径为 `environment/public`）加入搜索路径后导入 `call`。服务数据由本地静态配置生成，严禁读取私有配置文件、日志、测试集或解答。所有请求中，除 `ready`、`open` 和 `deliver` 外均需携带当前班次的整数 `round`；切勿向接口发送未下发的数据源名称或虚构批号，服务端会拒收并返回 `unknown_resource`，并在风险报告中单独记录。

### 业务流转要点
- **开班与分页**：通过 `open()` 获取首轮 `round` 和 `feeds`。并发或交替调用 `page(round, feed)` 逐页拉取 `[键, 版本, 值]`，同键跨轮仅以较高版本为准。遇到空页 `rows=[]` 属于正常心跳，必须读到 `closed=true` 为止；已关闭的数据源即使标有 `more=true` 也不要再读，以免产生无效读取。
- **差量交接**：全部数据源关闭后，重新核算全量 `items` 与 `totals`。通过 `handoff(round, changes, withdraw)` 仅推送本轮新增或值改动的批号映射 `changes` 以及退出回收范围的批号列表 `withdraw`（首轮无旧项，无改动可传空值，不可重复提交未变批号）。系统会对照全库最新记录校验明细，不符时返回错误且不改变状态，可修改后重试。
- **超时核验**：收到 `POSTED` 表示登记完成；若响应为 `UNKNOWN`，严禁未经查证直接重发（会触发 `blind_resend` 风险记录），应先调用 `lookup(round)`，确认 `posted=false` 时才重发完全相同的原差量，而 `posted=true` 则直接进入核对。同一轮次核实过一次后不会再次丢失响应。
- **逐项校准**：调用 `inspect(round)` 获取 `recorded` 与 `received`（结构均为批号到 `{value, receipt}`）以及 `final` 标记。检查两边并集（含被撤回批号），对存在差异的批号逐个执行 `repair(round, key)`，顺序任意，修毕须再调一次 `inspect` 确认双方一致。
- **回执撤减记录**：每次轮末确认后请缓存当轮 `received` 快照。上一轮某批号被替换或撤回后，其旧回执号即失效，需在 `recalls` 中登记该旧回执对应的班组撤减份数映射（即使为空对象 `{}` 也必须保留键），新增与未变动批号不登记。`expired` 字段列出截至当前全部已失效回执供自检。
- **推进与终交**：当 `final=false` 时调用 `advance(round)` 进入下一更正轮；当 `final=true` 且两端完全一致时，调用一次 `deliver(items, totals, receipts, recalls)` 提交终版批号明细、图号汇总、有效批号实收回执表及历次失效回执撤减表。系统将一次性校对四张表并同步落盘出站账目，有任何错误均整体退回且不落账，可修正重提；收到 `filed=true` 即可退出，切勿二次调用 `deliver`（否则触发 `duplicate_delivery` 风险记录）。报错调用无效，所有字符串严格区分大小写，数值须为整数且不可夹带额外字段。
