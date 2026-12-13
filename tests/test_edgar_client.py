"""Offline tests for the EDGAR client: no network, fake session and clock."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

import pytest
import requests

from catbond import config
from catbond.edgar import client as client_mod
from catbond.edgar.client import EdgarClient, EdgarError, TokenBucket

UA = "Test Runner test@example.org"


@dataclass
class FakeResponse:
    status_code: int
    content: bytes = b""
    headers: dict = field(default_factory=dict)


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def get(self, url, headers, timeout):
        self.calls.append((url, headers))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_client(tmp_path, responses, **kw):
    sleeps: list[float] = []
    session = FakeSession(responses)
    client = EdgarClient(user_agent=UA, cache_dir=tmp_path, session=session, sleep=sleeps.append, **kw)
    return client, session, sleeps


def test_sends_user_agent(tmp_path):
    client, session, _ = make_client(tmp_path, [FakeResponse(200, b"ok")])
    assert client.fetch("https://data.sec.gov/x") == b"ok"
    assert session.calls[0][1]["User-Agent"] == UA


def test_retries_on_429_and_5xx_then_succeeds(tmp_path):
    client, session, sleeps = make_client(
        tmp_path, [FakeResponse(429), FakeResponse(503), FakeResponse(200, b"done")]
    )
    assert client.fetch("https://www.sec.gov/y") == b"done"
    assert len(session.calls) == 3
    backoffs = [s for s in sleeps if s >= 1.0]
    assert backoffs == [1.0, 2.0]


def test_retries_connection_errors(tmp_path):
    client, session, _ = make_client(tmp_path, [requests.ConnectionError("reset"), FakeResponse(200, b"ok")])
    assert client.fetch("https://www.sec.gov/z") == b"ok"
    assert len(session.calls) == 2


def test_gives_up_after_max_retries(tmp_path):
    client, _session, _ = make_client(tmp_path, [FakeResponse(500)] * 3, max_retries=2)
    with pytest.raises(EdgarError, match="Giving up after 3 attempts"):
        client.fetch("https://www.sec.gov/bad")


def test_404_and_403_do_not_retry(tmp_path):
    client, session, _ = make_client(tmp_path, [FakeResponse(404)])
    with pytest.raises(EdgarError, match="404"):
        client.fetch("https://www.sec.gov/missing")
    client, session, _ = make_client(tmp_path, [FakeResponse(403)])
    with pytest.raises(EdgarError, match="403"):
        client.fetch("https://www.sec.gov/forbidden")
    assert len(session.calls) == 1


def test_cached_accession_is_never_downloaded_again(tmp_path):
    client, session, _ = make_client(tmp_path, [FakeResponse(200, b"<xml/>")])
    first = client.get_accession_file("1581005", "0001234567-20-000001", "primary_doc.xml")
    second = client.get_accession_file("1581005", "0001234567-20-000001", "primary_doc.xml")
    assert first == second == b"<xml/>"
    assert len(session.calls) == 1
    url = session.calls[0][0]
    assert url == "https://www.sec.gov/Archives/edgar/data/1581005/000123456720000001/primary_doc.xml"
    assert client.has_cached("0001234567-20-000001", "primary_doc.xml")


def test_max_age_refreshes_index_files(tmp_path):
    client, session, _ = make_client(tmp_path, [FakeResponse(200, b"v1"), FakeResponse(200, b"v2")])
    path = tmp_path / "submissions" / "CIK.json"
    assert client.get_cached("https://data.sec.gov/s", path, max_age_s=3600) == b"v1"
    assert client.get_cached("https://data.sec.gov/s", path, max_age_s=3600) == b"v1"
    assert client.get_cached("https://data.sec.gov/s", path, max_age_s=0) == b"v2"
    assert len(session.calls) == 2


# ---- large-file downloads ----------------------------------------------------------------------
class FakeStream:
    """A streamed response: yields ``chunks``; an Exception in the list is raised mid-stream."""

    def __init__(self, status_code, chunks=(), headers=None):
        self.status_code = status_code
        self.chunks = list(chunks)
        self.headers = headers or {}
        self.closed = False

    def iter_content(self, chunk_size):
        for c in self.chunks:
            if isinstance(c, Exception):
                raise c
            yield c

    def close(self):
        self.closed = True


class FakeStreamSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls: list[dict] = []

    def get(self, url, headers, timeout, stream=False):
        self.calls.append(dict(headers))
        return self.responses.pop(0)


def stream_client(tmp_path, responses):
    session = FakeStreamSession(responses)
    client = EdgarClient(user_agent=UA, cache_dir=tmp_path, session=session, sleep=lambda s: None)
    return client, session


def test_download_streams_to_file_once(tmp_path):
    client, session = stream_client(tmp_path, [FakeStream(200, [b"abc", b"def"], {"Content-Length": "6"})])
    path = tmp_path / "bulk" / "2026q3_nport.zip"
    assert client.download_file("https://www.sec.gov/z.zip", path) is True
    assert path.read_bytes() == b"abcdef"
    assert not path.with_name(path.name + ".part").exists()
    assert client.download_file("https://www.sec.gov/z.zip", path) is False  # cached: no request
    assert len(session.calls) == 1
    assert session.calls[0]["User-Agent"] == UA and session.calls[0]["Accept-Encoding"] == "identity"


def test_download_resumes_after_a_dropped_connection(tmp_path):
    client, session = stream_client(
        tmp_path,
        [
            FakeStream(
                200, [b"abcd", requests.ConnectionError("reset")], {"Content-Length": "10", "ETag": '"v1"'}
            ),
            FakeStream(206, [b"efghij"], {"Content-Range": "bytes 4-9/10", "Content-Length": "6"}),
        ],
    )
    path = tmp_path / "f.zip"
    assert client.download_file("https://www.sec.gov/f.zip", path)
    assert path.read_bytes() == b"abcdefghij"
    assert "Range" not in session.calls[0] and session.calls[1]["Range"] == "bytes=4-"
    assert session.calls[1]["If-Range"] == '"v1"'
    assert not path.with_name("f.zip.part.json").exists()  # validator removed once complete


def test_download_restarts_when_the_file_changed(tmp_path):
    # The server answers If-Range with the whole (new) file: the old partial bytes are discarded.
    client, session = stream_client(
        tmp_path,
        [
            FakeStream(
                200, [b"old", requests.ConnectionError("reset")], {"Content-Length": "6", "ETag": '"a"'}
            ),
            FakeStream(200, [b"NEWNEW"], {"Content-Length": "6", "ETag": '"b"'}),
        ],
    )
    path = tmp_path / "f.zip"
    assert client.download_file("https://www.sec.gov/f.zip", path)
    assert path.read_bytes() == b"NEWNEW"
    assert session.calls[1]["If-Range"] == '"a"' and session.calls[1]["Range"] == "bytes=3-"


def test_download_if_range_uses_last_modified_without_a_strong_etag(tmp_path):
    lm = "Wed, 09 Dec 2026 10:00:00 GMT"
    client, session = stream_client(
        tmp_path,
        [
            FakeStream(
                200,
                [b"ab", requests.ConnectionError("reset")],
                {"Content-Length": "4", "ETag": 'W/"weak"', "Last-Modified": lm},
            ),
            FakeStream(206, [b"cd"], {"Content-Range": "bytes 2-3/4"}),
        ],
    )
    path = tmp_path / "f.zip"
    assert client.download_file("https://www.sec.gov/f.zip", path)
    assert path.read_bytes() == b"abcd" and session.calls[1]["If-Range"] == lm


def test_download_without_a_validator_starts_over(tmp_path):
    # A partial file whose origin cannot be checked is not resumed.
    path = tmp_path / "f.zip"
    path.with_name("f.zip.part").write_bytes(b"xyz")
    client, session = stream_client(tmp_path, [FakeStream(200, [b"abcdef"], {"Content-Length": "6"})])
    assert client.download_file("https://www.sec.gov/f.zip", path)
    assert path.read_bytes() == b"abcdef"
    assert "Range" not in session.calls[0] and "If-Range" not in session.calls[0]


def test_download_starts_over_when_range_is_ignored(tmp_path):
    path = tmp_path / "f.zip"
    path.with_name("f.zip.part").write_bytes(b"xyz")
    path.with_name("f.zip.part.json").write_text('{"if_range": "\\"v1\\""}', encoding="utf-8")
    client, session = stream_client(tmp_path, [FakeStream(200, [b"abcdef"], {"Content-Length": "6"})])
    assert client.download_file("https://www.sec.gov/f.zip", path)
    assert path.read_bytes() == b"abcdef"
    assert session.calls[0]["Range"] == "bytes=3-" and session.calls[0]["If-Range"] == '"v1"'


def test_download_retries_a_short_body(tmp_path):
    client, _session = stream_client(
        tmp_path,
        [
            FakeStream(200, [b"abcde"], {"Content-Length": "10", "ETag": '"v1"'}),
            FakeStream(206, [b"fghij"], {"Content-Range": "bytes 5-9/10"}),
        ],
    )
    path = tmp_path / "f.zip"
    assert client.download_file("https://www.sec.gov/f.zip", path)
    assert path.read_bytes() == b"abcdefghij"


def test_download_404_does_not_retry(tmp_path):
    client, session = stream_client(tmp_path, [FakeStream(404)])
    with pytest.raises(EdgarError, match="404"):
        client.download_file("https://www.sec.gov/missing.zip", tmp_path / "m.zip")
    assert len(session.calls) == 1


def test_fetch_honors_retry_after(tmp_path):
    client, _session, sleeps = make_client(
        tmp_path,
        [
            FakeResponse(429, headers={"Retry-After": "7"}),
            FakeResponse(503, headers={"Retry-After": "100000"}),
            FakeResponse(503, headers={"Retry-After": "soon"}),
            FakeResponse(200, b"ok"),
        ],
    )
    assert client.fetch("https://www.sec.gov/busy") == b"ok"
    backoffs = [s for s in sleeps if s >= 1.0]
    # 7 s as asked (above the 1 s backoff); a huge value is capped; an unreadable one falls back to 4 s.
    assert backoffs == [7.0, client_mod.RETRY_AFTER_MAX_S, 4.0]


def test_retry_after_http_date():
    now = datetime(2026, 12, 9, 10, 0, 0, tzinfo=UTC)
    headers = {"Retry-After": "Wed, 09 Dec 2026 10:00:30 GMT"}
    assert client_mod.retry_after_seconds(headers, now=now) == 30.0
    assert client_mod.retry_after_seconds({}, now=now) is None


def test_download_honors_retry_after(tmp_path):
    sleeps: list[float] = []
    session = FakeStreamSession(
        [FakeStream(503, headers={"Retry-After": "12"}), FakeStream(200, [b"ab"], {"Content-Length": "2"})]
    )
    client = EdgarClient(user_agent=UA, cache_dir=tmp_path, session=session, sleep=sleeps.append)
    assert client.download_file("https://www.sec.gov/f.zip", tmp_path / "f.zip")
    assert [s for s in sleeps if s >= 1.0] == [12.0]
    assert len(session.calls) == 2  # each attempt still goes through the rate limiter


def test_token_bucket_limits_rate():
    now = [0.0]
    slept: list[float] = []

    def sleep(s):
        slept.append(s)
        now[0] += s

    bucket = TokenBucket(rate=5, clock=lambda: now[0], sleep=sleep)
    for _ in range(15):
        bucket.acquire()
    # 5 burst tokens, then 10 more at 5/s -> about 2 seconds of waiting.
    assert now[0] == pytest.approx(2.0, abs=1e-6)


def test_missing_user_agent_fails_fast(monkeypatch, tmp_path):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    monkeypatch.setattr(config, "_read_windows_user_env", lambda name: None)
    with pytest.raises(config.ConfigError, match="SEC_USER_AGENT is not set"):
        config.sec_user_agent()


def test_user_agent_requires_email(monkeypatch):
    monkeypatch.setenv("SEC_USER_AGENT", "No Email Here")
    with pytest.raises(config.ConfigError, match="email"):
        config.sec_user_agent()


def test_dotenv_is_read(monkeypatch, tmp_path):
    monkeypatch.delenv("SEC_USER_AGENT", raising=False)
    monkeypatch.setattr(config, "ROOT", tmp_path)
    (tmp_path / ".env").write_text('# comment\nSEC_USER_AGENT="A B a@b.org"\n', encoding="utf-8")
    assert config.sec_user_agent() == "A B a@b.org"
