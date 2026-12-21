"""Internationalisation (spec §7.5).

Source strings (msgid) are English. Catalogues live in ``upw/translations/<locale>/LC_MESSAGES/
messages.po`` and are compiled in memory at startup, so no build step is needed.
"""

from __future__ import annotations

import gettext
import io
import os
from datetime import date, datetime, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

from babel import Locale, UnknownLocaleError
from babel.dates import format_date as _babel_format_date
from babel.dates import format_datetime as _babel_format_datetime
from babel.dates import format_time as _babel_format_time
from babel.messages.mofile import write_mo
from babel.messages.pofile import read_po
from babel.numbers import format_decimal

from upw.paths import PACKAGE_DIR

LOCALES: tuple[str, ...] = ("en", "fr")
LOCALE_NAMES: dict[str, str] = {"en": "English", "fr": "Français"}
TRANSLATIONS_DIR = PACKAGE_DIR / "translations"


def N_(message: str) -> str:
    """Mark a string for extraction without translating it now."""
    return message


def display_timezone() -> ZoneInfo:
    try:
        return ZoneInfo(os.environ.get("TZ") or "Europe/Brussels")
    except Exception:
        return ZoneInfo("Europe/Brussels")


@lru_cache(maxsize=None)
def _catalog(locale: str) -> gettext.NullTranslations:
    po_path = TRANSLATIONS_DIR / locale / "LC_MESSAGES" / "messages.po"
    if not po_path.exists():
        return gettext.NullTranslations()
    with po_path.open("rb") as fh:
        catalog = read_po(fh, locale=locale)
    buf = io.BytesIO()
    write_mo(buf, catalog, use_fuzzy=False)
    buf.seek(0)
    return gettext.GNUTranslations(buf)


def reload_catalogs() -> None:
    _catalog.cache_clear()


def normalize_locale(value: str | None, default: str = "en") -> str:
    if not value:
        return default
    code = value.split("-")[0].split("_")[0].lower()
    return code if code in LOCALES else default


def negotiate(accept_language: str | None, default: str = "en") -> str:
    """Pick a supported locale from an Accept-Language header."""
    if not accept_language:
        return default
    prefs: list[tuple[float, str]] = []
    for part in accept_language.split(","):
        bits = part.strip().split(";q=")
        try:
            q = float(bits[1]) if len(bits) > 1 else 1.0
        except ValueError:
            q = 0.0
        prefs.append((q, bits[0].strip()))
    for _, lang in sorted(prefs, key=lambda x: -x[0]):
        code = normalize_locale(lang, default="")
        if code:
            return code
    return default


class Translator:
    """Per-locale helper exposed to templates as ``_``, ``fmt_date``, ``fmt_dt``..."""

    def __init__(self, locale: str = "en") -> None:
        self.locale = normalize_locale(locale)
        self._t = _catalog(self.locale)
        try:
            self._babel_locale = Locale.parse(self.locale)
        except UnknownLocaleError:
            self._babel_locale = Locale.parse("en")

    def gettext(self, message: str, **kwargs) -> str:
        text = self._t.gettext(message)
        return text % kwargs if kwargs else text

    def ngettext(self, singular: str, plural: str, n: int, **kwargs) -> str:
        text = self._t.ngettext(singular, plural, n)
        kwargs.setdefault("num", n)
        return text % kwargs

    __call__ = gettext

    def format_date(self, value: date | datetime | None, fmt: str = "medium") -> str:
        if value is None:
            return ""
        if isinstance(value, datetime):
            value = to_local(value).date()
        return _babel_format_date(value, format=fmt, locale=self._babel_locale)

    def format_datetime(self, value: datetime | None, fmt: str = "medium") -> str:
        if value is None:
            return ""
        return _babel_format_datetime(to_local(value), format=fmt, locale=self._babel_locale)

    def format_time(self, value: datetime | None, fmt: str = "HH:mm:ss") -> str:
        if value is None:
            return ""
        return _babel_format_time(to_local(value), format=fmt, locale=self._babel_locale)

    def format_number(self, value: float | int) -> str:
        return format_decimal(value, locale=self._babel_locale)


def to_local(value: datetime) -> datetime:
    """Database datetimes are naive UTC; convert to the display timezone."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(display_timezone())


def translator(locale: str | None) -> Translator:
    return Translator(normalize_locale(locale))
