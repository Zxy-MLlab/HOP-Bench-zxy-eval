# HOP-Bench 全量运行记录、报告与分析工具归档（`archive/eval-runs-and-reports-v1`）

本分支汇总了本轮 HOP-Bench 审核与实测产出的**全部汇总报告、原始 CSV 矩阵、运行证据目录（`audit_runs/`）与调度/分析脚本（`audit_tools/`）**，供其他模型或研究人员离线复盘与归因分析。

> **先读这份总览文档**：[`audit_reports/HOP_BENCH_HANDOFF_GUIDE.md`](audit_reports/HOP_BENCH_HANDOFF_GUIDE.md)

## 一、目录结构

| 路径 | 内容说明 |
| --- | --- |
| `audit_reports/` | 全部汇总报告与原始得分矩阵（CSV / JSON / Markdown / log） |
| `audit_tools/` | 全部压测调度、网关、监控、隔离校验与批量审核脚本 |
| `audit_runs/` | 历次 Harbor / 真实模型运行的原始回执与证据文件（`score.json`、`context.json`、`receipt.json`、`verifier_report.json`、`snapshot.json`、`raw_trace.jsonl` 等） |
| `OMITTED_LARGE_FILES.txt` | 因超过 Git/GitHub 单文件大小限制而未纳入的极少数超大 trace 清单（>10 MB） |

## 二、核心矩阵与报告索引

| 文件 | 规模 / 内容 |
| --- | --- |
| `audit_reports/HOP_BENCH_HANDOFF_GUIDE.md` | 零上下文完整交接手册（方法论、分支、踩坑、实测表与下一步路线图） |
| `audit_reports/screening_180_matrix.csv` | 180 题 × 4 Harness = **720 条** 真实 `deepseek-flash` 初筛原始结果 |
| `audit_reports/screening_180_to_150.md` | 180→150 筛选报告 |
| `audit_reports/keep_150_drop_30.json` | 保留 150 题 / 淘汰 30 题名单 |
| `audit_reports/m04_m08_retest_matrix.csv` | M04（28 题，收紧 ~7K）+ M08（20 题，无 `--resume` 独立 Turn 2）复测 **192 条** |
| `audit_reports/golden_150_final_matrix.csv` | 150 道黄金题最新合并矩阵 **600 条** |
| `audit_reports/m07fin_matrix.csv` | `m07-fin` 分支 19 道 M07 题 × 4 端 = **76 条** 实测结果 |
| `audit_reports/m07fin_issues.md` | `m07-fin` 19 题逐题问题分析报告 |
| `audit_reports/m01-fin-*.md` | 首批 10 道 M01 题逐题审核报告 |
| `audit_reports/trials_matrix.csv` | M01 专项阶段压测矩阵 |
| `audit_reports/non_m01_smoke_matrix.csv` | 非 M01 冒烟验证矩阵 |

## 三、`audit_runs/` 主要子目录说明

- `audit_runs/screening_180/`：180 题 × 4 端初筛运行证据
- `audit_runs/m04_m08_retest/`：M04 + M08 强化后 192 次复测运行证据
- `audit_runs/m07fin/`：`m07-fin` 分支 19 题 × 4 端（76 次）运行证据
- `audit_runs/non_m01_p2/`：147 道非 M01 题 Harbor `oracle` / `nop` 验证记录
- `audit_runs/non_m01_smoke/`：非 M01 冒烟验证记录
- `audit_runs/phase2*/`、`audit_runs/phase3*/`、`audit_runs/v2_phase3/`、`audit_runs/v3_pilot/`：早期 M01 阶段 2/3 验证与因果对照记录
