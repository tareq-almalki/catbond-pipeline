"""Rate-limited, caching EDGAR HTTP client. Every request to SEC goes through here.

* User-Agent from ``SEC_USER_AGENT`` (fail fast when missing).
* Token bucket at 5 requests/second (SEC's ceiling is 10).
* Retries with exponential backoff on 429, 5xx and connection errors; a ``Retry-After`` header on
  429/503 lengthens the wait (capped at ``RETRY_AFTER_MAX_S``).
* Accession content is cached forever under ``data/cache/filings/<accession>/``; it never changes once
  filed, so a cached accession is never downloaded again. Company indexes (which grow) are cached with
  a maximum age.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Protocol

import requests

from catbond import config

log = logging.getLogger(__name__)

RETRY_STATUS = {429, 500, 502, 503, 504}
RETRY_AFTER_STATUS = {429, 503}
RETRY_AFTER_MAX_S = 120.0


def retry_after_seconds(headers, now: datetime | None = None) -> float | None:
    """Seconds asked for by a ``Retry-After`` header (delta-seconds or an HTTP date), capped."""
    value = (headers or {}).get("Retry-After")
    if value is None:
        return None
    value = str(value).strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError):
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=UTC)
        seconds = (when - (now or datetime.now(UTC))).total_seconds()
    return min(max(seconds, 0.0), RETRY_AFTER_MAX_S)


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
            wait = None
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
                if resp.status_code in RETRY_AFTER_STATUS:
                    wait = retry_after_seconds(getattr(resp, "headers", None))
            if attempt < self.max_retries:
                delay = max(self.backoff_base * (2**attempt), wait or 0.0)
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

    # ---- large files ---------------------------------------------------------------------------
    def download_file(self, url: str, path: Path, chunk_size: int = 1 << 20) -> bool:
        """Stream ``url`` into ``path`` (large files such as the quarterly N-PORT data set zips).

        Returns ``False`` without any request when ``path`` already exists: a downloaded file is kept
        forever. Bytes go to ``<path>.part`` first. After a dropped connection the next attempt resumes
        that file with an HTTP ``Range`` request guarded by ``If-Range`` (the ETag, else Last-Modified,
        of the response that started it, kept in ``<path>.part.json``): if the file changed on the server
        meanwhile, the server sends it whole and the download starts over. A partial file with no
        validator, or a server that ignores the range, also starts over. The file is renamed into place
        only once its size matches what the server announced.
        """
        if path.is_file():
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_name(path.name + ".part")
        validator_file = path.with_name(path.name + ".part.json")
        last_error = ""
        for attempt in range(self.max_retries + 1):
            validator = _read_validator(validator_file) if part.is_file() else None
            have = part.stat().st_size if part.is_file() and validator else 0
            headers = {"User-Agent": self.user_agent, "Accept-Encoding": "identity"}
            if have:
                headers["Range"] = f"bytes={have}-"
                headers["If-Range"] = validator
            self.bucket.acquire()
            self.requests_made += 1
            wait = None
            try:
                resp = self.session.get(url, headers=headers, timeout=60, stream=True)
                try:
                    if resp.status_code == 200:  # whole file from byte 0: remember what it is
                        _write_validator(validator_file, resp.headers)
                    last_error = self._write_stream(resp, part, have, chunk_size)
                    if last_error and resp.status_code in RETRY_AFTER_STATUS:
                        wait = retry_after_seconds(resp.headers)
                finally:
                    close = getattr(resp, "close", None)
                    if close:
                        close()
            except requests.RequestException as exc:  # includes a connection dropped mid-stream
                last_error = f"{type(exc).__name__}: {exc}"
            if not last_error:
                part.replace(path)
                validator_file.unlink(missing_ok=True)
                return True
            if attempt < self.max_retries:
                delay = max(self.backoff_base * (2**attempt), wait or 0.0)
                log.warning("Download %s on %s; retry %d in %.1fs", last_error, url, attempt + 1, delay)
                self._sleep(delay)
        raise EdgarError(f"Giving up after {self.max_retries + 1} attempts ({last_error}): {url}")

    @staticmethod
    def _write_stream(resp, part: Path, have: int, chunk_size: int) -> str:
        """Append one response to ``part``; return "" when the file is complete, else the problem."""
        status = resp.status_code
        if status == 404:
            raise EdgarError(f"404 Not Found: {getattr(resp, 'url', '')}")
        if status == 416:  # range not satisfiable: the partial file is unusable, start over
            part.unlink(missing_ok=True)
            return "HTTP 416"
        if status not in (200, 206):
            if status not in RETRY_STATUS:
                raise EdgarError(f"HTTP {status}")
            return f"HTTP {status}"
        if status == 200:
            have = 0  # the server sent the whole file
        expected = _announced_size(resp.headers, have)
        with part.open("ab" if have else "wb") as fh:
            for chunk in resp.iter_content(chunk_size):
                fh.write(chunk)
        size = part.stat().st_size
        if expected is not None and size != expected:
            return f"incomplete ({size:,} of {expected:,} bytes)"
        return ""


def _read_validator(path: Path) -> str | None:
    """The ``If-Range`` value saved for a partial download, if any."""
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("if_range") or None
    except (OSError, ValueError):
        return None


def _write_validator(path: Path, headers) -> None:
    """Save a strong ETag (weak ones are not allowed in ``If-Range``), else Last-Modified."""
    etag = (headers or {}).get("ETag")
    value = etag if etag and not etag.startswith("W/") else (headers or {}).get("Last-Modified")
    if value:
        path.write_text(json.dumps({"if_range": value}), encoding="utf-8")
    else:
        path.unlink(missing_ok=True)


def _announced_size(headers: dict, offset: int) -> int | None:
    """Total file size from ``Content-Range`` (``bytes a-b/total``) or ``offset + Content-Length``."""
    content_range = headers.get("Content-Range", "")
    if "/" in content_range and not content_range.endswith("/*"):
        return int(content_range.rsplit("/", 1)[1])
    length = headers.get("Content-Length")
    return offset + int(length) if length is not None else None
