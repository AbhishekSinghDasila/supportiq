"""Job queue adapters.

* InMemoryJobQueue — single process (dev/tests). Supports delayed retries + DLQ.
* RedisJobQueue    — Redis Streams with a consumer group: at-least-once delivery, crash
                     recovery via XAUTOCLAIM, delayed retries via a sorted set, DLQ stream.
"""
from __future__ import annotations

import heapq
import itertools
import json
import socket
import threading
import time
from dataclasses import asdict

from app.domain.ports import Job


class InMemoryJobQueue:
    def __init__(self) -> None:
        self._heap: list[tuple[float, int, Job]] = []
        self._seq = itertools.count()
        self._dlq: list[Job] = []
        self._cv = threading.Condition()

    def enqueue(self, job: Job, delay_seconds: float = 0) -> None:
        with self._cv:
            heapq.heappush(self._heap, (time.monotonic() + delay_seconds, next(self._seq), job))
            self._cv.notify()

    def dequeue(self, timeout_seconds: float = 1.0) -> Job | None:
        deadline = time.monotonic() + timeout_seconds
        with self._cv:
            while True:
                now = time.monotonic()
                if self._heap and self._heap[0][0] <= now:
                    return heapq.heappop(self._heap)[2]
                if now >= deadline:
                    return None
                wait = deadline - now
                if self._heap:
                    wait = min(wait, self._heap[0][0] - now)
                self._cv.wait(timeout=max(wait, 0.001))

    def ack(self, job: Job) -> None:  # nothing to do in-memory
        pass

    def dead_letter(self, job: Job) -> None:
        with self._cv:
            self._dlq.append(job)

    def dead_letters(self, limit: int = 100) -> list[Job]:
        with self._cv:
            return list(self._dlq[-limit:])

    def depth(self) -> int:
        with self._cv:
            return len(self._heap)


class RedisJobQueue:
    STREAM, GROUP, DELAYED, DLQ = "jobs", "workers", "jobs:delayed", "jobs:dlq"
    CLAIM_IDLE_MS = 60_000  # a job unacked for 60s is assumed orphaned by a crashed worker

    def __init__(self, redis_client, consumer_name: str | None = None) -> None:
        self._r = redis_client
        self._consumer = consumer_name or f"{socket.gethostname()}-{id(self)}"
        try:
            self._r.xgroup_create(self.STREAM, self.GROUP, id="0", mkstream=True)
        except Exception as exc:  # BUSYGROUP: already exists
            if "BUSYGROUP" not in str(exc):
                raise

    @staticmethod
    def _encode(job: Job) -> str:
        d = asdict(job)
        d.pop("receipt", None)
        return json.dumps(d)

    def enqueue(self, job: Job, delay_seconds: float = 0) -> None:
        if delay_seconds > 0:
            self._r.zadd(self.DELAYED, {self._encode(job): time.time() + delay_seconds})
        else:
            self._r.xadd(self.STREAM, {"job": self._encode(job)})

    def _promote_due(self) -> None:
        for raw in self._r.zrangebyscore(self.DELAYED, 0, time.time(), start=0, num=100):
            if self._r.zrem(self.DELAYED, raw):  # only one worker wins the ZREM
                self._r.xadd(self.STREAM, {"job": raw})

    def dequeue(self, timeout_seconds: float = 1.0) -> Job | None:
        self._promote_due()
        _, claimed, *_ = self._r.xautoclaim(
            self.STREAM, self.GROUP, self._consumer, min_idle_time=self.CLAIM_IDLE_MS, count=1
        )
        entries = claimed
        if not entries:
            resp = self._r.xreadgroup(self.GROUP, self._consumer, {self.STREAM: ">"}, count=1,
                                      block=int(timeout_seconds * 1000))
            entries = resp[0][1] if resp else []
        if not entries:
            return None
        msg_id, fields = entries[0]
        raw = fields.get(b"job") or fields.get("job")
        job = Job(**json.loads(raw))
        job.receipt = msg_id.decode() if isinstance(msg_id, bytes) else msg_id
        return job

    def ack(self, job: Job) -> None:
        if job.receipt:
            self._r.xack(self.STREAM, self.GROUP, job.receipt)
            self._r.xdel(self.STREAM, job.receipt)

    def dead_letter(self, job: Job) -> None:
        self._r.xadd(self.DLQ, {"job": self._encode(job)}, maxlen=10_000)

    def dead_letters(self, limit: int = 100) -> list[Job]:
        out = []
        for _, fields in self._r.xrevrange(self.DLQ, count=limit):
            out.append(Job(**json.loads(fields.get(b"job") or fields.get("job"))))
        return out

    def depth(self) -> int:
        return int(self._r.xlen(self.STREAM)) + int(self._r.zcard(self.DELAYED))
