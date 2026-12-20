"""Lightweight in-memory sliding-window rate limits per client IP and per call session with TTL pruning."""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request


class InMemoryRateLimiter:
    """Thread-safe per-IP and per-session rate limiter with periodic stale-key eviction."""

    def __init__(
        self,
        max_per_ip_per_min: int = 120,
        max_turns_per_session: int = 40,
        session_ttl_seconds: float = 7200.0,
        prune_interval_seconds: float = 60.0,
    ) -> None:
        self.max_per_ip_per_min = max_per_ip_per_min
        self.max_turns_per_session = max_turns_per_session
        self.session_ttl_seconds = session_ttl_seconds
        self.prune_interval_seconds = prune_interval_seconds
        self._ip_hits: dict[str, deque[float]] = defaultdict(deque)
        self._session_turns: dict[str, int] = defaultdict(int)
        self._session_last_seen: dict[str, float] = {}
        self._last_prune: float = time.monotonic()
        self._lock = threading.Lock()

    def _prune_locked(self, now: float) -> None:
        cutoff = now - 60.0
        for ip_key in list(self._ip_hits.keys()):
            q = self._ip_hits[ip_key]
            while q and q[0] < cutoff:
                q.popleft()
            if not q:
                self._ip_hits.pop(ip_key, None)

        sess_cutoff = now - self.session_ttl_seconds
        for cid in list(self._session_last_seen.keys()):
            if self._session_last_seen[cid] < sess_cutoff:
                self._session_last_seen.pop(cid, None)
                self._session_turns.pop(cid, None)
        self._last_prune = now

    def prune_stale(self, now: float | None = None) -> None:
        """Explicitly evict expired IP buckets and stale session turn counters."""
        t = now if now is not None else time.monotonic()
        with self._lock:
            self._prune_locked(t)

    def release_session(self, call_id: str) -> None:
        """Clean up session counter immediately when a call ends."""
        with self._lock:
            self._session_turns.pop(call_id, None)
            self._session_last_seen.pop(call_id, None)

    def check_ip(self, request: Request) -> None:
        forwarded = request.headers.get("x-forwarded-for")
        ip = forwarded.split(",")[0].strip() if forwarded else (request.client.host if request.client else "unknown")
        now = time.monotonic()
        cutoff = now - 60.0

        with self._lock:
            if now - self._last_prune >= self.prune_interval_seconds:
                self._prune_locked(now)
            q = self._ip_hits[ip]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.max_per_ip_per_min:
                raise HTTPException(
                    status_code=429,
                    detail="Too many requests from this IP. Please slow down.",
                )
            q.append(now)

    def check_and_increment_session_turn(self, call_id: str) -> None:
        now = time.monotonic()
        with self._lock:
            if now - self._last_prune >= self.prune_interval_seconds:
                self._prune_locked(now)
            self._session_last_seen[call_id] = now
            count = self._session_turns[call_id]
            if count >= self.max_turns_per_session:
                raise HTTPException(
                    status_code=429,
                    detail="Maximum turns reached for this call session. Please escalate or start a new call.",
                )
            self._session_turns[call_id] = count + 1
