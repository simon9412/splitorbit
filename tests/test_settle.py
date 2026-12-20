#!/usr/bin/env python3
"""RD-3 离线测试：示例清单数值 + 幂等键确定性（不联网、不签名）。"""
import unittest

from core.settle import EXPENSES, entry_key, memo_for, settlement_id
from core.split import settlement_plan, stroops_to_xlm

BOOK = {"A": "GA", "B": "GB", "C": "GC"}


class TestRd3Example(unittest.TestCase):
    def test_balances_and_transfers(self):
        plan = settlement_plan(EXPENSES)
        self.assertEqual(
            {p: stroops_to_xlm(v) for p, v in plan.balances.items()},
            {"A": "5.3333332", "B": "-0.6666666", "C": "-4.6666666"},
        )
        self.assertEqual(
            [(t.from_person, t.to_person, t.amount_xlm) for t in plan.transfers],
            [("C", "A", "4.6666666"), ("B", "A", "0.6666666")],
        )

    def test_idempotency_key_deterministic(self):
        sid1 = settlement_id(EXPENSES, BOOK)
        sid2 = settlement_id(EXPENSES, dict(reversed(list(BOOK.items()))))
        self.assertEqual(sid1, sid2)
        k1 = entry_key(sid1, "B", "A", 6_666_666)
        self.assertEqual(k1, entry_key(sid1, "B", "A", 6_666_666))
        self.assertNotEqual(k1, entry_key(sid1, "C", "A", 46_666_666))
        self.assertLessEqual(len(memo_for(k1).encode()), 28)


if __name__ == "__main__":
    unittest.main()
