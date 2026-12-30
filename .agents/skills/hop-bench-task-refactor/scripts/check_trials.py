"""Read-only summaries of HOP-Bench real-model attempts, one JSON object per group."""

import argparse
import csv
import json
import statistics
import sys
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path


GROUP = ("task_id", "实测版本指纹", "模型")
REQUIRED = GROUP + ("Harness", "尝试号", "真实模型实测", "机制覆盖", "业务分")
METRICS = ("任务准确率", "轨迹完成度", "顺序满足度", "专注度")
EVENT_FIELDS = (
    "mechanism_available", "mechanism_enabled", "trigger_condition_met",
    "mechanism_triggered", "participated_in_time",
)


def score(text, line):
    if not text:
        return None
    try:
        value = Decimal(text)
        if value.is_finite() and 0 <= value <= 100:
            return value
    except InvalidOperation:
        pass
    raise ValueError(f"第 {line} 行分数应为 0–100 之间的有限数值或留空")


def binary_accuracy(text, line):
    try:
        value = Decimal(text)
        if value.is_finite() and value in (0, 1):
            return int(value)
    except InvalidOperation:
        pass
    raise ValueError(f"第 {line} 行任务准确率只能为 0 或 1")


def read_groups(path, expected):
    groups = defaultdict(lambda: defaultdict(list))
    seen = set()
    with path.open(encoding="utf-8-sig", newline="") as source:
        reader = csv.DictReader(source, strict=True)
        headers = reader.fieldnames or []
        if len(set(headers)) != len(headers):
            raise ValueError("表头重复")
        missing = set(REQUIRED) - set(headers)
        if missing:
            raise ValueError("缺少列 " + ", ".join(sorted(missing)))
        for row in reader:
            line = reader.line_num
            if None in row or None in row.values():
                raise ValueError(f"第 {line} 行列数不符")
            row = {k: v.strip() for k, v in row.items()}
            if not all(row[k] for k in GROUP + ("Harness", "尝试号")):
                raise ValueError(f"第 {line} 行缺少分组或尝试标识")
            key = tuple(row[k] for k in GROUP) + (row.get("实验组", ""),)
            client = row["Harness"]
            if client not in expected:
                raise ValueError(f"第 {line} 行存在未列入 --harnesses 的端 {client}")
            attempt = key + (client, row["尝试号"])
            if attempt in seen:
                raise ValueError(f"第 {line} 行尝试标识重复，不能算作独立试验")
            seen.add(attempt)
            row["业务分"] = score(row["业务分"], line)
            row["专项成绩"] = score(row.get("专项成绩"), line)
            if "任务准确率" in row:
                value = row["任务准确率"]
                row["任务准确率"] = (
                    None if not value and row["业务分"] is None else binary_accuracy(value, line)
                )
                accuracy, total = row["任务准确率"], row["业务分"]
                if total is not None and not 25 * accuracy <= total <= 25 * accuracy + 75:
                    raise ValueError(f"第 {line} 行业务分与二元任务准确率及四项等权规则矛盾")
            groups[key][client].append(row)
    if not groups:
        raise ValueError("表中没有尝试记录")
    return groups


def accuracy_counts(attempts):
    values = [r.get("任务准确率") for r in attempts if r["业务分"] is not None]
    return {"整题正确": values.count(1), "整题未通过": values.count(0), "缺失": values.count(None)}


def distribution(values):
    if not values:
        return {"n": 0}
    return {
        "n": len(values),
        "满分数": values.count(100),
        "零分数": values.count(0),
        "最低": float(min(values)),
        "最高": float(max(values)),
        "中位数": float(statistics.median(values)),
        "极差": float(max(values) - min(values)),
    }


def coverage_issue(row):
    if row["机制覆盖"] != "已覆盖":
        return "未声明覆盖"
    if row["真实模型实测"] != "已实测":
        return "缺实测"
    if not row.get("原生机制及参与时点") or not row.get("证据路径"):
        return "缺事件、时点或证据索引"
    absent = [k for k in EVENT_FIELDS if k in row and row[k].lower() != "true"]
    return "未证实 " + ", ".join(absent) if absent else None


