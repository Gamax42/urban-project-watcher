from datetime import date

import pytest

from upw.normalize.addresses import expand_numbers, parse_address
from upw.normalize.dates import check_period, parse_date
from upw.normalize.file_numbers import normalize_file_number
from upw.normalize.text import contains_sequence, normalize_text, street_tokens


@pytest.mark.parametrize("raw,expected", [
    ("15433 - D", "15433-D"), ("14172 -D", "14172-D"), ("19475-C", "19475-C"), ("16466-g", "16466-G"),
    (" 1234 ", "1234"), (None, None), ("", None),
])
def test_file_numbers(raw, expected):
    assert normalize_file_number(raw) == expected


@pytest.mark.parametrize("text,expected", [
    ("22/12/2026", date(2026, 12, 22)), ("1-2-2026", date(2026, 2, 1)), ("22.12.26", date(2026, 12, 22)),
    ("du 22/12/2026", date(2026, 12, 22)), ("22 décembre 2026", date(2026, 12, 22)),
    ("1er février 2027", date(2027, 2, 1)), ("31/02/2026", None), ("bientôt", None), (None, None),
])
def test_parse_date(text, expected):
    assert parse_date(text) == expected


def test_real_year_error_is_corrected():
    p = check_period(date(2026, 12, 22), date(2026, 1, 14), date(2026, 12, 21))
    assert p.corrected and p.correction == "end_year_plus_1"
    assert p.end == date(2027, 1, 14) and p.start == date(2026, 12, 22)


def test_plausible_period_is_untouched():
    p = check_period(date(2026, 12, 16), date(2027, 1, 8), date(2026, 12, 21))
    assert not p.corrected and not p.implausible


def test_day_month_swap_is_corrected():
    # Start published as 12/03/2026 (12 March) instead of 03/12/2026.
    p = check_period(date(2026, 3, 12), date(2026, 12, 17), date(2026, 12, 2))
    assert p.corrected and p.correction == "start_day_month_swapped"
    assert p.start == date(2026, 12, 3)


def test_unfixable_period_is_flagged():
    p = check_period(date(2026, 12, 1), date(2026, 3, 2), date(2026, 12, 2))
    assert p.implausible and not p.corrected
    assert (p.start, p.end) == (date(2026, 12, 1), date(2026, 3, 2))


def test_ambiguous_correction_is_not_applied():
    # Both start-1y and end+1y would make a plausible period with a wide window.
    p = check_period(date(2026, 12, 22), date(2026, 1, 14), date(2026, 12, 21), days_before=400)
    assert p.implausible and not p.corrected


def test_initial_import_window_accepts_old_announcements():
    p = check_period(date(2026, 9, 7), date(2026, 9, 21), date(2026, 12, 21), days_before=180)
    assert not p.implausible


@pytest.mark.parametrize("raw,subs,pc,loc", [
    ("rue de Brumeval 10 à 4020 Jupille", [("rue de Brumeval", ["10"])], "4020", "Jupille"),
    ("La Clairlenoy 28 et 29 à 4000 Liège", [("La Clairlenoy", ["28", "29"])], "4000", "Liège"),
    ("rue Saint-Monlenoy 438, 440 et 442 à 4000 Liège", [("rue Saint-Monlenoy", ["438", "440", "442"])], "4000", "Liège"),
    ("Bd Trimorin 35 à 39 à 4000 LIEGE", [("Bd Trimorin", ["35 à 39"])], "4000", "LIEGE"),
    ("rue de Rolombrin 26 et rue Salumiel 37 à 4000 Liège", [("rue de Rolombrin", ["26"]), ("rue Salumiel", ["37"])], "4000", "Liège"),
    ("rues du Tournevent, 58 et Firmin Testard, 1 à 4020 Bressoux", [("rue du Tournevent", ["58"]), ("rue Firmin Testard", ["1"])], "4020", "Bressoux"),
    ("rue de Triveffroy, 808 à 4020 Wandre", [("rue de Triveffroy", ["808"])], "4020", "Wandre"),
    ("rue Brurivelle 2 A à 4020 Liège", [("rue Brurivelle", ["2 A"])], "4020", "Liège"),
    ("rue Haut-Valvastre 25, 27 et 27A à 4030 Grivegnée", [("rue Haut-Valvastre", ["25", "27", "27A"])], "4030", "Grivegnée"),
    ("Thier-de-la-Rovastre 2 à 4000 Liège", [("Thier-de-la-Rovastre", ["2"])], "4000", "Liège"),
    ("rue X 10", [("rue X", ["10"])], None, None),
])
def test_parse_address(raw, subs, pc, loc):
    parsed = parse_address(raw)
    assert [(s.street, s.numbers) for s in parsed.subaddresses] == subs
    assert (parsed.postcode, parsed.locality) == (pc, loc)


def test_locality_display_and_key():
    parsed = parse_address("Rue Clairrivelle 10 à 4000 LIEGE")
    assert parsed.locality_display == "Liege" and parsed.locality_key == "liege"
    assert parse_address("x 1 à 4000 LIÈGE").locality_display == "Liège"


def test_text_normalisation():
    assert normalize_text("Bd d'Ohaudardin  140") == "boulevard d ohaudardin 140"
    assert street_tokens("rue Firmin Testard") == ["firmin", "testard"]
    assert contains_sequence(["de", "brumeval", "10"], ["brumeval", "10"])
    assert not contains_sequence(["de", "brumeval", "10"], ["brumeval", "1"])


def test_expand_numbers():
    assert expand_numbers(["35 à 39"]) == ["35", "36", "37", "38", "39"]
    assert expand_numbers(["27A"]) == ["27a"]


def test_source_links_must_be_http():
    from upw.normalize.announcement import safe_url

    assert safe_url("https://www.liege.be/x#section-1") == "https://www.liege.be/x#section-1"
    for bad in ("javascript:alert(1)", "data:text/html,x", "//evil", "", None, "https://"):
        assert safe_url(bad) is None
