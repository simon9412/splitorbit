#!/usr/bin/env python3
"""SplitOrbit RD-2 单元测试。运行：python3 -m unittest -v"""
import unittest

from core.split import (
    Expense,
    compute_balances,
    settlement_plan,
    split_expense,
    settle,
    stroops_to_xlm,
    transfers_to_payment_instructions,
    xlm_to_stroops,
)

XLM = 10_000_000


def apply_transfers(balances, transfers):
    """把结算转账套回净额，验证全员归零。"""
    result = dict(balances)
    for t in transfers:
        result[t.from_person] += t.amount_stroops   # 应付方付掉
        result[t.to_person] -= t.amount_stroops     # 应收方收回
    return result


class TestTwoPeople(unittest.TestCase):
    def test_two_people_even(self):
        # A 垫付 10 XLM，A/B 均摊：B 应转 A 5 XLM
        plan = settlement_plan([Expense("A", 10 * XLM, ("A", "B"))])
        self.assertEqual(plan.balances, {"A": 5 * XLM, "B": -5 * XLM})
        self.assertEqual(len(plan.transfers), 1)
        t = plan.transfers[0]
        self.assertEqual((t.from_person, t.to_person, t.amount_xlm), ("B", "A", "5"))


class TestThreeOrMore(unittest.TestCase):
    def test_three_people_one_payer(self):
        # A 垫付 30 XLM 三人均摊：B、C 各转 A 10 XLM
        plan = settlement_plan([Expense("A", 30 * XLM, ("A", "B", "C"))])
        self.assertEqual(plan.balances, {"A": 20 * XLM, "B": -10 * XLM, "C": -10 * XLM})
        self.assertEqual(
            [(t.from_person, t.to_person, t.amount_stroops) for t in plan.transfers],
            [("B", "A", 10 * XLM), ("C", "A", 10 * XLM)],
        )

    def test_four_people_two_payers_netting(self):
        # A 垫 40（四人均摊）、B 垫 20（四人均摊）
        # 每人份额 15；净额 A +25, B +5, C -15, D -15
        plan = settlement_plan([
            Expense("A", 40 * XLM, ("A", "B", "C", "D")),
            Expense("B", 20 * XLM, ("A", "B", "C", "D")),
        ])
        self.assertEqual(plan.balances,
                         {"A": 25 * XLM, "B": 5 * XLM, "C": -15 * XLM, "D": -15 * XLM})
        # 轧差后 <= 3 笔，且套回全零
        self.assertLessEqual(len(plan.transfers), 3)
        self.assertTrue(all(v == 0 for v in apply_transfers(plan.balances, plan.transfers).values()))


class TestOnePayerManyExpenses(unittest.TestCase):
    def test_one_payer_many_expenses(self):
        # A 连付三笔：9（三人）、6（A/B）、3（A/C）
        plan = settlement_plan([
            Expense("A", 9 * XLM, ("A", "B", "C"), "晚餐"),
            Expense("A", 6 * XLM, ("A", "B"), "打车"),
            Expense("A", 3 * XLM, ("A", "C"), "咖啡"),
        ])
        # 份额 A=3+3+1.5=7.5, B=3+3=6, C=3+1.5=4.5；A 垫 18
        self.assertEqual(plan.balances,
                         {"A": 105_000_000, "B": -6 * XLM, "C": -45_000_000})
        self.assertEqual(sum(plan.balances.values()), 0)
        self.assertTrue(all(v == 0 for v in apply_transfers(plan.balances, plan.transfers).values()))


class TestRemainder(unittest.TestCase):
    def test_indivisible_remainder_first_in_order(self):
        # 100 stroops 三人分：34/33/33，余数 1 给顺序第一人
        shares = split_expense(Expense("A", 100, ("A", "B", "C")))
        self.assertEqual(shares, {"A": 34, "B": 33, "C": 33})
        self.assertEqual(sum(shares.values()), 100)

    def test_indivisible_10_xlm_three_people(self):
        # 10 XLM = 100_000_000 stroops，三人：33333334/33333333/33333333
        plan = settlement_plan([Expense("A", 10 * XLM, ("A", "B", "C"))])
        self.assertEqual(plan.balances["B"], -33_333_333)
        self.assertEqual(plan.balances["C"], -33_333_333)
        self.assertEqual(plan.balances["A"], 66_666_666)
        self.assertEqual(sum(plan.balances.values()), 0)
        self.assertTrue(all(v == 0 for v in apply_transfers(plan.balances, plan.transfers).values()))

    def test_amount_smaller_than_people(self):
        # 2 stroops 三人分：1/1/0，不产生负份额、不丢钱
        shares = split_expense(Expense("A", 2, ("A", "B", "C")))
        self.assertEqual(shares, {"A": 1, "B": 1, "C": 0})


