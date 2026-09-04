"""Small local tracked-file guard, not a replacement for hosted secret scanning."""

import re
import subprocess
import sys
from pathlib import Path

PATTERNS = [
    re.compile(r"sk-or-v1-[A-Za-z0-9]{48,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{70,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
]


def main() -> int:
    tracked = subprocess.run(["git", "ls-files", "-z"], capture_output=True, check=True).stdout
    failures = []
    for name in tracked.decode("utf-8").split("\0"):
        if not name:
            continue
        path = Path(name)
        if path.name == ".env" or (path.name.startswith(".env.") and path.name != ".env.example"):
            failures.append(f"{name}: private environment file is tracked")
        if not path.is_file() or path.suffix in {".png", ".pdf"}:
            continue
        content = path.read_text(encoding="utf-8", errors="replace")
        for line_number, line in enumerate(content.splitlines(), 1):
            if any(pattern.search(line) for pattern in PATTERNS):
                failures.append(f"{name}:{line_number}: possible credential (value omitted)")
    if failures:
        print("\n".join(failures), file=sys.stderr)
        return 1
    print("Tracked-file secret checks passed. This guard recognizes common key formats only.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
