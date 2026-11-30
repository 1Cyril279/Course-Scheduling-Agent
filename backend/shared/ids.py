from __future__ import annotations

import time
import uuid


def new_id() -> str:
    """Return a sortable UUIDv7 when supported, with a compatible fallback."""
    uuid7 = getattr(uuid, "uuid7", None)
    if uuid7 is not None:
        return str(uuid7())
    timestamp_ms = int(time.time() * 1000)
    random_bits = uuid.uuid4().int & ((1 << 74) - 1)
    value = (timestamp_ms << 80) | (0x7 << 76) | random_bits
    value &= ~(0b11 << 62)
    value |= 0b10 << 62
    return str(uuid.UUID(int=value))

