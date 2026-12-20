#!/usr/bin/env python3
"""SplitOrbit RD-3: 结算闭环（分账核心 -> 支付指令 -> testnet 实转一笔）。

流程（RD-5 迁仓后路径）：
1. 用 core/split.py（RD-2 分账核心）对 3 人示例支出
   生成净额与结算清单（含除不尽余数）。
2. transfers_to_payment_instructions() 生成支付指令。
3. 复用 RD-1 testnet 账户（accounts.local.json（仓根目录），gitignored，
   私钥只在本地读入内存，不打印、不写脚本、不进群/仓）实转其中一笔：
   B -> A。第三人 C 的 testnet 账户首次运行新建+friendbot 注资，
   私钥只存同一 accounts.local.json（chmod 600），重跑复用。
离线导入本模块不需要 stellar-sdk/requests（仅实转时懒加载）。

安全与幂等：
- 仅 Stellar testnet（Network.TESTNET_NETWORK_PASSPHRASE + horizon-testnet），
  不动真钱。
- 余额预检：付款方原生余额须 >= 金额 + 手续费(100 stroops) + 1 XLM
  最低储备保留额；收款账户须已存在（不存在直接中止，不猜）。
- 幂等键 entry_key = sha256(settlement_id | from | to | amount_stroops)，
  settlement_id = sha256(支出+参与人+地址簿的规范 JSON)，同一清单
  永远同一键。执行前先查本地 execution-ledger.json：已有 tx_hash
  直接跳过并返回旧哈希；账本丢失时再按 memo（SO-RD3-<entry_key前12位>）
  扫付款方最近 50 笔链上交易，命中同样跳过。提交成功后原子写账本。
  因此同清单条目重复执行不会重复转账。
"""
import hashlib
import json
import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, ".."))  # 仓根目录

try:
    from .split import (  # noqa: E402
        Expense,
        settlement_plan,
        split_expense,
        stroops_to_xlm,
        transfers_to_payment_instructions,
        xlm_to_stroops,
    )
except ImportError:  # 直接以脚本/平铺方式导入时
    from split import (  # noqa: E402
        Expense,
        settlement_plan,
        split_expense,
        stroops_to_xlm,
        transfers_to_payment_instructions,
        xlm_to_stroops,
    )

HORIZON = "https://horizon-testnet.stellar.org"
FRIENDBOT = "https://friendbot.stellar.org"
BASE_FEE_STROOPS = 100
RESERVE_KEEP_STROOPS = 10_000_000  # 保留 1 XLM 最低储备

# 示例支出（3 人局，含除不尽余数）：
# A 垫付晚餐 10 XLM，B 垫付打车 4 XLM，均 A/B/C 均摊。
EXPENSES = [
    Expense("A", xlm_to_stroops("10"), ("A", "B", "C"), "晚餐"),
    Expense("B", xlm_to_stroops("4"), ("A", "B", "C"), "打车"),
]
EXECUTE_FROM, EXECUTE_TO = "B", "A"  # 本单实转这一笔（RD-1 账户 B->A）