class TestAllSettled(unittest.TestCase):
    def test_all_settled_no_transfers(self):
        # A 垫 10（A/B）、B 垫 10（A/B）：全员已平
        plan = settlement_plan([
            Expense("A", 10 * XLM, ("A", "B")),
            Expense("B", 10 * XLM, ("A", "B")),
        ])
        self.assertEqual(plan.balances, {"A": 0, "B": 0})
        self.assertEqual(plan.transfers, [])

    def test_single_person_self(self):
        plan = settlement_plan([Expense("A", 5 * XLM, ("A",))])
        self.assertEqual(plan.balances, {"A": 0})
        self.assertEqual(plan.transfers, [])

    def test_no_expenses(self):
        plan = settlement_plan([])
        self.assertEqual(plan.balances, {})
        self.assertEqual(plan.transfers, [])


class TestPayerNotParticipant(unittest.TestCase):
    def test_payer_pays_for_others(self):
        # A 替 B/C 垫付 10 XLM，自己不参与：B、C 各转 A 5
        plan = settlement_plan([Expense("A", 10 * XLM, ("B", "C"))])
        self.assertEqual(plan.balances, {"A": 10 * XLM, "B": -5 * XLM, "C": -5 * XLM})


class TestValidation(unittest.TestCase):
    def test_rejects_float_amount(self):
        with self.assertRaises(TypeError):
            Expense("A", 10.5, ("A", "B"))

    def test_rejects_zero_and_negative(self):
        with self.assertRaises(ValueError):
            Expense("A", 0, ("A", "B"))
        with self.assertRaises(ValueError):
            Expense("A", -5, ("A", "B"))

    def test_rejects_empty_and_duplicate_participants(self):
        with self.assertRaises(ValueError):
            Expense("A", 100, ())
        with self.assertRaises(ValueError):
            Expense("A", 100, ("A", "A"))

    def test_settle_rejects_nonzero_sum(self):
        with self.assertRaises(ValueError):
            settle({"A": 100, "B": -50})


class TestConversion(unittest.TestCase):
    def test_xlm_to_stroops(self):
        self.assertEqual(xlm_to_stroops("10"), 100_000_000)
        self.assertEqual(xlm_to_stroops("0.0000001"), 1)
        self.assertEqual(xlm_to_stroops("12.5"), 125_000_000)

    def test_xlm_to_stroops_rejects(self):
        with self.assertRaises(ValueError):
            xlm_to_stroops("0.00000001")  # 小于 1 stroop
        with self.assertRaises(ValueError):
            xlm_to_stroops("-1")
        with self.assertRaises(TypeError):
            xlm_to_stroops(1.5)

    def test_stroops_to_xlm(self):
        self.assertEqual(stroops_to_xlm(100_000_000), "10")
        self.assertEqual(stroops_to_xlm(33_333_333), "3.3333333")
        self.assertEqual(stroops_to_xlm(0), "0")
        self.assertEqual(stroops_to_xlm(-5_000_000), "-0.5")


class TestPaymentInstructions(unittest.TestCase):
    def test_instructions_reserve_rd1_interface(self):
        plan = settlement_plan([Expense("A", 10 * XLM, ("A", "B"))])
        book = {"A": "GAAA", "B": "GBBB"}
        instructions = transfers_to_payment_instructions(plan.transfers, book)
        self.assertEqual(instructions, [{
            "from": "B", "to": "A",
            "source_public": "GBBB", "destination_public": "GAAA",
            "amount_xlm": "5", "memo": "SplitOrbit settle",
        }])

    def test_instructions_missing_address_raises(self):
        plan = settlement_plan([Expense("A", 10 * XLM, ("A", "B"))])
        with self.assertRaises(ValueError):
            transfers_to_payment_instructions(plan.transfers, {"A": "GAAA"})


if __name__ == "__main__":
    unittest.main()
