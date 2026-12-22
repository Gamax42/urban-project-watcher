"""Docker healthcheck: reading the configured port and URL base from the database."""

from __future__ import annotations

from upw import healthcheck, settings


def test_settings_are_read_whatever_their_storage_type():
    # SQLite stores a number in the JSON column as an integer, and a string as JSON text.
    settings.set_many({"server.port": 9000, "server.url_base": "/urbanisme"})
    assert healthcheck.configured("server.port", 8785) == 9000
    assert healthcheck.configured("server.url_base", "") == "/urbanisme"


def test_defaults_apply_when_nothing_is_stored():
    assert healthcheck.configured("server.port", 8785) == 8785


def test_the_environment_wins(monkeypatch):
    settings.set_many({"server.port": 9000})
    monkeypatch.setenv(settings.env_name("server.port"), "9100")
    assert int(healthcheck.configured("server.port", 8785)) == 9100
