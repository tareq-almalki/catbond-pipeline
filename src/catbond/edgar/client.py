"""Rate-limited, caching EDGAR HTTP client. Every request to SEC goes through here.

* User-Agent from ``SEC_USER_AGENT`` (fail fast when missing).
* Token bucket at 5 requests/second (SEC's ceiling is 10).
* Retries with exponential backoff on 429, 5xx and connection errors.
* Accession content is cached forever under ``data/cache/filings/<accession>/``; it never changes once
  filed, so a cached accession is never downloaded again. Company indexes (which grow) are cached with
  a maximum age.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import requests

from catbond import config

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}


class HttpResponse(Protocol):
    status_code: int
    content: bytes
    headers: dict


class HttpSession(Protocol):
    def get(self, url: str, headers: dict, timeout: float) -> HttpResponse: ...


class EdgarError(RuntimeError):
    """EDGAR could not be reached or refused the request after retries."""


class TokenBucket:
    """Classic token bucket: ``rate`` tokens per second, burst up to ``capacity``."""

    def __init__(
        self,
        rate: float,
        capacity: float | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.rate = rate
        self.capacity = capacity if capacity is not None else rate
        self._tokens = self.capacity
        self._clock = clock
        self._sleep = sleep
        self._last = clock()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        with self._lock:
            while True:
                now = self._clock()
                self._tokens = min(self.capacity, self._tokens + (now - self._last) * self.rate)
                self._last = now
                # Tolerance: elapsed * rate can land a hair under 1.0 (e.g. 0.9999999999999998), and a
                # 1e-17 s sleep would not advance a float clock, so the loop would never exit.
                if self._tokens >= 1 - 1e-9:
                    self._tokens = max(0.0, self._tokens - 1)
                    return
                self._sleep(max((1 - self._tokens) / self.rate, 1e-3))


class EdgarClient:
    def __init__(
        self,
        user_agent: str | None = None,
        cache_dir: Path | None = None,
        rate_per_sec: float = 5.0,
        max_retries: int = 5,
        backoff_base: float = 1.0,
        session: HttpSession | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.user_agent = user_agent or config.sec_user_agent()
        self.cache_dir = Path(cache_dir or config.CACHE_DIR)
        self.bucket = TokenBucket(rate_per_sec, sleep=sleep)
        self.max_retries = max_retries
        self.backoff_base = backoff_base
        self.session = session or requests.Session()
        self._sleep = sleep
        self.requests_made = 0

    # ---- network -------------------------------------------------------------------------------
    def fetch(self, url: str) -> bytes:
        """GET ``url`` with rate limiting and retries. Raises ``EdgarError`` on final failure."""
        headers = {"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"}
        last_error = ""
        for attempt in range(self.max_retries + 1):
            self.bucket.acquire()
            self.requests_made += 1
            try:
                resp = self.session.get(url, headers=headers, timeout=60)
            except requests.RequestException as exc:  # connection reset, timeout, DNS
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code == 200:
                    return resp.content
                if resp.status_code == 404:
                    raise EdgarError(f"404 Not Found: {url}")
                last_error = f"HTTP {resp.status_code}"
                if resp.status_code not in RETRY_STATUS:
                    raise EdgarError(f"{last_error}: {url}")
            if attempt < self.max_retries:
                delay = self.backoff_base * (2**attempt)
                log.warning("EDGAR %s on %s; retry %d in %.1fs", last_error, url, attempt + 1, delay)
                self._sleep(delay)
        raise EdgarError(f"Giving up after {self.max_retries + 1} attempts ({last_error}): {url}")

    # ---- cache ---------------------------------------------------------------------------------
    def accession_dir(self, accession: str) -> Path:
        return self.cache_dir / "filings" / accession

    def get_cached(self, url: str, path: Path, max_age_s: float | None = None) -> bytes:
        """Return the cached bytes at ``path`` or download ``url`` into it.

        ``max_age_s=None`` means the file never expires (accession content).
        """
        if path.is_file():
            fresh = max_age_s is None or (time.time() - path.stat().st_mtime) < max_age_s
            if fresh:
                return path.read_bytes()
        data = self.fetch(url)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".part")
        tmp.write_bytes(data)
        tmp.replace(path)
        return data

    def get_accession_file(self, cik: str, accession: str, filename: str) -> bytes:
        """A document inside a filing folder, cached by accession (never re-downloaded)."""
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/{filename}"
        return self.get_cached(url, self.accession_dir(accession) / filename)

    def has_cached(self, accession: str, filename: str) -> bool:
        return (self.accession_dir(accession) / filename).is_file()
