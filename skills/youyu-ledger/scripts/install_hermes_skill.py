#!/usr/bin/env python3
"""Portable installer for the Youyu Hermes Agent skill.

Designed for develop-locally -> sync via GitHub -> deploy on target machine.
Never modifies ~/.hermes/config.yaml automatically; instead installs (symlinks
or copies) the skill directory and prints the exact ready-to-paste MCP snippet
resolved for the current machine.
"""

import argparse
import os
from pathlib import Path
import shutil
import sys


SKILL_SRC = Path(__file__).resolve().parent.parent
REPO_ROOT = SKILL_SRC.parent.parent
MCP_ENTRY = REPO_ROOT / "youyu_mcp.py"
DEFAULT_TARGET = Path.home() / ".hermes" / "skills" / "youyu-ledger"


def _yaml_quote(value):
    escaped = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def build_mcp_yaml_snippet(*, python_bin, mcp_script=MCP_ENTRY, db_path=None, web_ui_mode="on-demand"):
    lines = [
        "mcp_servers:",
        "  youyu:",
        f"    command: {_yaml_quote(python_bin)}",
        "    args:",
        f"      - {_yaml_quote(mcp_script)}",
        "    env:",
        f"      YOUYU_WEB_UI: {_yaml_quote(web_ui_mode)}",
    ]
    if db_path:
        lines.append(f"      YOUYU_DB: {_yaml_quote(Path(db_path).expanduser().resolve())}")
    lines.extend([
        "    enabled: true",
        "    timeout: 60",
    ])
    return "\n".join(lines)


def _remove_existing(target):
    if target.is_symlink() or target.is_file():
        target.unlink()
    elif target.is_dir():
        shutil.rmtree(target)


def install_skill(target, *, mode="symlink", force=False, dry_run=False):
    src = SKILL_SRC.resolve()
    dest = Path(target).expanduser()
    if not (src / "SKILL.md").is_file():
        raise FileNotFoundError(f"SKILL.md not found in {src}")

    if dest.exists() or dest.is_symlink():
        if mode == "symlink" and dest.is_symlink() and dest.resolve() == src:
            return {"status": "already_linked", "source": str(src), "target": str(dest), "mode": mode}
        if not force:
            raise FileExistsError(f"target already exists: {dest} (pass --force to replace)")
        if not dry_run:
            _remove_existing(dest)

    if not dry_run:
        dest.parent.mkdir(parents=True, exist_ok=True)
        if mode == "symlink":
            dest.symlink_to(src, target_is_directory=True)
        elif mode == "copy":
            shutil.copytree(src, dest, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".DS_Store"))
        else:
            raise ValueError(f"unsupported mode: {mode}")

    return {"status": "dry_run" if dry_run else "installed", "source": str(src), "target": str(dest), "mode": mode}


def main(argv=None):
    default_mode = "copy" if os.name == "nt" else "symlink"
    parser = argparse.ArgumentParser(description="Install Youyu Hermes Agent skill and print MCP config snippet.")
    parser.add_argument("--mode", choices=("symlink", "copy"), default=default_mode,
                        help=f"Install mode (default: {default_mode}; symlink auto-updates on git pull)")
    parser.add_argument("--target", type=Path, default=DEFAULT_TARGET,
                        help=f"Destination skill directory (default: {DEFAULT_TARGET})")
    parser.add_argument("--db", default=None,
                        help="Optional custom SQLite ledger path to include as YOUYU_DB in the printed MCP snippet")
    parser.add_argument("--web-ui", dest="web_ui_mode", choices=("on-demand", "disabled", "eager"), default="on-demand",
                        help="Web UI policy for YOUYU_WEB_UI (default: on-demand, keeps Web UI off until commanded)")
    parser.add_argument("--python", dest="python_bin", default=sys.executable,
                        help="Python executable path for MCP config (default: current python3)")
    parser.add_argument("--force", action="store_true", help="Replace existing destination if present")
    parser.add_argument("--dry-run", action="store_true", help="Preview actions and print MCP snippet without writing")
    args = parser.parse_args(argv)

    try:
        res = install_skill(args.target, mode=args.mode, force=args.force, dry_run=args.dry_run)
    except (OSError, ValueError) as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    print(f"[{res['status']}] mode={res['mode']}  {res['target']} <- {res['source']}")
    print()
    print("请将以下片段合并到你的 ~/.hermes/config.yaml 中（脚本不会自动修改 config.yaml）：")
    print("-" * 68)
    print(build_mcp_yaml_snippet(python_bin=args.python_bin, db_path=args.db, web_ui_mode=args.web_ui_mode))
    print("-" * 68)
    print()
    print("完成后可用以下命令快速自检：")
    print(f"  {args.python_bin} {REPO_ROOT / 'youyu.py'} --format text status")
    return 0


if __name__ == "__main__":
    sys.exit(main())
