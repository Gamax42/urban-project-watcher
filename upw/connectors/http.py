"""Polite HTTP fetching: crawl delay, conditional requests and retries (spec §4.1)."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

from upw import __version__, progress
from upw.connectors.base import FetchedPage
from upw.db import utcnow

log = logging.getLogger(__name__)

# Product token matched against robots.txt "User-agent:" lines.
BOT_NAME = "UrbanProjectWatcher"
# Standard bot format: honest about being a bot, no personal or contact information.
USER_AGENT = f"Mozilla/5.0 (compatible; {BOT_NAME}/{__version__})"
RETRY_DELAYS = (10.0, 30.0, 90.0)

# Last request time per host, shared across runs so the crawl delay holds between runs too.
_last_request: dict[str, float] = {}
_host_lock = threading.Lock()
_robots_cache: dict[str, tuple[float, float | None]] = {}
ROBOTS_TTL = 24 * 3600

CacheLookup = Callable[[str], "tuple[str | None, str | None, str] | None"]


class FetchError(Exception):
    pass


def robots_crawl_delay(client: httpx.Client, url: str, default: float) -> float:
    """Crawl-delay from robots.txt (cached for a day), falling back to the connector default."""
    parts = urlsplit(url)
    host = parts.netloc
    cached = _robots_cache.get(host)
    if cached and time.time() - cached[0] < ROBOTS_TTL:
        return cached[1] if cached[1] is not None else default
    delay: float | None = None
    try:
        log.info("GET %s://%s/robots.txt (the site's rules for robots, read once a day)", parts.scheme, host)
        resp = client.get(f"{parts.scheme}://{host}/robots.txt", follow_redirects=True, timeout=20)
        if resp.status_code == 200:
            parser = RobotFileParser()
            parser.parse(resp.text.splitlines())
            parser.modified()  # crawl_delay() returns None unless the parser is marked as read
            value = parser.crawl_delay(BOT_NAME) or parser.crawl_delay("*")
            delay = float(value) if value is not None else None
    except Exception as exc:  # robots.txt is best effort
        log.debug("robots.txt unavailable for %s: %s", host, exc)
    _robots_cache[host] = (time.time(), delay)
    return delay if delay is not None else default


class PoliteFetcher:
    def __init__(
        self,
        crawl_delay: float,
        cache_lookup: CacheLookup | None = None,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        retry_delays: tuple[float, ...] = RETRY_DELAYS,
        use_robots: bool = True,
    ) -> None:
        self.client = client or httpx.Client(
            headers={"User-Agent": USER_AGENT, "Accept-Language": "fr-BE,fr;q=0.9"},
            timeout=httpx.Timeout(30.0),
            follow_redirects=True,
        )
        self.default_delay = crawl_delay
        self.cache_lookup = cache_lookup
        self.sleep = sleep
        self.retry_delays = retry_delays
        self.use_robots = use_robots
        self._delay_by_host: dict[str, float] = {}

    def _crawl_delay(self, url: str) -> float:
        host = urlsplit(url).netloc
        if host not in self._delay_by_host:
            self._delay_by_host[host] = (
                robots_crawl_delay(self.client, url, self.default_delay) if self.use_robots else self.default_delay
            )
        return self._delay_by_host[host]

    def _wait_turn(self, url: str) -> None:
        host = urlsplit(url).netloc
        delay = self._crawl_delay(url)
        with _host_lock:
            last = _last_request.get(host)
            wait = 0.0 if last is None else last + delay - time.monotonic()
        if wait > 0:
            log.info("Waiting %.0f s before the next request (crawl delay asked by the site)", wait)
            progress.current().waiting(wait)
            self.sleep(wait)
        with _host_lock:
            _last_request[host] = time.monotonic()

    def get(self, url: str) -> FetchedPage:
        cached = self.cache_lookup(url) if self.cache_lookup else None
        headers: dict[str, str] = {}
        if cached:
            etag, last_modified, _ = cached
            if etag:
                headers["If-None-Match"] = etag
            if last_modified:
                headers["If-Modified-Since"] = last_modified

        last_exc: Exception | None = None
        for attempt in range(len(self.retry_delays) + 1):
            self._wait_turn(url)
            log.info("GET %s", url)
            try:
                resp = self.client.get(url, headers=headers)
            except httpx.HTTPError as exc:
                last_exc = exc
                log.warning("GET %s failed (attempt %d): %s", url, attempt + 1, exc)
            else:
                if resp.status_code == 304 and cached:
                    log.info("Not modified since the last run (HTTP 304)")
                    return FetchedPage(
                        url=url, status=304, body=cached[2], fetched_at=utcnow(),
                        etag=cached[0], last_modified=cached[1], not_modified=True,
                    )
                if resp.status_code == 200:
                    return FetchedPage(
                        url=url, status=200, body=resp.text, fetched_at=utcnow(),
                        etag=resp.headers.get("ETag"), last_modified=resp.headers.get("Last-Modified"),
                    )
                last_exc = FetchError(f"HTTP {resp.status_code} for {url}")
                log.warning("GET %s returned HTTP %d (attempt %d)", url, resp.status_code, attempt + 1)
                if 400 <= resp.status_code < 500 and resp.status_code != 429:
                    break  # client errors are not retried
            if attempt < len(self.retry_delays):
                self.sleep(self.retry_delays[attempt])
        raise FetchError(str(last_exc))
