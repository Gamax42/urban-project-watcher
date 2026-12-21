"""Translation catalogue checks: every extracted string is translated with the same placeholders."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from babel.messages.extract import extract_from_dir
from babel.messages.pofile import read_po

from upw.i18n import LOCALES, TRANSLATIONS_DIR, Translator, negotiate

ROOT = Path(__file__).resolve().parent.parent
KEYWORDS = {"_": None, "gettext": None, "ngettext": (1, 2), "N_": None, "tr": None}
METHOD_MAP = [("upw/**.py", "python"), ("upw/web/templates/**.html", "jinja2")]
PLACEHOLDER = re.compile(r"%\((\w+)\)s")


def _extracted() -> set[str | tuple[str, ...]]:
    ids: set[str | tuple[str, ...]] = set()
    for _fn, _lineno, message, _comments, _ctx in extract_from_dir(
        str(ROOT), method_map=METHOD_MAP, keywords=KEYWORDS
    ):
        ids.add(message if isinstance(message, str) else tuple(message))
    return ids


@pytest.fixture(scope="module")
def extracted():
    return _extracted()


@pytest.mark.parametrize("locale", [loc for loc in LOCALES if loc != "en"])
def test_catalog_is_complete(locale, extracted):
    with (TRANSLATIONS_DIR / locale / "LC_MESSAGES" / "messages.po").open("rb") as fh:
        catalog = read_po(fh, locale=locale)
    translated = {}
    for m in catalog:
        if m.id and not m.fuzzy:
            key = m.id if isinstance(m.id, str) else tuple(m.id)
            translated[key] = m.string
    missing = [k for k in extracted if not translated.get(k) or (isinstance(translated[k], tuple) and not all(translated[k]))]
    assert not missing, f"untranslated in {locale}: {missing}"
    for key, value in translated.items():
        source = key if isinstance(key, str) else key[-1]
        targets = [value] if isinstance(value, str) else list(value)
        for target in targets:
            assert set(PLACEHOLDER.findall(target)) <= set(PLACEHOLDER.findall(source)) | {"num"}, key


def test_translator_formats_and_falls_back():
    fr = Translator("fr")
    assert fr("New urban project: %(address)s", address="X") == "Nouveau projet urbanistique : X"
    assert fr.ngettext("%(num)s announcement", "%(num)s announcements", 2) == "2 annonces"
    assert Translator("de").locale == "en"
    assert Translator("en")("Map") == "Map"


def test_negotiate():
    assert negotiate("fr-BE,fr;q=0.9,en;q=0.8") == "fr"
    assert negotiate("de-DE,en;q=0.5") == "en"
    assert negotiate("de-DE") == "en"
    assert negotiate(None) == "en"