def settlement_id(expenses, address_book) -> str:
    canonical = {
        "expenses": [
            {
                "payer": e.payer,
                "amount_stroops": e.amount_stroops,
                "participants": list(e.participants),
                "description": e.description,
            }
            for e in expenses
        ],
        "address_book": dict(sorted(address_book.items())),
    }
    blob = json.dumps(canonical, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(blob).hexdigest()


def entry_key(sid: str, from_person: str, to_person: str, amount_stroops: int) -> str:
    blob = f"{sid}|{from_person}|{to_person}|{amount_stroops}".encode()
    return hashlib.sha256(blob).hexdigest()


def memo_for(key: str) -> str:
    return f"SO-RD3-{key[:12]}"  # <=28 bytes


def load_or_create_c(server):
    import requests
    from stellar_sdk import Keypair
    """C 的 testnet 账户：本地有就复用，没有才新建+注资（私钥 chmod 600）。"""
    path = os.path.join(ROOT, "accounts.local.json")
    data = {}
    if os.path.exists(path):
        with open(path) as f:
            data = json.load(f)
        if data.get("c_secret"):
            return Keypair.from_secret(data["c_secret"])
    kp = Keypair.random()
    data.update({
        "warning": "TESTNET ONLY secret keys, local demo use, do not commit/share",
        "c_public": kp.public_key,
        "c_secret": kp.secret,
    })
    with open(path, "w") as f:
        json.dump(data, f, indent=2)
    os.chmod(path, 0o600)
    r = requests.get(FRIENDBOT, params={"addr": kp.public_key}, timeout=60)
    r.raise_for_status()
    print(f"C 新建并注资: {kp.public_key} friendbot tx {r.json().get('hash')}")
    for _ in range(10):
        try:
            server.accounts().account_id(kp.public_key).call()
            break
        except Exception:
            time.sleep(2)
    return kp


def native_balance_stroops(server, public_key: str) -> int:
    acct = server.accounts().account_id(public_key).call()
    for b in acct["balances"]:
        if b["asset_type"] == "native":
            return xlm_to_stroops(b["balance"])
    raise RuntimeError(f"no native balance for {public_key}")


def find_on_chain_by_memo(server, source_public: str, memo: str):
    """账本丢失兜底：扫付款方最近 50 笔交易，memo 命中返回 tx hash。"""
    page = (
        server.transactions()
        .for_account(source_public)
        .order(desc=True)
        .limit(50)
        .call()
    )
    for tx in page["_embedded"]["records"]:
        if tx.get("memo") == memo and tx.get("successful"):
            return tx["hash"]
    return None


def load_ledger() -> dict:
    path = os.path.join(ROOT, "execution-ledger.json")
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return {}


def save_ledger(ledger: dict) -> None:
    path = os.path.join(ROOT, "execution-ledger.json")
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(ledger, f, indent=2, ensure_ascii=False)
    os.replace(tmp, path)  # 原子落盘


def main() -> None:
    from stellar_sdk import Asset, Keypair, Network, Server, TransactionBuilder

    server = Server(HORIZON)

    with open(os.path.join(ROOT, "accounts.local.json")) as f:
        rd1 = json.load(f)
    keypairs = {
        "A": Keypair.from_secret(rd1["a_secret"]),
        "B": Keypair.from_secret(rd1["b_secret"]),
        "C": load_or_create_c(server),
    }
    address_book = {p: kp.public_key for p, kp in keypairs.items()}

    plan = settlement_plan(EXPENSES)
    instructions = transfers_to_payment_instructions(plan.transfers, address_book)
    sid = settlement_id(EXPENSES, address_book)

    print(f"settlement_id: {sid}")
    for e in EXPENSES:
        shares = {p: stroops_to_xlm(s) for p, s in split_expense(e).items()}
        print(f"支出 {e.payer} 垫付 {stroops_to_xlm(e.amount_stroops)} XLM"
              f"（{e.description}）份额 {shares}")
    for person in ("A", "B", "C"):
        print(f"净额 {person}: {stroops_to_xlm(plan.balances[person])} XLM"
              f"  {address_book[person]}")
    for ins in instructions:
        print(f"清单 {ins['from']} -> {ins['to']}  {ins['amount_xlm']} XLM")

    target = next(
        t for t in plan.transfers
        if t.from_person == EXECUTE_FROM and t.to_person == EXECUTE_TO
    )
    key = entry_key(sid, target.from_person, target.to_person, target.amount_stroops)
    memo = memo_for(key)
    source_kp = keypairs[target.from_person]
    dest_public = address_book[target.to_person]

    ledger = load_ledger()
    if key in ledger and ledger[key].get("tx_hash"):
        print(f"幂等跳过：账本已有 {key} tx {ledger[key]['tx_hash']}")
        tx_hash, already = ledger[key]["tx_hash"], True
        bal_before = bal_after = None
    else:
        on_chain = find_on_chain_by_memo(server, source_kp.public_key, memo)
        if on_chain:
            print(f"幂等跳过：链上 memo {memo} 已有 tx {on_chain}")
            ledger[key] = {"tx_hash": on_chain, "memo": memo, "recovered": True}
            save_ledger(ledger)
            tx_hash, already = on_chain, True
            bal_before = bal_after = None
        else:
            # 余额预检 + 收款账户存在性预检
            bal_before = native_balance_stroops(server, source_kp.public_key)
            need = target.amount_stroops + BASE_FEE_STROOPS + RESERVE_KEEP_STROOPS
            print(f"预检 {target.from_person} 余额 {stroops_to_xlm(bal_before)} XLM"
                  f"，需 >= {stroops_to_xlm(need)} XLM（金额+费+1 XLM 储备）")
            if bal_before < need:
                raise RuntimeError("insufficient balance, abort before submit")
            server.accounts().account_id(dest_public).call()  # 不存在则抛错中止

            source = server.load_account(source_kp.public_key)
            tx = (
                TransactionBuilder(
                    source_account=source,
                    network_passphrase=Network.TESTNET_NETWORK_PASSPHRASE,
                    base_fee=BASE_FEE_STROOPS,
                )
                .append_payment_op(
                    destination=dest_public,
                    asset=Asset.native(),
                    amount=target.amount_xlm,
                )
                .add_text_memo(memo)
                .set_timeout(60)
                .build()
            )
            tx.sign(source_kp)
            resp = server.submit_transaction(tx)
            assert resp.get("successful") is True, resp
            tx_hash, already = resp["hash"], False
            bal_after = native_balance_stroops(server, source_kp.public_key)
            print(f"实转 {target.from_person}->{target.to_person}"
                  f" {target.amount_xlm} XLM tx {tx_hash}"
                  f" ledger {resp.get('ledger')}")
            ledger[key] = {
                "tx_hash": tx_hash,
                "memo": memo,
                "from": target.from_person,
                "to": target.to_person,
                "amount_xlm": target.amount_xlm,
                "ledger": resp.get("ledger"),
                "source_balance_before_xlm": stroops_to_xlm(bal_before),
                "source_balance_after_xlm": stroops_to_xlm(bal_after),
            }
            save_ledger(ledger)

    evidence = {
        "network": "Stellar testnet",
        "settlement_id": sid,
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
            for e in EXPENSES
        ],
        "balances_xlm": {
            p: stroops_to_xlm(plan.balances[p]) for p in ("A", "B", "C")
        },
        "address_book": address_book,
        "transfers": [
            {"from": t.from_person, "to": t.to_person, "amount_xlm": t.amount_xlm}
            for t in plan.transfers
        ],
        "payment_instructions": instructions,
        "executed": {
            "from": target.from_person,
            "to": target.to_person,
            "amount_xlm": target.amount_xlm,
            "source_public": source_kp.public_key,
            "destination_public": dest_public,
            "memo": memo,
            "entry_key": key,
            "tx_hash": tx_hash,
            "already_executed_idempotent_skip": already,
            "source_balance_before_xlm": (
                stroops_to_xlm(bal_before) if bal_before is not None
                else ledger.get(key, {}).get("source_balance_before_xlm")
            ),
            "source_balance_after_xlm": (
                stroops_to_xlm(bal_after) if bal_after is not None
                else ledger.get(key, {}).get("source_balance_after_xlm")
            ),
            "explorer_tx": f"https://stellar.expert/explorer/testnet/tx/{tx_hash}",
        },
        "pending_transfers": [
            {"from": t.from_person, "to": t.to_person, "amount_xlm": t.amount_xlm}
            for t in plan.transfers
            if not (t.from_person == EXECUTE_FROM and t.to_person == EXECUTE_TO)
        ],
    }
    with open(os.path.join(ROOT, "evidence", "rd3-evidence.json"), "w") as f:
        json.dump(evidence, f, indent=2, ensure_ascii=False)
    print(json.dumps(evidence, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
