#!/usr/bin/env python3
"""SplitOrbit RD-4: 端到端演示整合入口（一条命令跑通）。

整合 RD-1（testnet 转账）+ RD-2（分账核心）+ RD-3（结算/幂等）：
建局 3 人（绑公钥）-> 记 2 笔支出 -> 分账净额 -> 结算清单 ->
dry-run 预览（默认，离线）或 --execute 逐笔 testnet 执行。

接口（供 UX-1 页面联调对齐，见 README）：
- create_group(members: dict[person, public_key])
- add_expense(payer, amount_xlm: str, participants, description)
  （participants 按成员加入序重排后分余数，勾选顺序不影响份额）
- remove_member(person) / delete_expense(index|Expense)
  （快照冻结后只进下一轮，next_round() 应用；未冻结且无关联支出时
  删成员立即生效，删支出未冻结立即生效）
- preview() -> 净额/清单/支付指令/每笔状态（只读，不签名）
- execute() -> 逐笔执行（余额预检 + RD-3 幂等口径），返回每笔结果
- status() -> 每笔 pending/executed + tx_hash（查幂等账本）

幂等与预检沿用 RD-3：entry_key=sha256(settlement_id|from|to|amount)，
memo=SO-RD3-<key前12位>，共享账本 execution-ledger.json（仓根目录）
（仅公开 tx 信息；RD-3 已执行的条目在此自动跳过）；
账本丢失按 memo 扫链上最近 50 笔兜底；
付款方余额须 >= 金额+费100 stroops+1 XLM 储备，收款账户须存在。
仅 Stellar testnet；私钥只在 --execute 时从本地 accounts.local.json
（gitignored）读入内存，不打印、不写脚本、不进群/仓。
dry-run 用下方公开公钥常量，不读私钥、不联网、零依赖（纯标准库）。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from core.split import (  # noqa: E402
    Expense,
    settlement_plan,
    split_expense,
    stroops_to_xlm,
    transfers_to_payment_instructions,
    xlm_to_stroops,
)
from core.settle import (  # noqa: E402  RD-3 幂等/预检口径
    BASE_FEE_STROOPS,
    HORIZON,
    RESERVE_KEEP_STROOPS,
    entry_key,
    find_on_chain_by_memo,
    memo_for,
    native_balance_stroops,
    settlement_id,
)

DEFAULT_LEDGER = os.path.join(HERE, "execution-ledger.json")
MAX_EXPENSE_XLM = "100000"  # 单笔录入上限（2026-12-20 木木裁决，testnet 演示口径）


class SplitOrbitDemo:
    def __init__(self, ledger_path: str = DEFAULT_LEDGER):
        self.members = {}          # 在局成员 person -> public_key（dict 序=加入顺序）
        self._addresses = {}       # 历任成员地址簿（删成员后历史清单仍可生成指令）
        self.expenses = []
        self._snapshot = None      # 结算快照冻结：生成后清单不变，改单进下一轮
        self._next_expenses = []   # 冻结期间新增支出（下一轮应用）
        self._next_deleted = []    # 冻结期间删除的支出（下一轮应用）
        self._next_removed = []    # 冻结/有关联支出时排队的删成员（下一轮应用）
        self.ledger_path = ledger_path

    # ① 建局绑公钥
    def create_group(self, members: dict) -> dict:
        if len(members) < 2:
            raise ValueError("group needs at least 2 members")
        self.members = dict(members)
        self._addresses = dict(members)
        self.expenses = []
        self._snapshot = None
        self._next_expenses = []
        self._next_deleted = []
        self._next_removed = []
        return {"members": self.members}

    # ② 记支出（金额 XLM 字符串，内部转 stroop 整数）
    def add_expense(self, payer, amount_xlm, participants, description=""):
        participants = list(participants)
        for p in (payer, *participants):
            if p not in self.members:
                raise ValueError(f"{p!r} not in group")
            if p in self._next_removed:
                raise ValueError(f"{p!r} 已排队删成员（下一轮生效），不能再记新支出")
        # >7 位小数（含尾零）/科学计数法由 xlm_to_stroops 字面校验拒绝
        if xlm_to_stroops(amount_xlm) > xlm_to_stroops(MAX_EXPENSE_XLM):
            raise ValueError(f"单笔上限 {MAX_EXPENSE_XLM} XLM，超限拒绝")
        # 余数按成员加入序承担（RD-7 P1）：勾选顺序不影响份额，
        # 如加入序 A<B<C<D 时勾选 [C, A] 仍是 A 多担 1 stroop。
        join_rank = {p: i for i, p in enumerate(self.members)}
        ordered = sorted(participants, key=lambda p: join_rank[p])
        e = Expense(payer, xlm_to_stroops(amount_xlm), tuple(ordered), description)
        if self._snapshot is not None:
            self._next_expenses.append(e)  # 快照已冻结：只影响下一轮
        else:
            self.expenses.append(e)
        return {
            "payer": payer,
            "amount_xlm": amount_xlm,
            "participants": ordered,
            "description": description,
            "shares_xlm": {p: stroops_to_xlm(v) for p, v in split_expense(e).items()},
        }

    def remove_member(self, person) -> dict:
        """删成员。快照已冻结、或该成员已有关联支出时只排队到下一轮
        （当前清单不变）；否则立即移出。下一轮起不能再记其新支出，
        但历史支出的净额/清单仍保留到结清（地址簿保留生成指令）。"""
        if person not in self.members:
            raise ValueError(f"{person!r} not in group")
        if person in self._next_removed:
            return {"removed": person, "effective": "next_round", "queued": True}
        involved = any(
            person == e.payer or person in e.participants
            for e in (*self.expenses, *self._next_expenses)
        )
        if self._snapshot is not None or involved:
            self._next_removed.append(person)
            return {"removed": person, "effective": "next_round", "queued": True}
        del self.members[person]
        return {"removed": person, "effective": "immediate", "queued": False}

    def delete_expense(self, target) -> dict:
        """删支出。target 为 preview expenses 的下标（int）或 Expense 对象。
        快照已冻结时只排队到下一轮（当前清单不变），未冻结立即删除；
        冻结期间新增、尚未进清单的支出可按对象直接撤销。"""
        if isinstance(target, Expense):
            if target in self._next_expenses:
                self._next_expenses.remove(target)
                return {"deleted": target.description, "effective": "immediate",
                        "queued": False}
            expense = target
        elif isinstance(target, int) and not isinstance(target, bool):
            base = self._snapshot[2] if self._snapshot is not None else self.expenses
            if not -len(base) <= target < len(base):
                raise IndexError(f"expense index out of range: {target}")
            expense = base[target]
        else:
            raise TypeError("delete_expense target must be int index or Expense")
        if expense not in self.expenses:
            raise ValueError("expense not in current round")
        if self._snapshot is not None:
            if self._next_deleted.count(expense) < self.expenses.count(expense):
                self._next_deleted.append(expense)
            return {"deleted": expense.description, "effective": "next_round",
                    "queued": True}
        self.expenses.remove(expense)
        return {"deleted": expense.description, "effective": "immediate",
                "queued": False}

    def _plan(self):
        if self._snapshot is None:
            # 轧差并列按加入顺序（members 序，木木裁决①）；生成即冻结快照（裁决④）
            # 加入序 = 在局成员序 + 已删成员（历史净额仍按原加入序并列）
            order = list(self.members) + [p for p in self._addresses
                                          if p not in self.members]
            plan = settlement_plan(self.expenses, order=order)
            sid = settlement_id(self.expenses, self._addresses)
            self._snapshot = (plan, sid, list(self.expenses), dict(self.members))
        plan, sid, _, _ = self._snapshot
        return plan, sid

    def next_round(self):
        """开启下一轮：应用冻结期间积压的改单（新增/删支出/删成员），
        清单重新生成。删成员只影响成员资格，历史支出与净额保留。"""
        expenses = list(self.expenses)
        for e in self._next_deleted:
            if e in expenses:
                expenses.remove(e)
        self.expenses = expenses + self._next_expenses
        for person in self._next_removed:
            self.members.pop(person, None)
        self._next_expenses = []
        self._next_deleted = []
        self._next_removed = []
        self._snapshot = None

    def _ledger(self) -> dict:
        if os.path.exists(self.ledger_path):
            with open(self.ledger_path) as f:
                return json.load(f)
        return {}

    def _save_ledger(self, ledger: dict) -> None:
        tmp = self.ledger_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(ledger, f, indent=2, ensure_ascii=False)
        os.replace(tmp, self.ledger_path)

    # ⑤ 状态查询
    def status(self) -> list:
        plan, sid = self._plan()
        ledger = self._ledger()
        out = []
        for t in plan.transfers:
            key = entry_key(sid, t.from_person, t.to_person, t.amount_stroops)
            rec = ledger.get(key, {})
            out.append({
                "from": t.from_person,
                "to": t.to_person,
                "amount_xlm": t.amount_xlm,
                "entry_key": key,
                "memo": memo_for(key),
                "status": "executed" if rec.get("tx_hash") else "pending",
                "tx_hash": rec.get("tx_hash"),
                "explorer_tx": (
                    f"https://stellar.expert/explorer/testnet/tx/{rec['tx_hash']}"
                    if rec.get("tx_hash") else None
                ),
            })
        return out

    # ③ 结算预览（只读）
    def preview(self) -> dict:
        plan, sid = self._plan()
        _, _, snap_expenses, snap_members = self._snapshot
        return {
            "network": "Stellar testnet",
            "settlement_id": sid,
            "members": snap_members,
            "expenses": [
                {
                    "payer": e.payer,
                    "amount_xlm": stroops_to_xlm(e.amount_stroops),
                    "participants": list(e.participants),
                    "description": e.description,
                    "shares_xlm": {
                        p: stroops_to_xlm(s) for p, s in split_expense(e).items()
                    },
                }
                for e in snap_expenses
            ],
            "balances_xlm": {
                p: stroops_to_xlm(plan.balances.get(p, 0))
                for p in dict.fromkeys([*snap_members, *plan.balances])
            },
            "transfers": self.status(),
            "payment_instructions": transfers_to_payment_instructions(
                plan.transfers, self._addresses
            ),
        }

    # ④ 逐笔执行（testnet；已执行条目幂等跳过）
    def execute(self, keypairs: dict, server=None) -> list:
        """keypairs: person -> stellar Keypair（仅本地内存）。
        全部条目已在账本时不联网、不需要 stellar-sdk（server 可为 None）。"""

        plan, sid = self._plan()
        ledger = self._ledger()
        results = []
        for t in plan.transfers:
            key = entry_key(sid, t.from_person, t.to_person, t.amount_stroops)
            memo = memo_for(key)
            base = {
                "from": t.from_person, "to": t.to_person,
                "amount_xlm": t.amount_xlm, "entry_key": key, "memo": memo,
            }
            if ledger.get(key, {}).get("tx_hash"):
                results.append({**base, "status": "executed",
                                "action": "idempotent_skip_ledger",
                                "tx_hash": ledger[key]["tx_hash"]})
                continue
            from stellar_sdk import Asset, Network, Server, TransactionBuilder

            if server is None:
                server = Server(HORIZON)
            source_kp = keypairs[t.from_person]
            dest_public = self._addresses[t.to_person]
            on_chain = find_on_chain_by_memo(server, source_kp.public_key, memo)
            if on_chain:
                ledger[key] = {"tx_hash": on_chain, "memo": memo, "recovered": True}
                self._save_ledger(ledger)
                results.append({**base, "status": "executed",
                                "action": "idempotent_skip_onchain_memo",
                                "tx_hash": on_chain})
                continue
            bal = native_balance_stroops(server, source_kp.public_key)
            need = t.amount_stroops + BASE_FEE_STROOPS + RESERVE_KEEP_STROOPS
            if bal < need:
                raise RuntimeError(
                    f"{t.from_person} balance {stroops_to_xlm(bal)} XLM"
                    f" < need {stroops_to_xlm(need)} XLM, abort"
                )
            server.accounts().account_id(dest_public).call()  # 收款账户须存在
            tx = (
                TransactionBuilder(
                    source_account=server.load_account(source_kp.public_key),
                    network_passphrase=Network.TESTNET_NETWORK_PASSPHRASE,
                    base_fee=BASE_FEE_STROOPS,
                )
                .append_payment_op(destination=dest_public,
                                   asset=Asset.native(), amount=t.amount_xlm)
                .add_text_memo(memo)
                .set_timeout(60)
                .build()
            )
            tx.sign(source_kp)
            resp = server.submit_transaction(tx)
            assert resp.get("successful") is True, resp
            bal_after = native_balance_stroops(server, source_kp.public_key)
            ledger[key] = {
                "tx_hash": resp["hash"], "memo": memo,
                "from": t.from_person, "to": t.to_person,
                "amount_xlm": t.amount_xlm, "ledger": resp.get("ledger"),
                "source_balance_before_xlm": stroops_to_xlm(bal),
                "source_balance_after_xlm": stroops_to_xlm(bal_after),
            }
            self._save_ledger(ledger)
            results.append({**base, "status": "executed", "action": "submitted",
                            "tx_hash": resp["hash"], "ledger": resp.get("ledger"),
                            "source_balance_before_xlm": stroops_to_xlm(bal),
                            "source_balance_after_xlm": stroops_to_xlm(bal_after)})
        return results


# 演示局公开公钥（RD-1/RD-3 evidence 同值；公钥可公开，私钥永不进仓）
PUBLIC_BOOK = {
    "A": "GBWDKBFNEI2HI5W6BRGKP2RDMPGVOZQ5DR6IHSQFYUC3GO46M2SPQK24",
    "B": "GAYIC6M6SY4WBSIGKZA5EJCFE27UXNOT26VJJTCPJSZTWNF76LDT6GKR",
    "C": "GDWGZA5W5ITCAF2SKGZ5DXS3BBPGJTCQYRBXMVZ3VA6XUCWWH27DMC3J",
}


def load_public_book() -> dict:
    """演示局公钥（dry-run 用，不读任何本地文件）。"""
    return dict(PUBLIC_BOOK)


def load_keypairs() -> dict:
    """--execute 专用：私钥只进内存。"""
    from stellar_sdk import Keypair

    with open(os.path.join(HERE, "accounts.local.json")) as f:
        local = json.load(f)
    return {
        "A": Keypair.from_secret(local["a_secret"]),
        "B": Keypair.from_secret(local["b_secret"]),
        "C": Keypair.from_secret(local["c_secret"]),
    }


def build_demo() -> SplitOrbitDemo:
    demo = SplitOrbitDemo()
    demo.create_group(load_public_book())
    demo.add_expense("A", "10", ("A", "B", "C"), "晚餐")
    demo.add_expense("B", "4", ("A", "B", "C"), "打车")
    return demo


def main() -> None:
    ap = argparse.ArgumentParser(description="SplitOrbit 端到端演示（testnet）")
    ap.add_argument("--execute", action="store_true",
                    help="逐笔 testnet 执行（默认 dry-run 预览，不联网不读私钥）")
    ap.add_argument("--out", default=os.path.join(HERE, "evidence", "rd4-evidence.json"))
    args = ap.parse_args()

    demo = build_demo()
    evidence = demo.preview()
    if args.execute:
        evidence["mode"] = "execute"
        evidence["execution"] = demo.execute(load_keypairs())
    else:
        evidence["mode"] = "dry-run"
        evidence["execution"] = [
            {**s, "action": "dry_run_preview"} for s in demo.status()
        ]
    # 执行后刷新 transfers，避免 evidence 里留 execute 前的 pending 快照
    # 与 final_status 不一致（RD-7 ⑤）；transfers 与 final_status 同口径。
    evidence["transfers"] = demo.status()
    evidence["final_status"] = demo.status()
    with open(args.out, "w") as f:
        json.dump(evidence, f, indent=2, ensure_ascii=False)
    print(json.dumps(evidence, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
