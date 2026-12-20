# SplitOrbit — Stellar testnet 分账结算演示

多人共同支出均分 → 净额轧差 → 最少笔数结算清单 → Stellar **testnet**
逐笔实转（幂等）。仅 testnet，无真实资金、未上主网。
本仓为公开仓根目录视角：以下命令均在本仓根目录执行。
授权：MIT（见 `LICENSE`）。

## 一条命令离线自测 + demo dry-run

```bash
python3 run_selftest.py
```

纯 Python 3 标准库、零依赖、不联网、不读私钥：跑 `tests/` 全部
单元测试，再跑 demo dry-run 并断言示例净额/清单，失败退出码非 0。
已验证环境：Python 3.12.3。

预期输出（节选，测试逐行 `... ok` 省略）：

```
Ran 33 tests in 0.006s

OK
demo dry-run preview:
{
  "network": "Stellar testnet",
  ...
  "balances_xlm": {
    "A": "5.3333332",
    "B": "-0.6666666",
    "C": "-4.6666666"
  },
  "transfers": [
    { "from": "C", "to": "A", "amount_xlm": "4.6666666", ... },
    { "from": "B", "to": "A", "amount_xlm": "0.6666666", ... }
  ],
  ...
}
SELFTEST OK: 33 unit tests + demo dry-run
```

最后一行 `SELFTEST OK` 且退出码 0 即跑对。

单独跑 demo 预览（同样离线；默认把预览写到 `evidence/rd4-evidence.json`，
会覆盖仓内已入库的 execute 轮证据并使工作区变脏，彩排时建议 `--out`
指到仓外路径，如 `--out /tmp/splitorbit-demo.json`）：

```bash
python3 demo.py --out /tmp/splitorbit-demo.json  # dry-run 预览（默认）
python3 demo.py --execute  # 逐笔 testnet 执行，见下
```

## 目录结构

```
.
├── README.md                  # 本文件
├── LICENSE                    # MIT
├── PUBLIC-EXPORT.md           # 公开仓导出清单（暂存准备，未发布）
├── export_public.py           # 导出 allowlist + secret 扫描
├── run_selftest.py            # 一条命令：单元测试 + demo dry-run
├── demo.py                    # RD-4 端到端入口（SplitOrbitDemo 接口类）
├── testnet_transfer.py        # RD-1 双账户注资 + A→B 10 XLM 验证脚本
├── core/
│   ├── __init__.py
│   ├── split.py               # RD-2 分账核心（纯算法）
│   └── settle.py              # RD-3 结算幂等/预检 + 示例实转 main
├── tests/
│   ├── __init__.py
│   ├── test_split.py          # RD-2 测试（20 个）
│   ├── test_settle.py         # RD-3 测试（2 个）
│   └── test_demo.py           # RD-4 测试（11 个，含 RD-7 QA-4 回归 5 个）
├── evidence/                  # 公开证据（公钥/哈希/余额，无私钥）
│   ├── rd1-evidence.json
│   ├── rd3-evidence.json
│   └── rd4-*.json             # 执行轮 / dry-run 轮 / 幂等重跑轮
├── execution-ledger.json      # 幂等账本（仅公开 tx 信息，见下）
├── ux/                        # 三页终稿页面（index.html，本地模拟结算）
├── requirements.txt           # 仅实转需要 stellar-sdk + requests（已锁已验证版本）
└── .gitignore                 # accounts.local.json/.env/*.pem/*.key 永不进仓
```

## 已实转证据（testnet，2026-12-20）

示例局：A 垫付晚餐 10 XLM、B 垫付打车 4 XLM，A/B/C 均摊。
净额 A +5.3333332 / B −0.6666666 / C −4.6666666 XLM；
清单 C→A 4.6666666、B→A 0.6666666 XLM，两笔均已实转：

- RD-1 A→B 10 XLM：tx `ba909e57dea8e9b2abc22ee53b8c70d61f2c8143efaf372b87fd952dfbcd957b`
  （ledger 6347214）https://stellar.expert/explorer/testnet/tx/ba909e57dea8e9b2abc22ee53b8c70d61f2c8143efaf372b87fd952dfbcd957b
- RD-3 B→A 0.6666666 XLM：tx `5d6a4a5d822a40fe98c3e05744b0665001b52bf77dd0a7366ebfe61f04bbe660`
  （ledger 6347297）https://stellar.expert/explorer/testnet/tx/5d6a4a5d822a40fe98c3e05744b0665001b52bf77dd0a7366ebfe61f04bbe660
- RD-4 C→A 4.6666666 XLM：tx `42a50a85616a61828772faafc2676494287baa158bead20c21c66c6dac00425e`
  （ledger 6347319）https://stellar.expert/explorer/testnet/tx/42a50a85616a61828772faafc2676494287baa158bead20c21c66c6dac00425e

公钥 A `GBWDKBFNEI2HI5W6BRGKP2RDMPGVOZQ5DR6IHSQFYUC3GO46M2SPQK24`、
B `GAYIC6M6SY4WBSIGKZA5EJCFE27UXNOT26VJJTCPJSZTWNF76LDT6GKR`、
C `GDWGZA5W5ITCAF2SKGZ5DXS3BBPGJTCQYRBXMVZ3VA6XUCWWH27DMC3J`
（friendbot 注资的 testnet 演示账户）。