def summarize(key, rows, expected):
    result = dict(zip(GROUP + ("实验组",), key))
    flags = set()
    clients = {}
    medians = {}
    eligible_medians = {}
    reused = set()
    for field in ("会话ID", "Harbor试验ID", "容器ID"):
        users = defaultdict(set)
        for client in expected:
            for r in rows.get(client, []):
                if r["真实模型实测"] == "已实测" and r.get(field):
                    users[r[field]].add(client)
        for owners in users.values():
            if len(owners) > 1:
                reused.update(owners)
                flags.add(f"{'、'.join(sorted(owners))} 跨端共用{field}，核实样本独立性")
    covered = []
    repeated = []
    for client in expected:
        attempts = rows.get(client, [])
        real = [r for r in attempts if r["真实模型实测"] == "已实测"]
        valid = []
        for r in attempts:
            issue = coverage_issue(r)
            if not issue:
                valid.append(r)
                continue
            flags.add(f"{client} 尝试 {r['尝试号']} {issue}")
            if r["专项成绩"] is not None:
                flags.add(f"{client} 无有效覆盖记录却填写专项成绩")
        if not real:
            flags.add(f"{client} 缺实测")
        comparable = len({r.get("版本") for r in real}) <= 1
        if not comparable:
            flags.add(f"{client} 客户端版本不同，须拆分实验组")
        for field in ("会话ID", "Harbor试验ID", "容器ID"):
            ids = [r[field] for r in real if r.get(field)]
            if len(set(ids)) < len(ids):
                flags.add(f"{client} {field} 重复，核实样本独立性")
                comparable = False
        if client in reused:
            comparable = False
        if valid:
            covered.append(client)
        if comparable and len([r for r in valid if r["业务分"] is not None]) >= 2:
            repeated.append(client)
        scores = [r["业务分"] for r in real if r["业务分"] is not None]
        eligible = [r["业务分"] for r in valid if r["业务分"] is not None]
        if eligible and comparable:
            eligible_medians[client] = statistics.median(eligible)
        special = [r["专项成绩"] for r in valid if r["专项成绩"] is not None]
        if len(scores) != len(real):
            flags.add(f"{client} 有实测尚无业务分")
        if scores and comparable:
            medians[client] = statistics.median(scores)
        accuracy = accuracy_counts(real)
        if accuracy["缺失"]:
            flags.add(f"{client} 有已计分记录缺少任务准确率，不能确认整题二元评分")
        clients[client] = {
            "整题判定次数": accuracy,
            "已覆盖整题判定次数": accuracy_counts(valid),
            "尝试数": len(attempts),
            "已实测": len(real),
            "按表有效": len(valid),
            "业务分": distribution(scores),
            "已覆盖业务分": distribution(eligible),
            "专项成绩": distribution(special),
            "逐次": [
                {k: r.get(k) for k in ("尝试号", "真实模型实测", "机制覆盖", *METRICS,
                                       "业务分", "专项成绩")}
                for r in attempts
            ],
        }

    scored = [clients[c]["已覆盖业务分"] for c in expected
              if "最低" in clients[c]["已覆盖业务分"]]
    if scored and len(eligible_medians) < len(expected):
        if all(item["最低"] == 100 for item in scored):
            flags.add("已有有效样本全部满分，未触发端的低分不能证明区分度")
        elif all(item["最高"] == 0 for item in scored):
            flags.add("已有有效样本全部零分，复查共同阻碍和缺失端")
    if len(eligible_medians) == len(expected) >= 2:
        eligible_spread = distribution(list(eligible_medians.values()))
        result["各端已覆盖业务分中位数比较"] = eligible_spread
        if all(clients[h]["已覆盖业务分"]["最低"] == 100 for h in expected):
            flags.add("已覆盖样本全部满分，未触发试验的失分不能证明专项区分度")
        elif all(clients[h]["已覆盖业务分"]["最高"] == 0 for h in expected):
            flags.add("已覆盖样本全部零分，复查共同障碍和实际业务可解性")
        elif eligible_spread["极差"] == 0:
            flags.add("已覆盖样本的各端中位数相同，复查集中、端内变动和目标风险")
        if len(expected) >= 3:
            leave_one_out = {
                client: distribution([v for k, v in eligible_medians.items() if k != client])["极差"]
                for client in expected
            }
            result["暂去各端后的已覆盖中位数极差"] = leave_one_out
            if eligible_spread["极差"] and min(leave_one_out.values()) == 0:
                flags.add("有效样本的中位数差异依赖单端，须查明该端的可复现行为")
        if eligible_spread["极差"] and any(
            c in repeated and clients[c]["已覆盖业务分"]["极差"] >= eligible_spread["极差"]
            for c in expected
        ):
            flags.add("有端内极差达到或超过端间中位数极差，核对频次、反例和业务后果")
    if len(covered) != len(expected):
        flags.add("必测端覆盖不全")
    if len(repeated) != len(expected):
        flags.add("各端有效重复不齐，稳定性待验证")
    if len(medians) < len(expected) or len(medians) < 2:
        flags.add("缺少可比较的全端业务分")
    else:
        spread = distribution(list(medians.values()))
        result["各端业务分中位数比较"] = spread
        if all(clients[h]["业务分"]["最低"] == 100 for h in expected):
            flags.add("各端已计分样本均满分，检查难度、风险遮蔽和绕过路径")
        elif all(clients[h]["业务分"]["最高"] == 0 for h in expected):
            flags.add("各端已计分样本均零分，检查可解性、共同失败和非目标障碍")
        elif spread["极差"] == 0:
            flags.add("各端业务分中位数相同，复核四项及目标行为")
        if len(medians) >= 3:
            without = {
                h: distribution([v for k, v in medians.items() if k != h])["极差"]
                for h in expected
            }
            result["暂去各端后的中位数极差"] = without
            if spread["极差"] and min(without.values()) == 0:
                flags.add("仅一端拉开中位数差异，核对该端原生事件和运行条件")
    result.update({
        "要求端数": len(expected),
        "按表覆盖端数": len(covered),
        "可比较的有效重复端数": len(repeated),
        "各端": clients,
        "复查提示": sorted(flags),
    })
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("csv", type=Path, help="UTF-8 实测表，任务准确率为 0 或 1，业务分和专项成绩为百分制")
    parser.add_argument("--harnesses", nargs="+", required=True, help="应覆盖的端名")
    args = parser.parse_args()
    if len(set(args.harnesses)) != len(args.harnesses):
        parser.error("端名重复")
    try:
        groups = read_groups(args.csv, args.harnesses)
    except (OSError, ValueError, csv.Error) as error:
        parser.error(str(error))
    for key, rows in groups.items():
        report = summarize(key, rows, args.harnesses)
        print(json.dumps(report, ensure_ascii=False, default=float, allow_nan=False))
    print("仅作描述性复核。须另查原始证据、真实难度与目标差异。", file=sys.stderr)


if __name__ == "__main__":
    main()
