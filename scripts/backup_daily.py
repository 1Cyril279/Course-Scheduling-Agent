"""Daily systemd backup wrapper; requires an intentional maintenance window."""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", type=Path, required=True)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--project", default="scheduler-production")
    args = parser.parse_args()
    destination = args.root / datetime.now(UTC).strftime("%Y-%m-%dT%H%M%SZ")
    subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.backup_production",
            "--env",
            str(args.env),
            "--project",
            args.project,
            "--destination",
            str(destination),
            "--allow-downtime",
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