## 接口（`demo.py` 的 `SplitOrbitDemo`，供页面/后端对齐）

1. 建局绑公钥 `create_group(members: {person: public_key})` → `{members}`；至少 2 人，
   dict 序 = 加入顺序（轧差并列与余数口径都按此序）。
2. 记支出 `add_expense(payer, amount_xlm: str, participants, description)`
   → 支出回显 + 每人份额 `shares_xlm`；金额用 XLM 字符串（防浮点），
   局外人、单笔 >100000 XLM、>7 位小数（含尾零字面）/科学计数法直接
   报错拒绝不舍入。`participants` 按成员加入序重排后分余数，勾选
   顺序不影响份额（RD-7）。
   删成员 `remove_member(person)` / 删支出
   `delete_expense(index|Expense)`（下标 = preview expenses 序）：
   快照冻结后只排队到下一轮（`next_round()` 应用、当前清单不变）；
   未冻结删支出立即生效，删成员在无关联支出时立即生效、有关联
   支出时下一轮生效且历史净额保留到结清。
3. 结算预览 `preview()`（只读不签名）→ `{network, settlement_id, members,
   expenses[], balances_xlm, transfers[]（含 entry_key/memo/status/tx_hash/
   explorer_tx）, payment_instructions[]（含 from/to/source_public/
   destination_public/amount_xlm/memo）}`。首次生成即冻结快照，之后改单
   只进下一轮（`next_round()` 应用），已生成清单不变。
4. 逐笔执行 `execute(keypairs)` → 每笔 `{from,to,amount_xlm,entry_key,memo,
   status, action: submitted|idempotent_skip_ledger|idempotent_skip_onchain_memo,
   tx_hash, ledger?, source_balance_before/after_xlm?}`；
   余额预检（金额 + 费 100 stroops + 1 XLM 储备）与收款账户存在性预检
   不过则提交前中止抛错。全部条目已在账本时不联网、不需要 stellar-sdk。
5. 状态查询 `status()` → 每笔 `{from,to,amount_xlm,entry_key,memo,
   status: pending|executed, tx_hash, explorer_tx}`。

核心算法（`core/split.py`）：金额全程整数 stroop（1 XLM = 10_000_000 stroops），
不用浮点；`xlm_to_stroops` / `stroops_to_xlm` 整数/字符串互转（任意
位数不丢精度），字面只接受 `整数[.1~7位小数]`；
均分余数 r 按 participants 顺序前 r 人各多承担 1 stroop（demo 层先按
加入序重排 participants）；
净额正 = 应收、负 = 应付、和恒为 0；轧差每一步重新选「应收最多 ×
应付最多」配对（部分结清后重选，RD-7 按 QA-4 裁决），同额按加入
顺序，转账笔数 ≤ 非零净额人数 − 1；
`transfers_to_payment_instructions(transfers, address_book)` 生成支付指令。
JS 侧实现提醒：金额必须 BigInt（stroop 整数/字符串传输），禁止 Number 浮点。

幂等（`core/settle.py`）：entry_key = sha256(settlement_id|from|to|amount_stroops)，
settlement_id 由支出 + 地址簿规范 JSON 哈希；memo = `SO-RD3-<entry_key 前 12 位>`；
先查 `execution-ledger.json`、再按 memo 扫链上最近 50 笔兜底，
同条目重复执行不重复转账。

## testnet 实转复现（需要私钥与依赖）

```bash
pip install -r requirements.txt   # stellar-sdk + requests
python3 demo.py --execute
```

`--execute` 从仓根 `accounts.local.json`（gitignored、chmod 600，
字段 `a_public/a_secret/b_public/b_secret/c_public/c_secret`）读私钥入内存，
不打印、不进仓。仓库不含任何私钥：克隆后没有该文件时只能 dry-run；
要自己实转，先跑 `python3 testnet_transfer.py` 新建 A/B
testnet 账户（会覆盖 `evidence/rd1-evidence.json`，旧证据与新账户不再对应），
C 账户由 `core/settle.py` main 首次运行新建注资并写入同一文件。
签名在本地/后端密钥托管完成，页面只传公钥与指令、永不接触私钥。

## 已知限制

- 仅 Stellar testnet、仅原生 XLM、仅均分（余数按参与人顺序前 r 人 +1 stroop）；
  无多资产/权重分账、无主网、无并发执行锁（单进程演示）。
- 演示局成员/支出写死在 `demo.build_demo()`（A/B/C + 2 笔）；接口类本身
  支持任意成员/支出，页面联调时由后端参数化。页面未接链上签名。
- `execution-ledger.json` 随仓保存的只是公开 tx 记录；换机/换账户后
  settlement_id 变化、旧条目不命中，幂等兜底靠 memo 扫链上最近 50 笔窗口。
- 金额单笔上限 100000 XLM 为 testnet 演示口径（2026-12-20 定版）；
  结算快照冻结后改单进下一轮，执行中条目不回滚。
- evidence 的 `transfers` 与 `final_status` 同口径（执行后刷新，
  RD-7 修正 rd4-evidence 曾留 execute 前 pending 快照的问题）。
