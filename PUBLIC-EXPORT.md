# SplitOrbit 公开仓导出清单（暂存准备，未发布）

本文件 + `export_public.py` 是公开仓的暂存准备（RD-10，2026-12-20）：
只准备导出内容与校验，**不发布、不建公开仓**；发布等老板确认。

## 公开仓包含（allowlist）

- 代码：`core/`（split/settle）、`demo.py`、`testnet_transfer.py`、
  `run_selftest.py`、`export_public.py`、`tests/`、`requirements.txt`
- 文档：`README.md`（公开仓根目录视角）、`LICENSE`（MIT）、本文件
- ux 页面：`ux/`（导出时统一落公开仓根目录 `ux/`）
- 公开证据：`evidence/*.json`、`execution-ledger.json`
  （仅 testnet 公钥/哈希/余额，无私钥；README 证据链接依赖它们）
- `.gitignore`（含 accounts.local.json / .env / *.pem / *.key）

## 公开仓排除

- `pm/`、`qa/`（内部需求/提交草稿/测试清单，留内部仓）
- `docs/`（RD-1~RD-4 原始 README，含内部流程引用，留内部仓）
- `accounts.local.json` 及一切 `*.local.json`、`.env`、`*.pem`、`*.key`
  （私钥只存本地，永不进仓）
- `__pycache__/`、`.venv/` 等构建产物

## 导出与校验

在仓库根目录执行：

```bash
python3 export_public.py --check            # 只列清单 + secret 扫描
python3 export_public.py /tmp/splitorbit-public   # 导出到仓外目录
cd /tmp/splitorbit-public
python3 run_selftest.py                     # 模拟新克隆：33 tests + dry-run
python3 demo.py --out /tmp/splitorbit-demo.json   # dry-run 预览
```

导出脚本对全部导出文件做 secret 扫描（Stellar secret、私钥头、
GitHub/AWS token、Bearer、api-key/password 赋值），任一命中退出码非 0
且不写出。导出目录附 `EXPORT-MANIFEST.txt`（每文件 sha256）。

边界不变：仅 Stellar testnet、无真实资金、未上主网；克隆默认只能
dry-run，`--execute` 需自备 testnet 私钥（见 README 覆盖警告）。
