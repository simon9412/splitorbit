#!/usr/bin/env python3
"""SplitOrbit RD-1: Stellar testnet transfer proof.

Creates two testnet accounts, funds them via friendbot, sends one XLM
payment A -> B, and writes public evidence to evidence/rd1-evidence.json.
Secret keys are written only to accounts.local.json (chmod 600,
gitignored) and never printed. Testnet only -- no real funds.
RD-5: re-running creates NEW accounts and overwrites
evidence/rd1-evidence.json; the recorded RD-1 evidence then no
longer matches accounts.local.json. Run only to reproduce from scratch.
"""
import json
import os
import time

import requests
from stellar_sdk import Asset, Keypair, Network, Server, TransactionBuilder

HORIZON = "https://horizon-testnet.stellar.org"
FRIENDBOT = "https://friendbot.stellar.org"
HERE = os.path.dirname(os.path.abspath(__file__))


def fund(public_key: str) -> dict:
    r = requests.get(FRIENDBOT, params={"addr": public_key}, timeout=60)
    r.raise_for_status()
    return r.json()


def balance(server: Server, public_key: str) -> str:
    acct = server.accounts().account_id(public_key).call()
    for b in acct["balances"]:
        if b["asset_type"] == "native":
            return b["balance"]
    raise RuntimeError(f"no native balance for {public_key}")


def main() -> None:
    server = Server(HORIZON)
    a = Keypair.random()
    b = Keypair.random()
    print(f"A public: {a.public_key}")
    print(f"B public: {b.public_key}")
    # Persist secrets FIRST so a later network failure cannot orphan funded accounts.
    secrets_path = os.path.join(HERE, "accounts.local.json")
    existing = {}
    if os.path.exists(secrets_path):
        with open(secrets_path) as f:
            existing = json.load(f)
    existing.update({
        "warning": "TESTNET ONLY secret keys, local demo use, do not commit/share",
        "a_public": a.public_key,
        "a_secret": a.secret,
        "b_public": b.public_key,
        "b_secret": b.secret,
    })
    with open(secrets_path, "w") as f:
        json.dump(existing, f, indent=2)
    os.chmod(secrets_path, 0o600)

    fund_a = fund(a.public_key)
    print(f"friendbot A tx: {fund_a.get('hash')}")
    fund_b = fund(b.public_key)
    print(f"friendbot B tx: {fund_b.get('hash')}")

    # Horizon may need a moment to index the new accounts.
    for _ in range(10):
        try:
            bal_a_before = balance(server, a.public_key)
            bal_b_before = balance(server, b.public_key)
            break
        except Exception:
            time.sleep(2)
    else:
        raise RuntimeError("accounts not visible on Horizon after funding")
    print(f"before: A={bal_a_before} XLM  B={bal_b_before} XLM")

    source = server.load_account(a.public_key)
    tx = (
        TransactionBuilder(
            source_account=source,
            network_passphrase=Network.TESTNET_NETWORK_PASSPHRASE,
            base_fee=100,
        )
        .append_payment_op(destination=b.public_key, asset=Asset.native(), amount="10")
        .add_text_memo("SplitOrbit RD-1")
        .set_timeout(60)
        .build()
    )
    tx.sign(a)
    resp = server.submit_transaction(tx)
    tx_hash = resp["hash"]
    print(f"payment tx: {tx_hash}  successful={resp.get('successful')}  ledger={resp.get('ledger')}")

    bal_a_after = balance(server, a.public_key)
    bal_b_after = balance(server, b.public_key)
    print(f"after:  A={bal_a_after} XLM  B={bal_b_after} XLM")

    assert resp.get("successful") is True
    assert float(bal_b_after) == float(bal_b_before) + 10.0

    evidence = {
        "network": "Stellar testnet",
        "horizon": HORIZON,
        "account_a": a.public_key,
        "account_b": b.public_key,
        "friendbot_tx_a": fund_a.get("hash"),
        "friendbot_tx_b": fund_b.get("hash"),
        "balance_a_before": bal_a_before,
        "balance_b_before": bal_b_before,
        "payment_amount_xlm": "10",
        "payment_memo": "SplitOrbit RD-1",
        "payment_tx_hash": tx_hash,
        "payment_ledger": resp.get("ledger"),
        "payment_successful": resp.get("successful"),
        "balance_a_after": bal_a_after,
        "balance_b_after": bal_b_after,
        "explorer_tx": f"https://stellar.expert/explorer/testnet/tx/{tx_hash}",
        "explorer_a": f"https://stellar.expert/explorer/testnet/account/{a.public_key}",
        "explorer_b": f"https://stellar.expert/explorer/testnet/account/{b.public_key}",
    }
    with open(os.path.join(HERE, "evidence", "rd1-evidence.json"), "w") as f:
        json.dump(evidence, f, indent=2, ensure_ascii=False)

    secrets_path = os.path.join(HERE, "accounts.local.json")
    existing = {}
    if os.path.exists(secrets_path):
        with open(secrets_path) as f:
            existing = json.load(f)
    existing.update({
        "warning": "TESTNET ONLY secret keys, local demo use, do not commit/share",
        "a_public": a.public_key,
        "a_secret": a.secret,
        "b_public": b.public_key,
        "b_secret": b.secret,
    })
    with open(secrets_path, "w") as f:
        json.dump(existing, f, indent=2)
    os.chmod(secrets_path, 0o600)
    print(json.dumps(evidence, indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()
