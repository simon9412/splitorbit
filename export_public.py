#!/usr/bin/env python3
"""Export the public-repo staging tree for SplitOrbit (RD-10).

Copies only the allowlisted public files (code + README + LICENSE + ux
pages + public evidence) into a destination directory outside this repo,
excluding internal material (pm/, qa/, docs/) and any local secret file
(accounts.local.json / *.local.json). Runs a secret scan over the exported
tree and fails (exit 1) on any hit. Does not publish anything and does not
create a remote repository.

Usage (from the repo root):
    python3 export_public.py /tmp/splitorbit-public
    python3 export_public.py --check        # list + scan only, no copy
"""

from __future__ import annotations

import hashlib
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Allowlist, relative to this directory. Directories are copied recursively
# minus EXCLUDED_NAMES / EXCLUDED_SUFFIXES below.
INCLUDE_FILES = [
    "README.md",
    "LICENSE",
    "PUBLIC-EXPORT.md",
    "export_public.py",
    "run_selftest.py",
    "demo.py",
    "testnet_transfer.py",
    "requirements.txt",
    "execution-ledger.json",
    ".gitignore",
]
INCLUDE_DIRS = ["core", "tests", "evidence"]
# ux pages: prefer ux/ in this tree; fall back to the legacy location
# back to the sibling ux/splitorbit-20261220/ in the internal repo. Either
# way they land as ux/ in the public tree.
UX_CANDIDATES = [HERE / "ux", HERE.parent / "ux" / "splitorbit-20261220"]

EXCLUDED_DIRS = {"pm", "qa", "docs", "__pycache__", ".venv", ".git"}
EXCLUDED_NAMES = {"accounts.local.json"}
EXCLUDED_SUFFIXES = (".local.json", ".pyc", ".pem", ".key")

# Secret patterns. Public keys (G...) are public information and allowed;
# Stellar secret keys (S...), private-key headers and credential tokens are
# not. Patterns are assembled so this file does not match itself.
SECRET_PATTERNS = {
    "stellar_secret": re.compile(r"\bS[A-Z2-7]{55}\b"),
    "private_key_header": re.compile("BEGIN [A-Z ]*" + "PRIVATE" + " KEY"),
    "github_token": re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b|github_pat_[A-Za-z0-9_]{20,}"),
    "aws_access_key": re.compile(r"\bAKIA[A-Z0-9]{16}\b"),
    "bearer_token": re.compile(r"Bearer\s+[A-Za-z0-9._\-]{20,}"),
    "credential_assignment": re.compile(
        r"(?i)\b(api[_-]?key|access[_-]?token|password)\s*[:=]\s*['\"][^'\"]{8,}['\"]"
    ),
}


def collect() -> list[tuple[Path, str]]:
    """Return (source path, path relative to public root) pairs."""
    pairs: list[tuple[Path, str]] = []
    for name in INCLUDE_FILES:
        src = HERE / name
        if not src.is_file():
            raise SystemExit(f"missing allowlisted file: {name}")
        pairs.append((src, name))
    for dirname in INCLUDE_DIRS:
        base = HERE / dirname
        if not base.is_dir():
            raise SystemExit(f"missing allowlisted dir: {dirname}")
        for src in sorted(base.rglob("*")):
            if src.is_file() and keep(src):
                pairs.append((src, str(src.relative_to(HERE))))
    ux_src = next((p for p in UX_CANDIDATES if p.is_dir()), None)
    if ux_src is None:
        raise SystemExit("ux pages not found (ux/ in this tree)")
    for src in sorted(ux_src.rglob("*")):
        if src.is_file() and keep(src):
            pairs.append((src, "ux/" + str(src.relative_to(ux_src))))
    return pairs


def keep(path: Path) -> bool:
    if any(part in EXCLUDED_DIRS for part in path.parts):
        return False
    if path.name in EXCLUDED_NAMES or path.name == ".env":
        return False
    return not path.name.endswith(EXCLUDED_SUFFIXES)


def scan(pairs: list[tuple[Path, str]]) -> list[str]:
    hits: list[str] = []
    for src, rel in pairs:
        try:
            text = src.read_text(encoding="utf-8")
        except (UnicodeDecodeError, ValueError):
            continue  # binary asset (e.g. ux screenshot); name rules already applied
        for label, pattern in SECRET_PATTERNS.items():
            if pattern.search(text):
                hits.append(f"{rel}: {label}")
    return hits


def main(argv: list[str]) -> int:
    check_only = "--check" in argv
    args = [a for a in argv if a != "--check"]
    if not check_only and len(args) != 1:
        print(__doc__)
        return 2
    pairs = collect()
    hits = scan(pairs)
    for _, rel in pairs:
        print(f"include {rel}")
    print(f"files: {len(pairs)}")
    if hits:
        print("SECRET SCAN HITS:")
        for hit in hits:
            print(f"  {hit}")
        return 1
    print("secret scan: 0 hits")
    if check_only:
        return 0
    dest = Path(args[0]).expanduser().resolve()
    if dest == HERE or HERE in dest.parents:
        print("destination must be outside the repo tree")
        return 2
    if dest.exists() and any(dest.iterdir()):
        print(f"destination not empty, refusing to overwrite: {dest}")
        return 2
    manifest_lines = []
    for src, rel in pairs:
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        manifest_lines.append(f"{digest}  {rel}")
    (dest / "EXPORT-MANIFEST.txt").write_text(
        "# SplitOrbit public export manifest (sha256  path)\n"
        + "\n".join(manifest_lines)
        + "\n",
        encoding="utf-8",
    )
    print(f"exported {len(pairs)} files + EXPORT-MANIFEST.txt -> {dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
