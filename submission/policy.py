"""Gateway reliability policy — THIS is the file you edit (Parts B and C).

The frozen gateway (vlab/gateway.py) imports this module and calls the hooks
below on every request. The starter version runs, but it is naive on purpose:
no retry, no circuit breaker, no per-tenant limit, no load shedding. Measure
it first (`make baseline`, `make chaos`), then improve one hook at a time and
measure again. Keep every change you can justify with a number.

Rules: standard library only; do not import from vlab/; keep hook signatures.
"""
from __future__ import annotations

import random
import threading
import time

# --------------------------------------------------------------------------
# Tunables. The lab reads these; justify each value in REPORT.md.
# --------------------------------------------------------------------------
CONFIG = {
    "primary_model": "main-large",
    "fallback_model": "fallback-small",          # e.g. "fallback-small"; None = no fallback
    "max_attempts": 3,               # total tries per model (1 = no retry)
    "request_timeout_s": 10.0,       # per provider call
    "max_inflight": 12,              # gateway concurrency cap (C)
    "tenant_rate_per_s": 9.5,        # token-bucket refill per tenant, requests/s (C)
    "tenant_burst": 12,              # token-bucket capacity per tenant (C)
    "breaker_failure_threshold": 3,  # consecutive failures that open the breaker (B)
    "breaker_reset_s": 5.0,          # how long the breaker stays open (B)
}


# --------------------------------------------------------------------------
# B1 · Retry with backoff
# --------------------------------------------------------------------------
def backoff_delay(attempt: int, retry_after_s: float | None, rng: random.Random) -> float:
    """Seconds to wait before retry number `attempt` (1 = first retry).

    Honour `retry-after` (capped at 1.5 s) plus small jitter on 429s; otherwise
    use AWS exponential backoff with full jitter (base=0.05s, cap=0.4s).
    """
    if retry_after_s is not None:
        return min(float(retry_after_s), 1.5) + rng.uniform(0.0, 0.05)
    base = 0.05
    cap = 0.4
    upper = min(cap, base * (2 ** (attempt - 1)))
    return rng.uniform(0.0, upper)


def is_retryable(status: int) -> bool:
    """Which provider statuses are worth retrying? Transient 429 and 5xx errors."""
    return status in {429, 500, 502, 503, 504}


# --------------------------------------------------------------------------
# B2 · Circuit breaker (one instance per model)
# --------------------------------------------------------------------------
class CircuitBreaker:
    """Thread-safe circuit breaker: closed -> open -> half_open (1 probe)."""

    def __init__(self, failure_threshold: int, reset_s: float):
        self.failure_threshold = failure_threshold
        self.reset_s = reset_s
        self.state = "closed"
        self.failures = 0
        self.open_until = 0.0
        self.half_open_in_flight = False
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            if self.state == "closed":
                return True
            if self.state == "open":
                if now() >= self.open_until:
                    self.state = "half_open"
                    self.half_open_in_flight = True
                    return True
                return False
            if self.state == "half_open":
                if not self.half_open_in_flight:
                    self.half_open_in_flight = True
                    return True
                return False
            return False

    def record(self, success: bool) -> None:
        with self.lock:
            if success:
                self.failures = 0
                self.state = "closed"
                self.half_open_in_flight = False
            elif self.state == "half_open":
                self.state = "open"
                self.open_until = now() + self.reset_s
                self.half_open_in_flight = False
            else:
                self.failures += 1
                if self.failures >= self.failure_threshold:
                    self.state = "open"
                    self.open_until = now() + self.reset_s
                    self.half_open_in_flight = False


# --------------------------------------------------------------------------
# C1 · Per-tenant token bucket
# --------------------------------------------------------------------------
class TokenBucket:
    """Thread-safe per-tenant token bucket rate limiter."""

    def __init__(self, rate_per_s: float, burst: int):
        self.rate_per_s = float(rate_per_s)
        self.burst = int(burst)
        self.tokens = float(burst)
        self.ts = now()
        self.lock = threading.Lock()

    def allow(self) -> bool:
        with self.lock:
            t = now()
            self.tokens = min(float(self.burst), self.tokens + (t - self.ts) * self.rate_per_s)
            self.ts = t
            if self.tokens >= 1.0:
                self.tokens -= 1.0
                return True
            return False


# --------------------------------------------------------------------------
# C2 · Admission control / load shedding
# --------------------------------------------------------------------------
def should_shed(inflight: int, recent_p95_ttft_ms: float | None) -> bool:
    """Fail fast with 503 when concurrency or tail TTFT approaches SLO saturation."""
    if inflight >= int(CONFIG["max_inflight"]):
        return True
    if recent_p95_ttft_ms is not None and recent_p95_ttft_ms > 720.0 and inflight >= 6:
        return True
    return False


def now() -> float:
    return time.monotonic()
