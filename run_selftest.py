#!/usr/bin/env python3
"""SplitOrbit 一条命令离线自测 + demo dry-run（纯标准库，不联网、不读私钥）。

用法（仓根目录）：
    python3 run_selftest.py

依次跑 tests/ 全部单元测试，再跑 demo dry-run 并断言示例净额/清单；
任一步失败退出码非 0。dry-run 只打印预览，不写 evidence 文件。
"""
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def main() -> int:
    suite = unittest.defaultTestLoader.discover(
        os.path.join(HERE, "tests"), pattern="test_*.py", top_level_dir=HERE
    )
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    if not result.wasSuccessful():
        print("SELFTEST FAILED: unit tests")
        return 1

    from demo import build_demo

    demo = build_demo()
    preview = demo.preview()
    assert preview["balances_xlm"] == {
        "A": "5.3333332", "B": "-0.6666666", "C": "-4.6666666",
    }, preview["balances_xlm"]
    assert [(t["from"], t["to"], t["amount_xlm"]) for t in preview["transfers"]] == [
        ("C", "A", "4.6666666"), ("B", "A", "0.6666666"),
    ], preview["transfers"]
    print("demo dry-run preview:")
    print(json.dumps(preview, indent=2, ensure_ascii=False))
    print(f"SELFTEST OK: {result.testsRun} unit tests + demo dry-run")
    return 0


if __name__ == "__main__":
    sys.exit(main())
