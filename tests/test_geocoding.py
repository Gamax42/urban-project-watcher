"""Geocoding queries, retries and the Nominatim rate limit (spec §5)."""

from __future__ import annotations

import time

import httpx
from sqlalchemy import select

from upw.connectors.liege import LiegeConnector
from upw.db import session_scope
from upw.geocoding import MAX_ATTEMPTS, Nominatim, geocode_pending, geocode_subaddress
from upw.models import Announcement, AnnouncementAddress, Municipality

BBOX = LiegeConnector.bbox
INSIDE = {"lat": "50.64", "lon": "5.57", "address": {"house_number": "10", "postcode": "4020"}}
OUTSIDE = {"lat": "50.85", "lon": "4.35", "display_name": "Rue de Brumeval, Bruxelles", "address": {}}


class ScriptedGeocoder:
    """Answers each search with the next scripted result list, and records the queries."""

    def __init__(self, *answers: list[dict]) -> None:
        self.answers = list(answers)
        self.calls: list[dict] = []

    def search(self, params: dict, use_cache: bool = True) -> list[dict]:
        self.calls.append(params)
        return self.answers.pop(0) if self.answers else []


def test_queries_get_looser_until_a_point_inside_the_territory():
    geo = ScriptedGeocoder([], [OUTSIDE], [INSIDE])
    point, outside = geocode_subaddress(geo, "rue de Brumeval", "10", "4020", "Jupille", "Liège", BBOX)
    assert outside is None and (point.lat, point.lon, point.precision) == (50.64, 5.57, "house")
    assert [c.get("street") for c in geo.calls] == ["10 rue de Brumeval", "10 rue de Brumeval",
                                                    "rue de Brumeval"]
    assert geo.calls[0]["postalcode"] == "4020" and geo.calls[0]["city"] == "Jupille"
    assert all(c["bounded"] == 1 for c in geo.calls)


def test_a_point_found_only_outside_the_territory_is_reported():
    geo = ScriptedGeocoder([], [], [], [OUTSIDE])
    point, outside = geocode_subaddress(geo, "rue de Brumeval", "10", None, None, "Liège", BBOX)
    assert point is None and outside["label"] == "Rue de Brumeval, Bruxelles"
    assert len(geo.calls) == 4 and "bounded" not in geo.calls[-1]  # 3 bounded queries, then the check


def _address(status: str, attempts: int) -> int:
    with session_scope() as s:
        mun = s.scalar(select(Municipality).where(Municipality.code == "liege"))
        ann = Announcement(municipality_id=mun.id, source_id=f"s-{status}-{attempts}", source_aliases=[],
                           field_overrides={}, address_raw="rue Neuve 1")
        ann.addresses.append(AnnouncementAddress(raw="rue Neuve 1", street="rue Neuve", numbers=["1"],
                                                 geocode_status=status, geocode_attempts=attempts))
        s.add(ann)
        s.flush()
        return ann.addresses[0].id


class BrokenGeocoder:
    def search(self, params: dict, use_cache: bool = True) -> list[dict]:
        raise httpx.ConnectError("offline")


def test_failed_addresses_are_retried_up_to_the_limit():
    retried = _address("failed", MAX_ATTEMPTS - 1)
    given_up = _address("failed", MAX_ATTEMPTS)
    with session_scope() as s:
        assert geocode_pending(s, BrokenGeocoder()) == []
    with session_scope() as s:
        assert s.get(AnnouncementAddress, retried).geocode_attempts == MAX_ATTEMPTS
        assert s.get(AnnouncementAddress, given_up).geocode_attempts == MAX_ATTEMPTS
        assert s.get(AnnouncementAddress, retried).geocode_status == "failed"


def test_requests_to_nominatim_are_spaced_out():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    first = Nominatim("https://nominatim.test", client=client, min_interval=0.3)
    second = Nominatim("https://nominatim.test", client=client, min_interval=0.3)
    start = time.monotonic()
    for geo in (first, second, first):
        geo.search({"q": "rue Neuve"}, use_cache=False)
    assert time.monotonic() - start >= 0.55  # the limit holds across instances (two waits)
