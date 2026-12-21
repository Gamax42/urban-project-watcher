"""Polite fetching (spec §4.1): User-Agent, robots.txt crawl delay, conditional requests, retries.

The site is replaced by an ``httpx.MockTransport``; waits are recorded instead of slept.
"""

from __future__ import annotations

import httpx
import pytest

from upw.connectors import http
from upw.connectors.http import BOT_NAME, USER_AGENT, FetchError, PoliteFetcher

URL = "https://site.test/annonces"


@pytest.fixture(autouse=True)
def fresh_host_state(monkeypatch):
    """The crawl delay and the robots.txt cache are shared per host across runs: isolate tests."""
    monkeypatch.setattr(http, "_last_request", {})
    monkeypatch.setattr(http, "_robots_cache", {})


class Site:
    """A fake site: robots.txt plus scripted responses for the page, and a log of requests."""

    def __init__(self, *responses: httpx.Response | Exception, robots: str | None = None) -> None:
        self.responses = list(responses)
        self.robots = robots
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text=self.robots) if self.robots is not None else httpx.Response(404)
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        return item

    def page_requests(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path != "/robots.txt"]


def fetcher(site: Site, delay: float = 60.0, **kw) -> tuple[PoliteFetcher, list[float]]:
    slept: list[float] = []
    client = httpx.Client(transport=httpx.MockTransport(site))
    return PoliteFetcher(delay, client=client, sleep=slept.append, **kw), slept


def test_user_agent_is_explicit_and_anonymous():
    client = PoliteFetcher(60.0).client
    assert client.headers["User-Agent"] == USER_AGENT
    assert BOT_NAME in USER_AGENT and "compatible" in USER_AGENT and "@" not in USER_AGENT


def test_robots_crawl_delay_spaces_requests_to_the_same_host():
    site = Site(httpx.Response(200, text="page"),
                robots=f"User-agent: {BOT_NAME}\nCrawl-delay: 7\n\nUser-agent: *\nCrawl-delay: 3\n")
    f, slept = fetcher(site)
    f.get(URL)
    assert slept == []  # first request: nothing to wait for
    f.get(URL)
    assert len(slept) == 1 and 6.5 < slept[0] <= 7  # the delay for our bot, not the generic one


def test_generic_crawl_delay_and_default_when_robots_is_missing():
    f, slept = fetcher(Site(httpx.Response(200, text="page"), robots="User-agent: *\nCrawl-delay: 3\n"))
    f.get(URL)
    f.get(URL)
    assert 2.5 < slept[0] <= 3

    http._last_request.clear()
    http._robots_cache.clear()
    f, slept = fetcher(Site(httpx.Response(200, text="page")), delay=45.0)  # robots.txt answers 404
    f.get(URL)
    f.get(URL)
    assert 44.5 < slept[0] <= 45


def test_robots_is_read_once_and_the_delay_holds_across_runs():
    site = Site(httpx.Response(200, text="page"), robots="User-agent: *\nCrawl-delay: 5\n")
    first, _ = fetcher(site)
    first.get(URL)
    second, slept = fetcher(site)  # a later run, with a new fetcher
    second.get(URL)
    assert len([r for r in site.requests if r.url.path == "/robots.txt"]) == 1
    assert len(slept) == 1 and slept[0] > 4.5


def test_conditional_request_reuses_the_archived_body_on_304():
    site = Site(httpx.Response(304))
    f, _ = fetcher(site, cache_lookup=lambda url: ('"v1"', "Mon, 21 Dec 2026 08:00:00 GMT", "old body"))
    page = f.get(URL)
    sent = site.page_requests()[0].headers
    assert sent["If-None-Match"] == '"v1"' and sent["If-Modified-Since"] == "Mon, 21 Dec 2026 08:00:00 GMT"
    assert page.not_modified and page.status == 304 and page.body == "old body" and page.etag == '"v1"'


def test_validators_of_a_fresh_page_are_kept():
    site = Site(httpx.Response(200, text="new body", headers={"ETag": '"v2"', "Last-Modified": "Tue"}))
    f, _ = fetcher(site, cache_lookup=lambda url: None)
    page = f.get(URL)
    assert "If-None-Match" not in site.page_requests()[0].headers
    assert (page.status, page.body, page.etag, page.last_modified, page.not_modified) == (
        200, "new body", '"v2"', "Tue", False)


def test_server_errors_are_retried_with_increasing_delays():
    site = Site(httpx.Response(503), httpx.ConnectError("reset"), httpx.Response(200, text="ok"))
    f, slept = fetcher(site, delay=0.0, retry_delays=(10.0, 30.0, 90.0))
    assert f.get(URL).body == "ok"
    assert len(site.page_requests()) == 3
    assert [s for s in slept if s >= 10] == [10.0, 30.0]


def test_too_many_requests_is_retried_but_other_client_errors_are_not():
    f, _ = fetcher(Site(httpx.Response(429), httpx.Response(200, text="ok")), delay=0.0)
    assert f.get(URL).body == "ok"

    site = Site(httpx.Response(404))
    f, slept = fetcher(site, delay=0.0)
    with pytest.raises(FetchError, match="HTTP 404"):
        f.get(URL)
    assert len(site.page_requests()) == 1 and slept == []


def test_gives_up_after_the_last_retry():
    site = Site(httpx.ConnectError("down"))
    f, _ = fetcher(site, delay=0.0, retry_delays=(1.0, 2.0))
    with pytest.raises(FetchError, match="down"):
        f.get(URL)
    assert len(site.page_requests()) == 3
