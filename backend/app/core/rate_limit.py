"""Token-bucket rate limiting. In-memory for single-process dev, Redis for multi-replica prod."""
from __future__ import annotations

import math
import threading
import time
from typing import Protocol


class RateLimiter(Protocol):
    def hit(self, key: str, limit_per_minute: int) -> tuple[bool, int]:
        """Consume one token. Returns (allowed, retry_after_seconds)."""


class InMemoryRateLimiter:
    def __init__(self) -> None:
        self._buckets: dict[str, tuple[float, float]] = {}  # key -> (tokens, last_refill_ts)
        self._lock = threading.Lock()

    def hit(self, key: str, limit_per_minute: int) -> tuple[bool, int]:
        rate = limit_per_minute / 60.0
        now = time.monotonic()
        with self._lock:
            tokens, last = self._buckets.get(key, (float(limit_per_minute), now))
            tokens = min(float(limit_per_minute), tokens + (now - last) * rate)
            if tokens >= 1:
                self._buckets[key] = (tokens - 1, now)
                return True, 0
            self._buckets[key] = (tokens, now)
            return False, max(1, math.ceil((1 - tokens) / rate))


# Atomic token bucket in Redis (one round trip, no race between replicas).
_LUA = """
local key, cap, rate, now = KEYS[1], tonumber(ARGV[1]), tonumber(ARGV[2]), tonumber(ARGV[3])
local b = redis.call('HMGET', key, 't', 'ts')
local tokens = tonumber(b[1]) or cap
local ts = tonumber(b[2]) or now
tokens = math.min(cap, tokens + (now - ts) * rate)
local allowed = 0
if tokens >= 1 then tokens = tokens - 1; allowed = 1 end
redis.call('HSET', key, 't', tokens, 'ts', now)
redis.call('EXPIRE', key, math.ceil(cap / rate) + 1)
return {allowed, tostring(tokens)}
"""


class RedisRateLimiter:
    def __init__(self, redis_client) -> None:  # redis.Redis
        self._r = redis_client
        self._script = redis_client.register_script(_LUA)

    def hit(self, key: str, limit_per_minute: int) -> tuple[bool, int]:
        rate = limit_per_minute / 60.0
        allowed, tokens = self._script(keys=[f"rl:{key}"], args=[limit_per_minute, rate, time.time()])
        if int(allowed):
            return True, 0
        return False, max(1, math.ceil((1 - float(tokens)) / rate))
