#!/usr/bin/env python3
"""SplitOrbit RD-2: 分账核心（纯算法，无页面、无转账执行）。

金额一律用整数最小单位 stroop（1 XLM = 10_000_000 stroops），
全程不使用浮点，避免误差。XLM 字符串与 stroop 的互转走整数/字符串
实现（不用 Decimal，避免默认 28 位精度截断大数）。

分账规则（均分）：
- 每笔共同支出由付款人 payer 先垫付 amount_stroops，
  参与人 participants 均摊。
- 每人份额 = amount // n；除不尽的余数 r = amount % n（0 <= r < n），
  按 participants 给定顺序，前 r 人各多承担 1 stroop。
  规则确定性：同一输入永远同一结果；顺序即优先级，
  调用方若想轮换余数承担者，自行调整 participants 顺序。
- 净额 balance：正数 = 应收（垫付多于份额），负数 = 应付。
  所有人净额之和恒为 0。

结算清单：
- 对净额做轧差，贪心匹配「应收最多」与「应付最多」，
  每笔转账至少结清一人，转账笔数 <= 非零净额人数 - 1。
- 同额时按加入顺序（order，默认 balances 键序）配对，保证结果确定性
  （2026-12-20 木木裁决，与余数 participants 顺序口径一致）。
- 输出谁转给谁多少 stroop（及 XLM 字符串）。

与 RD-1 的接口预留：
- transfers_to_payment_instructions() 把结算清单转成
  {source_public, destination_public, amount_xlm, memo} 指令列表，
  供 RD-1 testnet_transfer.py 的单笔支付逻辑后续批量执行；
  本模块不签名、不联网、不动真钱。
"""
import re
from dataclasses import dataclass, field

STROOPS_PER_XLM = 10_000_000


_XLM_LITERAL = re.compile(r"(\d+)(?:\.(\d{1,7}))?")


def xlm_to_stroops(amount_xlm: str) -> int:
    """XLM 字符串 -> stroop 整数（整数/字符串实现，任意位数不丢精度）。

    字面校验与 UX 一致：只接受十进制字面 ``整数[.1~7位小数]``；
    >7 位小数（含尾零，如 '1.10000000'）、科学计数法（如 '1e3'）、
    负号/正号、空串一律拒绝不舍入（2026-12-20 RD-7，QA-4 P3）。
    """
    if not isinstance(amount_xlm, str):
        raise TypeError("amount_xlm must be a str, e.g. '12.5'")
    m = _XLM_LITERAL.fullmatch(amount_xlm.strip())
    if m is None:
        raise ValueError(
            f"invalid XLM amount literal: {amount_xlm!r} "
            "(want digits with at most 7 decimal places, no exponent/sign)"
        )
    whole, frac = m.group(1), (m.group(2) or "").ljust(7, "0")
    return int(whole) * STROOPS_PER_XLM + int(frac)


def stroops_to_xlm(stroops: int) -> str:
    """stroop 整数 -> XLM 字符串（7 位小数，去尾零；0 -> '0'）。"""
    _require_int(stroops, "stroops")
    sign = "-" if stroops < 0 else ""
    whole, frac = divmod(abs(stroops), STROOPS_PER_XLM)
    if frac == 0:
        return f"{sign}{whole}"
    return f"{sign}{whole}.{frac:07d}".rstrip("0")


