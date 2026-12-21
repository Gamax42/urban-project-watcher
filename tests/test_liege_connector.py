"""Parser tests for the Liège connector against saved copies of the real pages."""

from upw.connectors.liege import LiegeConnector, extract_fields
from tests.conftest import liege_page
from tests.helpers import LIST_URL, PAGE2_URL, FakeFetcher



def test_parses_all_real_announcements(liege_pages):
    result = LiegeConnector().parse(liege_pages, complete=True)
    assert len(result.announcements) == 110
    assert result.structure_ok
    assert not result.warnings
    first = result.announcements[0]
    assert first.source_id == "15433-d"
    assert first.file_number == "15433 - D"
    assert first.address == "rue de Brumeval 10 à 4020 Jupille"
    assert first.subject.startswith("rénover et transformer une habitation")
    assert (first.claim_start, first.claim_end) == ("22/12/2026", "14/01/2026")
    assert first.source_url.endswith("#section-15433-d")
    assert first.raw_fields["Num dossier"] == "15433 - D"


def test_preamble_is_ignored(liege_pages):
    ids = {a.source_id for a in LiegeConnector().parse(liege_pages, complete=True).announcements}
    assert "preambule" not in ids
    assert {"copy_of_14497-d", "13504-g-1", "19941-d", "copy_of_19941-d"} <= ids


def test_label_with_space_inside_strong(liege_pages):
    items = {a.source_id: a for a in LiegeConnector().parse(liege_pages, complete=True).announcements}
    rows = [a for a in items.values() if a.file_number == "11997-C"]
    assert rows and rows[0].address == "Rue Brulombrin 61 à 4000 LIEGE"


def test_pagination_full_and_quick():
    fetcher = FakeFetcher({LIST_URL: liege_page(1), PAGE2_URL: liege_page(2)})
    full = LiegeConnector().fetch("full", fetcher)
    assert fetcher.requested == [LIST_URL, PAGE2_URL]
    assert full.complete and full.pages_read == 2 and len(full.announcements) == 110

    fetcher = FakeFetcher({LIST_URL: liege_page(1), PAGE2_URL: liege_page(2)})
    quick = LiegeConnector().fetch("quick", fetcher)
    assert fetcher.requested == [LIST_URL]
    assert not quick.complete and len(quick.announcements) == 69


def test_failure_on_second_page_gives_partial_result():
    fetcher = FakeFetcher({LIST_URL: liege_page(1)}, fail={PAGE2_URL})
    result = LiegeConnector().fetch("full", fetcher)
    assert not result.complete
    assert result.error and len(result.announcements) == 69
    assert any(w.kind == "page_error" for w in result.warnings)


def test_challenge_page_is_detected():
    fetcher = FakeFetcher({LIST_URL: "<html><body><h1>Just a moment...</h1></body></html>"})
    result = LiegeConnector().fetch("full", fetcher)
    assert not result.structure_ok and not result.announcements


def _section(inner: str, data_id: str = "x-1") -> str:
    return (f'<div id="content-core"><div class="sortable-section" data-id="{data_id}">'
            f'<h2 class="section-title"><a>Titre</a></h2><div class="text">{inner}</div></div></div>')


def _parse(html: str):
    from datetime import datetime

    from upw.connectors.base import FetchedPage

    return LiegeConnector().parse([FetchedPage(url=LIST_URL, status=200, body=html, fetched_at=datetime.now())], True)


def test_tolerates_br_and_inline_fields_and_synonyms():
    html = _section(
        "<p>N° de dossier : 12345-C<br>Adresse des travaux: rue X 1 à 4000 Liège<br>"
        "<span>Objet :</span> construire<br>Date de début : 01/12/2026 "
        "Date de fin : 15/12/2026</p>"
    )
    [a] = _parse(html).announcements
    assert a.file_number == "12345-C"
    assert a.address == "rue X 1 à 4000 Liège"
    assert a.subject == "construire"
    assert (a.claim_start, a.claim_end) == ("01/12/2026", "15/12/2026")


def test_unknown_label_is_reported_and_kept():
    html = _section("<p><strong>Num dossier :</strong> 1-A</p><p><strong>Adresse de travaux :</strong> rue Y 2</p>"
                    "<p><strong>Demandeur :</strong> SA Exemple</p>")
    result = _parse(html)
    [a] = result.announcements
    assert a.raw_fields["Demandeur"] == "SA Exemple"
    assert [w.kind for w in result.warnings] == ["unknown_label"]


def test_block_without_known_fields_is_reported():
    result = _parse(_section("<p><strong>Foo :</strong> bar</p>"))
    assert not result.announcements
    assert [w.kind for w in result.warnings] == ["unparsable_block"]
    assert result.warnings[0].details["labels"] == ["Foo"]


def test_missing_data_id_gets_generated_source_id():
    html = ('<div id="content-core"><div class="sortable-section"><div class="text">'
            "<p><strong>Num dossier :</strong> 1-A</p><p><strong>Adresse de travaux :</strong> rue Y 2</p>"
            "</div></div></div>")
    result = _parse(html)
    [a] = result.announcements
    assert a.source_id.startswith("gen-") and a.source_id_generated
    assert any(w.kind == "missing_source_id" for w in result.warnings)


def test_extract_fields_handles_nbsp():
    fields, raw, unknown = extract_fields("Num\xa0dossier\xa0: 15433 - D\nObjet des travaux : x")
    assert fields["file_number"] == "15433 - D" and fields["subject"] == "x" and not unknown
