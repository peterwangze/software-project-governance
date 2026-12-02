#!/usr/bin/env python3
"""Package-root forwarding shim — FIX-603 (REL-108 S17).

Forwards the command line to
``skills/software-project-governance/infra/cleanup.py`` exactly as if that
file had been invoked directly. No argument is added, defaulted or rewritten;
in particular the shim inherits the real entry's defaults (no ``--dry-run``,
target root is the current directory). When the real entry is missing, print
one line to stderr and exit 2.
"""
import runpy
import sys
from pathlib import Path

_TARGET = (
    Path(__file__).resolve().parent.parent
    / "skills"
    / "software-project-governance"
    / "infra"
    / "cleanup.py"
)


def main() -> None:
    if not _TARGET.is_file():
        print(f"forwarding target not found: {_TARGET}", file=sys.stderr)
        sys.exit(2)
    sys.argv[0] = str(_TARGET)
    runpy.run_path(str(_TARGET), run_name="__main__")


if __name__ == "__main__":
    main()
