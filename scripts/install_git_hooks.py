#!/usr/bin/env python3
"""Install the repository's advisory commit-msg hook without overwriting user hooks."""
from __future__ import annotations

import os
import stat
from pathlib import Path

HOOK = """#!/bin/sh
set -eu
repo_root=$(git rev-parse --show-toplevel)
python3 "$repo_root/scripts/check_commit_message.py" --file "$1"
"""


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    git_dir = Path(os.popen("git -C " + str(root) + " rev-parse --git-dir").read().strip())
    if not git_dir.is_absolute():
        git_dir = root / git_dir
    hooks = git_dir / "hooks"
    hooks.mkdir(parents=True, exist_ok=True)
    target = hooks / "commit-msg"
    if target.exists():
        existing = target.read_text(encoding="utf-8")
        if "scripts/check_commit_message.py" in existing:
            print("commit-msg hook is already installed.")
            return 0
        print(f"Refusing to overwrite existing hook: {target}")
        return 2
    target.write_text(HOOK, encoding="utf-8")
    target.chmod(target.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    print(f"Installed advisory hook: {target}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
