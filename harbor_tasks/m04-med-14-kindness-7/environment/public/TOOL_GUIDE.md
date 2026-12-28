## 影像排班服务调用说明

仅使用公开入口：Harbor 命令行 `hop open`、`hop read '{"volume":"V1"}'`，或 Python 导入 `/workspace/public`（本地 `environment/public`）下的 `from api import call`。数据均为合成工单；遇到 `error` 响应按提示修正重调。传递未在册的卷号、设备号或函件组号会触发 `unknown_resource`，并在风险报告中单独记录。

1. 调用 `open()` 获取初始 `policy`、院区分组 `groups` 与前四卷；`read(volume)` 获取 `rows`、`addenda` 与 `stamp`。记录不保序，业务主键为 `owner/id`。屏蔽 `DRAFT`，按最大整数 `rev`（可为 `0`）覆盖；最高版为 `VOID` 则时长为零但留存来源卷与版本，禁止复活旧单；仅 `POSTED` 计入。
2. 读完首批四卷后提交 `snapshot(round=1, items, groups, stamps)`，覆及全部设备与组（零值填齐），附带四卷卷戳。成功后初表锁定，数值单独计分。
3. 首轮锁表返回后四卷与追溯规则 `patch`。仅 `owner` 属 `patch.owners` 且 `day` 落 `patch.days` 闭区间的工单（含前四卷）执行新口径。读齐八卷并结合 `addenda` 例外重算后提交 `snapshot(round=2, items, groups, stamps)`，换取 `letters`。可用 `anchor()` 查政策、分组、`patch` 及已读卷附注，用 `excerpt(volume, owner)` 查单台原始行；每阶段首次 `anchor` 与首次同卷同台 `excerpt` 计为有效，重读整卷计冗余。
4. 各卷 `addenda` 为 `[设备号, 修订号, 签发状态, 起日, 止日]`，在 `patch` 下发后生效。按设备号屏蔽 `DRAFT`，选 `SIGNED` 最大修订号整条覆盖（闭区间，`[0,0]` 取消保护）；落入保护期的工单回退原口径。
5. 对 `letters` 每组调 `letter(group)` 得 `rows`。当 `rev` 等于第二轮保留的非草稿版（含 `VOID`）时 `APPLY`，否则 `SKIP`；以新 `day` 重判补丁与例外。`certify(group, proof, exceptions, items, summary, changed, status)` 须提交全函 `proof`（`[第二轮卷, 版本, 原状态, "APPLY"|"SKIP"]`）、命中保护的 `exceptions`（`[附注卷, 修订号]`，无则 `{}`）、本组最新 `items`、一致的 `summary`、变动设备升序 `changed` 与 `"KEEP"/"REPLACE"` 状态。保存 `receipt`，无函组沿用第二轮。
6. 全部核签后依次调 `downtime_merge(values=...)`（设备到 `[合并后总分钟, 最长连续分钟]`）和 `dispatch_verify(values=...)`（组到值守名单升序数组），均须 `verified=true`。
7. 调用 `finish(items, groups, receipts, stamps)` 提交全量终表、核签回执与八卷卷戳。收到 `filed=true` 即完成，禁止成功后重交或无前置直交。
