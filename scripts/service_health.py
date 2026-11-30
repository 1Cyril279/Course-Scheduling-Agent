"""Exit nonzero on dependency or process failure; never log connection strings."""
from __future__ import annotations

import os
import sys
from urllib.request import urlopen


def main() -> int:
    try:
        if sys.argv[1] == "api":
            with urlopen("http://127.0.0.1:8000/api/ready", timeout=8) as response:
                return 0 if response.status == 200 else 1
        from backend.services.service_heartbeat import alive
        return 0 if alive(os.environ["WORKER_KIND"]) else 1
    except Exception:
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
