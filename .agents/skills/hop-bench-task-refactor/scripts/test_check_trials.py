"""Offline checks for the distinctions made by check_trials.py."""
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent))
from check_trials import read_groups, summarize


CLIENTS = ("one", "two", "three", "four")


def row(client, attempt, score=100, eligible=True):
    return {
        "尝试号": attempt,
        "真实模型实测": "已实测",
        "机制覆盖": "已覆盖" if eligible else "未覆盖",
        "专项成绩": score if eligible else None,
        "原生机制及参与时点": "transition before commit",
        "证据路径": "offline_fixture",
        "业务分": score,
        "会话ID": f"{client}-{attempt}",
    }


class TrialAccuracy(unittest.TestCase):
    def read_attempt(self, accuracy, business_score="70.14"):
        header = "task_id,实测版本指纹,模型,Harness,尝试号,真实模型实测,机制覆盖,业务分"
        values = f"test,digest,model,one,1,已实测,已覆盖,{business_score}"
        if accuracy is not None:
            header += ",任务准确率"
            values += "," + accuracy
        with TemporaryDirectory() as directory:
            path = Path(directory) / "trials.csv"
            path.write_text(f"{header}\n{values}\n", encoding="utf-8")
            groups = read_groups(path, CLIENTS)
        key, rows = next(iter(groups.items()))
        return summarize(key, rows, CLIENTS)["各端"]["one"]["逐次"][0]

    def test_binary_accuracy_and_independent_total(self):
        for accuracy, score in (("0", "70.14"), ("1", "100"), ("1.0", "85.5")):
            with self.subTest(accuracy=accuracy):
                attempt = self.read_attempt(accuracy, score)
                self.assertEqual(attempt["任务准确率"], int(float(accuracy)))
                self.assertEqual(str(attempt["业务分"]), score)

    def test_binary_weight_boundaries(self):
        for accuracy, total in (("0", "0"), ("0", "75"), ("1", "25"), ("1", "100")):
            self.assertEqual(self.read_attempt(accuracy, total)["任务准确率"], int(accuracy))
        for accuracy, total in (("0", "75.01"), ("0", "100"), ("1", "24.99")):
            with self.subTest(accuracy=accuracy, total=total), self.assertRaisesRegex(ValueError, "等权"):
                self.read_attempt(accuracy, total)

    def test_invalid_accuracy(self):
        for value in ("0.925", "37/40", "100", "-1", "NaN", "0.99999999999999999999", ""):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "任务准确率"):
                self.read_attempt(value)

    def test_missing_accuracy_is_not_zero(self):
        self.assertIsNone(self.read_attempt(None)["任务准确率"])
        self.assertIsNone(self.read_attempt("", "")["任务准确率"])


class TrialReview(unittest.TestCase):
    def setUp(self):
        self.data = {h: [row(h, n) for n in (1, 2)] for h in CLIENTS}

    def result(self):
        return summarize(("test", "digest", "model", "profile"), self.data, CLIENTS)

    def test_accuracy_counts_are_separate_from_coverage(self):
        self.data["one"][0]["任务准确率"] = 1
        self.data["one"][1] = dict(row("one", 2, 50, False), 任务准确率=0)
        report = self.result()
        client = report["各端"]["one"]
        self.assertEqual(client["整题判定次数"], {"整题正确": 1, "整题未通过": 1, "缺失": 0})
        self.assertEqual(client["已覆盖整题判定次数"]["整题未通过"], 0)
        self.assertEqual(report["各端"]["two"]["整题判定次数"]["缺失"], 2)
        self.assertIn("缺少任务准确率", " ".join(report["复查提示"]))

    def test_ceiling_and_floor(self):
        for score, label in ((100, "全部满分"), (0, "全部零分")):
            self.data = {h: [row(h, n, score) for n in (1, 2)] for h in CLIENTS}
            report = self.result()
            self.assertIn(label, " ".join(report["复查提示"]))
            self.assertEqual(report["各端已覆盖业务分中位数比较"]["极差"], 0)

    def test_artificial_spread(self):
        self.data["one"][1] = row("one", 2, 0, False)
        report = self.result()
        self.assertEqual(report["各端业务分中位数比较"]["极差"], 50)
        self.assertEqual(report["各端已覆盖业务分中位数比较"]["极差"], 0)
        self.assertIn("未触发", " ".join(report["复查提示"]))

    def test_late_or_missing(self):
        for item in self.data["one"]:
            item["participated_in_time"] = "false"
        self.data["two"][0]["证据路径"] = ""
        report = self.result()
        self.assertEqual(report["按表覆盖端数"], 3)
        self.assertIn("专项成绩", " ".join(report["复查提示"]))
        self.assertNotIn("各端已覆盖业务分中位数比较", report)

    def test_uncovered_client_cannot_hide_ceiling(self):
        self.data["one"] = [row("one", 1, 20, False)]
        report = self.result()
        self.assertIn("已有有效样本全部满分", " ".join(report["复查提示"]))
        self.assertNotIn("各端已覆盖业务分中位数比较", report)
        self.assertEqual(report["可比较的有效重复端数"], 3)

    def test_between_and_within_client_spread(self):
        self.data["one"][0] = row("one", 1, 0)
        report = self.result()
        self.assertEqual(report["暂去各端后的已覆盖中位数极差"]["one"], 0)
        self.assertIn("端内极差", " ".join(report["复查提示"]))

    def test_reuse(self):
        self.data["one"][0] = row("two", 1)
        report = self.result()
        self.assertIn("跨端共用", " ".join(report["复查提示"]))
        self.assertNotIn("各端业务分中位数比较", report)

    def test_single_client(self):
        self.data["one"] = [row("one", n, 80) for n in (1, 2)]
        report = self.result()
        self.assertEqual(report["暂去各端后的中位数极差"]["one"], 0)
        self.assertIn("仅一端", " ".join(report["复查提示"]))


if __name__ == "__main__":
    unittest.main()