def _require_int(value, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int (stroops), got {type(value).__name__}")


@dataclass(frozen=True)
class Expense:
    """一笔共同支出：payer 垫付 amount_stroops，participants 均摊。

    payer 可以不在 participants 内（替别人垫付）；participants 不可重复。
    """

    payer: str
    amount_stroops: int
    participants: tuple
    description: str = ""

    def __post_init__(self):
        if not isinstance(self.payer, str) or not self.payer:
            raise ValueError("payer must be a non-empty str")
        _require_int(self.amount_stroops, "amount_stroops")
        if self.amount_stroops <= 0:
            raise ValueError("amount_stroops must be positive")
        participants = tuple(self.participants)
        if not participants:
            raise ValueError("participants must not be empty")
        if any(not isinstance(p, str) or not p for p in participants):
            raise ValueError("participants must be non-empty strs")
        if len(set(participants)) != len(participants):
            raise ValueError("participants must not contain duplicates")
        object.__setattr__(self, "participants", participants)


@dataclass(frozen=True)
class Transfer:
    """一笔结算转账：from_person（应付方）转 amount_stroops 给 to_person（应收方）。"""

    from_person: str
    to_person: str
    amount_stroops: int

    @property
    def amount_xlm(self) -> str:
        return stroops_to_xlm(self.amount_stroops)


def split_expense(expense: Expense) -> dict:
    """单笔支出每位参与人的份额（stroop）。余数按顺序前 r 人各 +1。"""
    n = len(expense.participants)
    base, remainder = divmod(expense.amount_stroops, n)
    return {
        person: base + (1 if i < remainder else 0)
        for i, person in enumerate(expense.participants)
    }


def compute_balances(expenses) -> dict:
    """多笔支出汇总净额：正=应收，负=应付，和恒为 0。出现过的人都保留（含 0）。"""
    balances = {}
    for expense in expenses:
        balances[expense.payer] = balances.get(expense.payer, 0) + expense.amount_stroops
        for person, share in split_expense(expense).items():
            balances[person] = balances.get(person, 0) - share
    assert sum(balances.values()) == 0, "balances must sum to zero"
    return balances


def settle(balances: dict, order=None) -> list:
    """净额轧差生成结算清单：每步重选最大应收/最大应付，笔数 <= 非零人数 - 1。

    同额并列按加入顺序 order（默认 balances 键序）；order 未列到的人
    排在已列者之后、按 balances 键序。部分结清后剩余净额参与下一步
    重新比较（RD-7 裁决口径，与 QA oracle 逐项一致）。
    """
    rank = {p: i for i, p in enumerate(order if order is not None else balances)}
    for person, net in balances.items():
        _require_int(net, f"balance[{person!r}]")
        if person not in rank:
            rank[person] = len(rank)
    if sum(balances.values()) != 0:
        raise ValueError("balances must sum to zero to settle")
    remaining = {p: net for p, net in balances.items() if net != 0}
    transfers = []
    while remaining:
        creditor = min(
            (p for p, net in remaining.items() if net > 0),
            key=lambda p: (-remaining[p], rank[p]),
        )
        debtor = min(
            (p for p, net in remaining.items() if net < 0),
            key=lambda p: (remaining[p], rank[p]),
        )
        amount = min(remaining[creditor], -remaining[debtor])
        transfers.append(
            Transfer(from_person=debtor, to_person=creditor,
                     amount_stroops=amount)
        )
        remaining[creditor] -= amount
        remaining[debtor] += amount
        if remaining[creditor] == 0:
            del remaining[creditor]
        if remaining[debtor] == 0:
            del remaining[debtor]
    return transfers


@dataclass
class SettlementPlan:
    balances: dict = field(default_factory=dict)   # person -> net stroops
    transfers: list = field(default_factory=list)  # list[Transfer]


def settlement_plan(expenses, order=None) -> SettlementPlan:
    """一站式：支出列表 -> 净额 + 结算清单。order=加入顺序（并列配对用）。"""
    balances = compute_balances(expenses)
    return SettlementPlan(balances=balances, transfers=settle(balances, order=order))


def transfers_to_payment_instructions(transfers, address_book: dict,
                                      memo: str = "SplitOrbit settle") -> list:
    """预留 RD-1 接口：结算清单 -> 支付指令（不执行）。

    address_book: person -> Stellar 公钥。缺地址直接报错，不猜。
    返回 [{source_public, destination_public, amount_xlm, memo, from, to}]，
    后续由 RD-1 testnet 支付逻辑逐笔签名提交。
    """
    instructions = []
    for t in transfers:
        for person in (t.from_person, t.to_person):
            if person not in address_book:
                raise ValueError(f"missing Stellar address for {person!r}")
        instructions.append({
            "from": t.from_person,
            "to": t.to_person,
            "source_public": address_book[t.from_person],
            "destination_public": address_book[t.to_person],
            "amount_xlm": t.amount_xlm,
            "memo": memo,
        })
    return instructions
