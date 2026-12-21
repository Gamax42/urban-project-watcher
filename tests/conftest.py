"""Shared fixtures: an isolated /config directory with a migrated database for each test."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

import pytest

from upw import paths, settings
from upw.connectors.base import FetchedPage
from upw.connectors.liege import LiegeConnector
from upw.db import init_engine, session_scope
from upw.migrate import upgrade_to_head
from upw.scraping.pipeline import ensure_municipalities

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def config_dir(tmp_path, monkeypatch):
    for key in list(__import__("os").environ):
        if key.startswith(settings.ENV_PREFIX):
            monkeypatch.delenv(key)
    paths.set_config_dir(tmp_path / "config")
    paths.ensure_dirs()
    init_engine(paths.db_path())
    upgrade_to_head()
    settings.invalidate_cache()
    ensure_municipalities()
    from upw.web import common

    common.reset_has_users_cache()
    yield tmp_path / "config"


@pytest.fixture
def db():
    with session_scope() as s:
        yield s


def liege_page(n: int) -> str:
    return (FIXTURES / f"liege_page{n}.html").read_text(encoding="utf-8")


@pytest.fixture
def liege_pages() -> list[FetchedPage]:
    c = LiegeConnector()
    when = datetime(2026, 12, 21, 9, 0)
    return [
        FetchedPage(url=c.list_url, status=200, body=liege_page(1), fetched_at=when),
        FetchedPage(url=f"{c.list_url}?b_start:int=70", status=200, body=liege_page(2), fetched_at=when),
    ]
