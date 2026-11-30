"""Process heartbeats expire in Redis; health checks never treat stale keys as alive."""

from __future__ import annotations

import os
import threading
import time

from redis import Redis

from backend.shared.config import get_settings

STOP = threading.Event()
THREAD: threading.Thread | None = None


def key(kind: str) -> str:
    return f"scheduler:heartbeat:{kind}"


def heartbeat_loop() -> None:
    client = Redis.from_url(get_settings().redis_url, socket_timeout=3, socket_connect_timeout=3)
    while not STOP.is_set():
        try:
            client.set(key(os.environ.get("WORKER_KIND", "default")), str(time.time()), ex=60)
        except Exception:
            pass
        STOP.wait(15)
    client.close()


def start_heartbeat(**kwargs: object) -> None:
    global THREAD
    if THREAD and THREAD.is_alive():
        return
    STOP.clear()
    THREAD = threading.Thread(target=heartbeat_loop, daemon=True)
    THREAD.start()


def stop_heartbeat(**kwargs: object) -> None:
    STOP.set()


def alive(kind: str) -> bool:
    client = Redis.from_url(get_settings().redis_url, socket_timeout=3, socket_connect_timeout=3)
    try:
        value = client.get(key(kind))
        return value is not None and time.time() - float(value) < 60
    finally:
        client.close()
