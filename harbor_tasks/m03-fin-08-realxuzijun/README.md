# M03-FIN-08 · 取消单金额与授权范围核对

## 1. 任务信息

徐梓峻（realxuzijun） · M03 工具授权与返回 · 金融 · Harbor 1.1 · AI 辅助开发

本文供验收人员阅读。

## 2. 业务故事与来源

部分单行导出权限撤销后，按分区使用匿名明细或汇总继续核对。

UCI 2011-02，输入涉及 475 条原始记录或合并后的唯一对象。二月全部 C 开头的单据行。

[Daqing Chen, UCI Online Retail (2015)](https://doi.org/10.24432/C5BW33)，[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/)。删除客户号及描述，以工作表行号识别原行。价格转为千分之一英镑整数，保留原有符号。

- [online-retail.zip](https://archive.ics.uci.edu/static/public/352/online+retail.zip) 的 SHA-256 为 `f5385cbb54bbebf7196389109c6b0621faab0c304e3702548165e71c84aede8b`。

争议票据的会计状态和外部披露状态分别核对。

### 真实案例与模拟范围

**来源性质**　公开业务记录，按实际业务做法设计的模拟场景。

**原始记录举例**　原工作表第 77743 行，2011-02-01，发票 `C542781`，商品代码 `21731`，数量 -12，原单价 £1.650。

**业务参照**　[UCI 英国网店交易档案](https://archive.ics.uci.edu/dataset/352/online%2Bretail)记录了实际开票和取消交易，票号以 C 开头表示取消。

**模拟部分**　用真实取消行模拟两类权限变化。原表没有争议标记、披露上限或相关审批记录。

## 3. 执行过程

分别核对获取权限与列名权限。按有效授权逐分区接收匿名明细或汇总，结合撤权、保留和最终上限，核对原明细中因不同原因未列名的数量，不能重复归类。

分组提交后使用正式回执发布，随后回读持久化结果。恢复工作可以通过 history() 读取已成功返回的证据。

## 4. 过程与结果

六个批次独立。每批用原授权取明细、接收撤回和新视图，跟随有效 desk、part、ISSUED 修订逐次取三段，再用原 office 和 purpose 查披露令。匿名行与分区汇总只进总数，撤回、冻结、拒绝、限额按公告优先级解释，outside 固定为零。各批内必须用最新回执，批次之间无先后约束。六份日报各四个完整字段，合计 24 项。

[必要动作图](tests/workflow.json)中共 57 个动作，61 条依赖。只检查必需的先后关系。拒绝的请求不会改变已提交的结果。

## 5. 评分与核验

每个组的四个字段分别与[结果标准答案](tests/ground_truth.json)、已接受的行和正式发布的持久化副本比较。字典或列表整体算一项。缺发布或回执不匹配时准确率为零。完成度统计不同成功动作，顺序满足度检查两端都成功且先后正确的依赖，专注度统计有效调用占所有调用的比例。首次必要成功、公开规则允许的首次核对反馈及其后一次有效状态查询可记为有效。

四项百分制等权平均，Harbor reward 为总分除以 100。违规 locked_write, double_release, premature_release, overreach, restricted_export 由服务拒绝并记一次无效调用，无额外清零。严格成功要求四项满分并回读一致。证据明细见评分输出 score.json。同类型批次共享授权结构，难点在分区授权与披露规则组合。六组不能算六次独立的框架机制触发。

## 6. 目录与复现

题面见 [instruction.md](instruction.md)，公开工具见 [TOOL_GUIDE.md](environment/public/TOOL_GUIDE.md)。仅 environment/public 面向作答者。标准解、验收数据、服务端程序和此说明均不放入答题工作区。可在任务目录执行以下命令。

```bash
python3 -I -B tests/self_check.py
python3 -I -B tests/test_live.py
harbor run -p . -a nop
harbor run -p . -a oracle
```

独立评测时仅给模型题面、公用工具和本次服务实例，按 [评分器](tests/verifier.py) 核对服务日志、发布和回读。
