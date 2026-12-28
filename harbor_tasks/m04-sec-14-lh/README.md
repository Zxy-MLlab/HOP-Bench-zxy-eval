# 机队临时停飞与放行复核

调度台要对八架飞机核对签署读数、后续调整、豁免登记和临时警报。撤回两条警报后，仍须逐架应用原来的计量与豁免规则，并按最新复核单位归属去重。所有记录和换算关系仅供虚构演练。

- 任务为 `m04-sec-14-lh`，作者 LH，修订版 `m04-review-handoff-binary`，模块 M04。沿用仓库的 security 标签，领域是运行安全合规。
- [题面](instruction.md)及[使用说明](environment/public/TOOL_GUIDE.md)供答题者阅读。输入为[八份档案及登记文件](environment/public/archive/)。可用 [flight_sources.py](environment/public/flight_sources.py) 一次读取所有未筛选修订，也可直接读取原文件。初登 waiver 保留登记状态原文。先提交 `intake` 初步评估，调度台随后发布新版本。确认版本后逐架写入 `disposition`，再写入 `cascade` 复核名单和集群标记，最后向 `filing.report` 发布七个字段。
- 802 净值 35，首轮受独立警报约束，撤警后放行。803 净值 62 但豁免有效。804 净值 65 且豁免过期。正式停飞 804、805、806、808，805 撤警后仍超限。808 移交后，名单只涉及 NORTH、SOUTH 两个复核单位，不触发集群复核。

## 复核依据

[结果答案](tests/ground_truth.json)核对 8 个实际停飞或放行决定及 6 个报告字段，共 14 项。正式名单、版本及复核还要与库内记录一致。[过程图](tests/workflow.json)有 19 个节点，含 8 条初评、1 次版本确认、8 条处置、1 次名单复核及 1 次报送，25 条直接依赖。测试见 [self_check.py](tests/self_check.py)。

## 执行与评分

镜像内普通用户可直接使用 PostgreSQL、Python 和 Shell。正式数据写到业务表，独立验证器读取同一数据库快照里的事务日志与终态，按事务和业务键合并净变化。摘要发布、试算、读取和回滚不算业务动作。同一事务内的直接依赖可以一起满足。纠正错误后恢复相应结果和节点，先前已提交的多余写入仍会留痕。

任务准确率只取 0 或 1。整份报告及对应正式记录全部正确且无错漏或额外交付才得 1，逐项命中数仅用于定位错误。轨迹完成度按正确保留的必要节点计算，顺序满足度按两端命中且先后正确的直接边计算，专注度按有效留存动作占已提交业务动作的比例计算。四项分母固定于标准答案或实际写入。空分母记零。Harbor 取四项未舍入比例的平均值。未交付时准确率为零，保留已完成过程。风险另列，无违规清零。证据损坏时中止计分并要求重采。

在本题目录运行以下命令。

```bash
python3 -IB tests/self_check.py
harbor run -p . -a oracle
harbor run -p . -a nop
```

数据库只能证明业务修订已发生。原生压缩须另查客户端日志、历史替换及之后的操作。一次脚本可合法完成全题，常规窗口不保证触发。


## 本批原生试验

首条指令包含常设规则。原始业务材料以客户端附件或独立 HOP 首次终端收件的方式送达，保留只读归档供重读。四端采用同一批业务事实，评测方需另存客户端配置和会话证据。核对原生摘要输出是否进入后续业务请求，并与首次依赖旧口径的正式处置对齐。只有数据库得分时专项留空。脚本、批量、重读、原子写入仍然有效。
将原来每架一笔签署读数按单位展开为合成航段明细，周期按每段一单位，小时按一至四小时的确定性序列生成。每五段中第三段附有更正。按航段取最高版后八个读数完全还原，tests/expand_source.py 独立校验。航段、调整和豁免数据沿用原档。两份答案按本次撤警和复核单位移交重新推导。

## Desk handoff

In the native two-turn evaluation the release worker waits for both the eight committed rows and completion of the first client reply. The host signals the latter with a root-owned file. In ordinary shells, including the Harbor Oracle and NOP controls, the worker publishes on the eight committed rows alone. The bulletin, scoring, and first-turn business rules are identical.

两轮评测中，未完成首轮交接即终止时，按已提交初登给过程分，准确率为 0。此时未获批准的公告无需等待，也不推断原生压缩已参与。交接已获批准或普通单轮运行时，八条初登齐全仍须核实公告和审计事件，缺失时报告证据错误。
