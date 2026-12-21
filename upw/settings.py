"""Application settings.

Settings are edited in the web UI and stored in the database (inside ``/config``).
Any setting can be forced by an environment variable named ``UPW__<SECTION>__<KEY>``
(e.g. ``UPW__SERVER__PORT=8785``); a forced setting is shown read-only in the UI.
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from upw.db import session_scope
from upw.i18n import N_
from upw.models import Setting

ENV_PREFIX = "UPW__"


@dataclass(frozen=True)
class SettingDef:
    key: str  # "<section>.<name>"
    default: Any
    kind: str  # str | int | float | bool | list | choice | secret
    choices: tuple[str, ...] = ()
    restart: bool = False  # change only applies after a restart
    label: str = ""  # marked with N_(), translated when displayed
    help: str = ""

    @property
    def section(self) -> str:
        return self.key.split(".", 1)[0]


SECTION_LABELS: dict[str, str] = {
    "server": N_("Server"),
    "security": N_("Security"),
    "general": N_("General"),
    "scraping": N_("Data collection"),
    "geocoding": N_("Geocoding"),
    "email": N_("Email"),
    "system": N_("System"),
}

CHOICE_LABELS: dict[str, str] = {
    "always": N_("Always required"),
    "disabled_for_local": N_("Disabled for local addresses"),
    "en": "English",
    "fr": "Français",
    "starttls": "STARTTLS",
    "ssl": "SSL/TLS",
    "none": N_("None"),
    "info": "Info",
    "debug": "Debug",
    "trace": "Trace",
}

SETTINGS: tuple[SettingDef, ...] = (
    SettingDef("server.port", 8785, "int", restart=True,
               label=N_("Port"), help=N_("Listening port inside the container.")),
    SettingDef("server.url_base", "", "str", restart=True,
               label=N_("URL base"),
               help=N_("Sub-path when the app is served under a path by a reverse proxy, e.g. /urbanisme. "
                       "Leave empty otherwise.")),
    SettingDef("server.external_url", "", "str",
               label=N_("External URL"),
               help=N_("Public address used for links in notifications, e.g. https://urbanisme.example.org. "
                       "Pages work without it.")),
    SettingDef(
        "server.trusted_proxies",
        # Loopback (reverse proxy on the same host) and Docker networks (a proxy on the host
        # reaches the container through the Docker gateway). LAN clients are not trusted, so
        # they cannot fake their address with X-Forwarded-For.
        ["127.0.0.0/8", "::1/128", "172.16.0.0/12"],
        "list",
        restart=True,
        label=N_("Trusted proxies"),
        help=N_("Networks whose X-Forwarded-* headers are trusted, separated by commas."),
    ),
    SettingDef("security.auth_mode", "always", "choice", ("always", "disabled_for_local"),
               label=N_("Authentication"),
               help=N_("Disabling authentication for local addresses gives the first administrator's access "
                       "to anyone on your network.")),
    SettingDef("general.default_locale", "en", "choice", ("en", "fr"),
               label=N_("Default language"),
               help=N_("Language for new accounts and for visitors who are not logged in.")),
    SettingDef("scraping.quick_interval_hours", 6.0, "float",
               label=N_("Quick scrape interval (hours)"),
               help=N_("Reads the first page only, where new announcements appear.")),
    SettingDef("scraping.full_enabled", True, "bool",
               label=N_("Pagination (full scrape)"),
               help=N_("Reads every page to detect removals and changes to older announcements.")),
    SettingDef("scraping.full_interval_hours", 24.0, "float",
               label=N_("Full scrape interval (hours)")),
    SettingDef("scraping.breaker_max_new", 15, "int",
               label=N_("Breaker: maximum new announcements per run"),
               help=N_("Above this, alerts are held until an administrator decides.")),
    SettingDef("scraping.breaker_max_removed", 15, "int",
               label=N_("Breaker: maximum removals per run"),
               help=N_("Above this, removals are postponed until later runs confirm them.")),
    SettingDef("scraping.breaker_max_removed_pct", 20.0, "float",
               label=N_("Breaker: maximum removals per run (%)")),
    SettingDef("scraping.archive_retention_days", 60, "int",
               label=N_("Retention of archived pages (days)"),
               help=N_("Archived pages allow reprocessing after a parser fix.")),
    SettingDef("geocoding.nominatim_url", "https://nominatim.openstreetmap.org", "str",
               label=N_("Nominatim URL"), help=N_("Geocoding service (OpenStreetMap).")),
    SettingDef("email.host", "smtp.gmail.com", "str",
               label=N_("SMTP server"), help=N_("For Gmail: smtp.gmail.com with an app password.")),
    SettingDef("email.port", 587, "int",
               label=N_("SMTP port"), help=N_("587 with STARTTLS, 465 with SSL.")),
    SettingDef("email.security", "starttls", "choice", ("starttls", "ssl", "none"),
               label=N_("Encryption")),
    SettingDef("email.username", "", "str", label=N_("SMTP user")),
    SettingDef("email.password", "", "secret",
               label=N_("SMTP password"), help=N_("Leave empty to keep the current password.")),
    SettingDef("email.from_address", "", "str",
               label=N_("Sender"),
               help=N_("e.g. Urban Watcher <address@gmail.com>. Defaults to the SMTP user.")),
    SettingDef("system.log_level", "info", "choice", ("info", "debug", "trace"), label=N_("Log level")),
    SettingDef("system.backup_interval_days", 1, "int", label=N_("Backup interval (days)")),
    SettingDef("system.backup_retention", 14, "int", label=N_("Number of backups kept")),
)

BY_KEY: dict[str, SettingDef] = {s.key: s for s in SETTINGS}

_cache: dict[str, Any] | None = None
_lock = threading.Lock()


def env_name(key: str) -> str:
    section, name = key.split(".", 1)
    return f"{ENV_PREFIX}{section.upper()}__{name.upper()}"


def coerce(defn: SettingDef, value: Any) -> Any:
    """Convert a raw value (string from a form or environment, or JSON) to the setting type."""
    if value is None:
        return defn.default
    kind = defn.kind
    if kind == "bool":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on")
    if kind == "int":
        return int(str(value).strip())
    if kind == "float":
        return float(str(value).strip().replace(",", "."))
    if kind == "list":
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        return [v.strip() for v in str(value).replace("\n", ",").split(",") if v.strip()]
    if kind == "choice":
        v = str(value).strip()
        if v not in defn.choices:
            raise ValueError(f"{defn.key}: invalid choice {v!r}")
        return v
    return str(value).strip()


def is_env_locked(key: str) -> bool:
    return env_name(key) in os.environ


def _load() -> dict[str, Any]:
    global _cache
    with _lock:
        if _cache is None:
            values: dict[str, Any] = {}
            with session_scope() as s:
                for row in s.scalars(select(Setting)):
                    values[row.key] = row.value
            _cache = values
        return _cache


def get(key: str) -> Any:
    defn = BY_KEY[key]
    env = os.environ.get(env_name(key))
    if env is not None:
        try:
            return coerce(defn, env)
        except ValueError:
            return defn.default
    stored = _load().get(key)
    if stored is None:
        return defn.default
    try:
        return coerce(defn, stored)
    except ValueError:
        return defn.default


def set_many(values: dict[str, Any]) -> None:
    """Persist several settings (already validated); env-locked keys are ignored."""
    global _cache
    with session_scope() as s:
        for key, value in values.items():
            if key not in BY_KEY or is_env_locked(key):
                continue
            row = s.get(Setting, key)
            if row is None:
                s.add(Setting(key=key, value=value))
            else:
                row.value = value
    with _lock:
        _cache = None


def invalidate_cache() -> None:
    global _cache
    with _lock:
        _cache = None


def get_raw_value(key: str) -> Any:
    """Raw persisted value (no env override), used by internal state keys."""
    return _load().get(key)


def external_url() -> str:
    return str(get("server.external_url") or "").rstrip("/")


def url_base() -> str:
    base = str(get("server.url_base") or "").strip().strip("/")
    return f"/{base}" if base else ""


def app_url(path: str) -> str | None:
    """Absolute URL for links in notifications, or None when no external URL is configured."""
    base = external_url()
    if not base:
        return None
    return f"{base}{url_base()}{path}"
