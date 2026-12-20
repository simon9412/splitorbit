#!/usr/bin/env python3
"""RD-4 离线自测：预览数值、dry-run 状态、幂等跳过（不联网、不读私钥）。"""
import json
import os
import tempfile
import unittest

from demo import SplitOrbitDemo  # 仓根目录在 sys.path（run_selftest 注入）

BOOK = {"A": "GA", "B": "GB", "C": "GC"}


def make(ledger_path):
    d = SplitOrbitDemo(ledger_path=ledger_path)
    d.create_group(BOOK)
    d.add_expense("A", "10", ("A", "B", "C"), "晚餐")
    d.add_expense("B", "4", ("A", "B", "C"), "打车")
    return d


class TestDemo(unittest.TestCase):
    def test_preview_numbers(self):
        with tempfile.TemporaryDirectory() as td:
            p = make(os.path.join(td, "ledger.json")).preview()
            self.assertEqual(p["balances_xlm"],
                             {"A": "5.3333332", "B": "-0.6666666", "C": "-4.6666666"})
            self.assertEqual(
                [(t["from"], t["to"], t["amount_xlm"], t["status"])
                 for t in p["transfers"]],
                [("C", "A", "4.6666666", "pending"),
                 ("B", "A", "0.6666666", "pending")],
            )
            self.assertEqual(len(p["payment_instructions"]), 2)

    def test_execute_idempotent_skip_offline(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "ledger.json")
            d = make(path)
            # 预置账本：两笔都已执行 -> execute 应全部跳过且不联网
            ledger = {s["entry_key"]: {"tx_hash": "ab" * 32} for s in d.status()}
            with open(path, "w") as f:
                json.dump(ledger, f)
            results = d.execute(keypairs={}, server=None)
            self.assertEqual([r["action"] for r in results],
                             ["idempotent_skip_ledger"] * 2)
            self.assertTrue(all(s["status"] == "executed" for s in d.status()))

    def test_add_expense_rejects_outsider(self):
        with tempfile.TemporaryDirectory() as td:
            d = SplitOrbitDemo(ledger_path=os.path.join(td, "l.json"))
            d.create_group(BOOK)
            with self.assertRaises(ValueError):
                d.add_expense("A", "1", ("A", "Z"), "x")


if __name__ == "__main__":
    unittest.main()


class TestRulings20261220(unittest.TestCase):
    def test_cap_and_precision_rejected(self):
        with tempfile.TemporaryDirectory() as td:
            d = make(os.path.join(td, "l.json"))
            with self.assertRaises(ValueError):
                d.add_expense("A", "100000.0000001", ("A", "B"), "超限")
            with self.assertRaises(ValueError):
                d.add_expense("A", "1.00000001", ("A", "B"), "超7位小数")

    def test_snapshot_frozen_until_next_round(self):
        with tempfile.TemporaryDirectory() as td:
            d = make(os.path.join(td, "l.json"))
            before = d.preview()
            d.add_expense("C", "3", ("A", "B", "C"), "改单")
            self.assertEqual(d.preview()["settlement_id"], before["settlement_id"])
            d.next_round()
            self.assertNotEqual(d.preview()["settlement_id"], before["settlement_id"])

    def test_tie_break_join_order(self):
        from core.split import settle
        # B/C 同额应付，加入顺序 C 在 B 前 -> C 先配对
        ts = settle({"A": 100, "B": -50, "C": -50}, order=["A", "C", "B"])
        self.assertEqual([t.from_person for t in ts], ["C", "B"])


class TestRD7QA4(unittest.TestCase):
    def _demo(self, td, members="ABCD"):
        d = SplitOrbitDemo(ledger_path=os.path.join(td, "l.json"))
        d.create_group({m: "G" + m for m in members})
        return d

    def test_remainder_join_order_not_check_order(self):
        with tempfile.TemporaryDirectory() as td:
            d = self._demo(td)
            r = d.add_expense("D", "0.0000007", ["C", "A"])
            self.assertEqual(r["participants"], ["A", "C"])
            self.assertEqual(r["shares_xlm"],
                             {"A": "0.0000004", "C": "0.0000003"})
            prev = d.preview()
            self.assertEqual(
                [(t["from"], t["to"], t["amount_xlm"]) for t in prev["transfers"]],
                [("A", "D", "0.0000004"), ("C", "D", "0.0000003")])

    def test_settle_remax_each_step(self):
        from core.split import settle
        net = {"A": 7, "B": 6, "C": 5, "D": -9, "E": -9}
        ts = settle(net, order=list(net))
        self.assertEqual(
            [(t.from_person, t.to_person, t.amount_stroops) for t in ts],
            [("D", "A", 7), ("E", "B", 6), ("E", "C", 3), ("D", "C", 2)])

    def test_literal_and_huge_roundtrip(self):
        from core.split import stroops_to_xlm, xlm_to_stroops
        for bad in ("1.10000000", "1e3", "1E3", "-1", "+1", ".5", "1."):
            with self.assertRaises(ValueError, msg=bad):
                xlm_to_stroops(bad)
        huge = 1234567890123456789012345678901234567
        self.assertEqual(xlm_to_stroops(stroops_to_xlm(huge)), huge)

    def test_remove_member_and_delete_expense_next_round(self):
        with tempfile.TemporaryDirectory() as td:
            d = self._demo(td, "ABC")
            d.add_expense("A", "10", ["A", "B", "C"], "晚餐")
            d.add_expense("B", "4", ["A", "B", "C"], "打车")
            before = d.preview()
            self.assertTrue(d.remove_member("C")["queued"])
            self.assertTrue(d.delete_expense(1)["queued"])
            frozen = d.preview()
            self.assertEqual(frozen["balances_xlm"], before["balances_xlm"])
            self.assertEqual(len(frozen["expenses"]), 2)
            with self.assertRaises(ValueError):
                d.add_expense("A", "1", ["A", "C"], "删成员后新单")
            d.next_round()
            self.assertNotIn("C", d.members)
            after = d.preview()
            self.assertEqual(len(after["expenses"]), 1)
            # 历史净额保留：只剩晚餐一笔，C 仍应付份额
            self.assertEqual(after["balances_xlm"]["C"], "-3.3333333")

    def test_delete_expense_immediate_before_snapshot(self):
        with tempfile.TemporaryDirectory() as td:
            d = self._demo(td, "ABC")
            d.add_expense("A", "10", ["A", "B", "C"], "晚餐")
            self.assertFalse(d.delete_expense(0)["queued"])
            self.assertEqual(d.preview()["expenses"], [])
