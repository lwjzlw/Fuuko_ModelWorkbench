"""CLI: statically inspect explicitly given DSH package directories.

Usage:
  python scripts/check_dsh_compat.py <package_dir> [<package_dir> ...] [--json]
  python scripts/check_dsh_compat.py --fixtures [--json]   # bundled pinned upstream samples + controlled fixture

Never executes plugin code. Exit code 0 even when packages are unsupported;
2 on usage error.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import mw_paths  # noqa: E402,F401  (module folders under src/)

import dsh_compat  # noqa: E402

FIXTURES = [
    ROOT / "dsh_bridge" / "fixtures" / "upstream-f3803c9" / name
    for name in ("tool-todo", "tool-ask-user", "browser-use-playwright-mcp", "skill-office")
] + [ROOT / "dsh_bridge" / "fixtures" / "pure-text-tools"]


def main(argv: list[str]) -> int:
    as_json = "--json" in argv
    args = [a for a in argv if a not in ("--json",)]
    if args == ["--fixtures"]:
        dirs = FIXTURES
    elif args and not any(a.startswith("--") for a in args):
        dirs = [Path(a) for a in args]
    else:
        print(__doc__, file=sys.stderr)
        return 2
    reports = dsh_compat.compat_report(dirs)
    if as_json:
        print(json.dumps(reports, ensure_ascii=False, indent=2))
        return 0
    print(f"DSH baseline {dsh_compat.DSH_BASELINE} ({dsh_compat.DSH_BASELINE_VERSION})")
    for r in reports:
        print(f"- {r.get('package') or r['package_dir']}: category={r['category']} status={r['status']}")
        for reason in r["reasons"]:
            print(f"    · {reason}")
        if r.get("skills"):
            print(f"    · SKILL.md resources: {len(r['skills'])} (import manifest only)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
