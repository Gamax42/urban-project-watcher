"""Connector for the City of Liège (Plone / iMio site), spec §4.3.

One announcement = one ``div.sortable-section[data-id]`` block. Fields are extracted by
label from the block text (tolerant to markup changes). Labels stay in French: they are
source data to recognise, not UI text.
"""

from __future__ import annotations

import hashlib
import logging
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from upw import progress
from upw.anomalies import AnomalyKind
from upw.connectors.base import (
    FetchedPage,
    Fetcher,
    FetchResult,
    Mode,
    RawAnnouncement,
    SourceWarning,
)
from upw.normalize.file_numbers import normalize_file_number
from upw.normalize.text import clean, fold_keep_length, normalize_text

log = logging.getLogger(__name__)

MAX_PAGES = 20

# Known labels (accent/case-folded regexes). Longest alternatives first.
LABELS: dict[str, str] = {
    "file_number": r"(?:num(?:ero)?\.?|n°|no\.?|reference|ref\.?)\s*(?:du\s+|de\s+)?dossier",
    "address": r"adresse\s+(?:des?\s+|du\s+)?(?:travaux|bien|chantier|projet)|adresse",
    "subject": r"objet\s+(?:des?\s+)?(?:travaux|demande|projet)|objet",
    "claim_start": (
        r"date\s+de\s+debut\s+(?:de\s+la\s+)?(?:periode\s+(?:de\s+)?(?:reclamation|d'?enquete)|enquete|reclamation)"
        r"|date\s+de\s+debut|debut\s+de\s+(?:la\s+)?(?:periode|reclamation|l'?enquete)"
    ),
    "claim_end": (
        r"date\s+de\s+fin\s+(?:de\s+la\s+)?(?:periode\s+(?:de\s+)?(?:reclamation|d'?enquete)|enquete|reclamation)"
        r"|date\s+de\s+fin|fin\s+de\s+(?:la\s+)?(?:periode|reclamation|l'?enquete)"
    ),
}
_KNOWN = re.compile(
    "(?:" + "|".join(f"(?P<{name}>{pattern})" for name, pattern in LABELS.items()) + r")\s*:",
)
# Generic "Label :" at the start of a line, used to spot labels we do not know yet.
_GENERIC_LABEL = re.compile(r"(?m)^\s*([^\n:]{2,60}?)\s*:\s*(\S.*)$")


class LiegeConnector:
    code = "liege"
    name = "Liège"
    city = "Liège"
    list_url = "https://www.liege.be/mes-services/urbanisme/enquetes-publiques/annonces-de-projets"
    default_crawl_delay = 120.0
    bbox = (5.47, 50.56, 5.70, 50.70)

    # ------------------------------------------------------------------ fetching
    def fetch(self, mode: Mode, fetcher: Fetcher) -> FetchResult:
        pages: list[FetchedPage] = []
        url: str | None = self.list_url
        visited: set[str] = set()
        warnings: list[SourceWarning] = []
        error: str | None = None
        reached_end = False
        total: int | None = 1 if mode == "quick" else None
        while url and len(pages) < MAX_PAGES:
            visited.add(url)
            progress.current().step("fetching", len(pages), total)
            try:
                page = fetcher.get(url)
            except Exception as exc:
                if not pages:
                    raise
                error = f"{url}: {exc}"
                warnings.append(SourceWarning(AnomalyKind.PAGE_ERROR, {"url": url, "error": str(exc)}))
                break
            pages.append(page)
            if total is None:
                total = self.page_count(page.body)
            progress.current().step("fetching", len(pages), max(total or 0, len(pages)))
            next_url = self.next_page_url(page.body, page.url)
            if next_url is None:
                reached_end = True
                break
            if mode == "quick":
                break
            if next_url in visited:
                warnings.append(SourceWarning(AnomalyKind.PAGINATION_LOOP, {"url": next_url}))
                break
            url = next_url
        complete = mode == "full" and reached_end and error is None
        result = self.parse(pages, complete=complete)
        result.warnings = warnings + result.warnings
        result.error = error
        return result

    @staticmethod
    def page_count(html: str) -> int | None:
        """Highest page number in the pagination bar (for progress display only)."""
        soup = BeautifulSoup(html, "lxml")
        numbers = [int(el.get_text(strip=True)) for el in soup.select("ul.pagination .page-link")
                   if el.get_text(strip=True).isdigit()]
        return max(numbers) if numbers else 1

    @staticmethod
    def next_page_url(html: str, page_url: str) -> str | None:
        soup = BeautifulSoup(html, "lxml")
        link = soup.select_one("li.page-item.next a[href]")
        return urljoin(page_url, link["href"]) if link else None

    # ------------------------------------------------------------------ parsing
    def parse(self, pages: list[FetchedPage], complete: bool) -> FetchResult:
        items: dict[str, RawAnnouncement] = {}
        warnings: list[SourceWarning] = []
        structure_ok = bool(pages)
        for page in pages:
            soup = BeautifulSoup(page.body, "lxml")
            core = soup.select_one("#content-core")
            if core is None:
                structure_ok = False
                warnings.append(SourceWarning(AnomalyKind.STRUCTURE_MISSING, {"url": page.url}))
                continue
            for section in core.select("div.sortable-section"):
                try:
                    item = self.parse_section(section, warnings)
                except Exception as exc:  # one broken block must not break the run
                    log.exception("Failed to parse a section on %s", page.url)
                    warnings.append(
                        SourceWarning(AnomalyKind.UNPARSABLE_BLOCK, {"error": str(exc), "html": str(section)[:4000]})
                    )
                    continue
                if item is not None and item.source_id not in items:
                    items[item.source_id] = item  # dedupe (pagination shifts)
        return FetchResult(
            announcements=list(items.values()),
            complete=complete,
            pages_read=len(pages),
            not_modified=bool(pages) and all(p.not_modified for p in pages),
            warnings=warnings,
            pages=pages,
            structure_ok=structure_ok,
        )

    def parse_section(self, section: Tag, warnings: list[SourceWarning]) -> RawAnnouncement | None:
        body = section.select_one("div.text") or section
        text = block_text(body)
        fields, raw_fields, unknown = extract_fields(text)
        title_el = section.select_one(".section-title")
        title = clean(title_el.get_text(" ")) if title_el else None

        if not fields and not unknown:
            return None  # narrative block (e.g. the "preambule" with instructions)
        if not fields.get("file_number") and not fields.get("address"):
            warnings.append(
                SourceWarning(
                    AnomalyKind.UNPARSABLE_BLOCK,
                    {"source_id": section.get("data-id"), "labels": list(raw_fields), "html": str(section)[:4000]},
                )
            )
            return None

        source_id = (section.get("data-id") or "").strip()
        generated = False
        if not source_id:
            seed = f"{normalize_file_number(fields.get('file_number')) or ''}|{normalize_text(fields.get('address'))}"
            source_id = "gen-" + hashlib.sha1(seed.encode()).hexdigest()[:12]
            generated = True
            warnings.append(SourceWarning(AnomalyKind.MISSING_SOURCE_ID, {"generated": source_id, "title": title}))

        for label in unknown:
            warnings.append(SourceWarning(AnomalyKind.UNKNOWN_LABEL, {"source_id": source_id, "label": label}))

        return RawAnnouncement(
            source_id=source_id,
            file_number=fields.get("file_number"),
            address=fields.get("address") or title,  # the h2 title repeats the address
            subject=fields.get("subject"),
            claim_start=fields.get("claim_start"),
            claim_end=fields.get("claim_end"),
            source_url=f"{self.list_url}#section-{source_id}" if not generated else self.list_url,
            raw_fields=raw_fields,
            source_id_generated=generated,
            title=title,
        )


_BLOCK_TAGS = ("p", "div", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "ul", "ol")


def block_text(tag: Tag) -> str:
    """Text with one line per block element or <br>, inline elements kept on the same line."""
    soup = BeautifulSoup(str(tag), "lxml")
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for block in soup.find_all(_BLOCK_TAGS):
        block.insert_before("\n")
        block.append("\n")
    return soup.get_text("")


def extract_fields(text: str) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """Split block text on known labels.

    Returns (fields by canonical name, all label/value pairs as found, unknown labels).
    Works whether fields are in separate paragraphs, separated by <br> or all inline.
    """
    text = (text or "").replace("\xa0", " ").replace("\u202f", " ")
    folded = fold_keep_length(text)
    matches = list(_KNOWN.finditer(folded))
    fields: dict[str, str] = {}
    raw_fields: dict[str, str] = {}
    unknown: list[str] = []

    def scan_unknown(segment: str) -> str:
        """Remove 'Unknown label : value' lines from a segment, recording them."""
        kept: list[str] = []
        for line in segment.split("\n"):
            m = _GENERIC_LABEL.match(line)
            if m and not _KNOWN.search(fold_keep_length(line)):
                label = clean(m.group(1)) or ""
                raw_fields[label] = clean(m.group(2)) or ""
                unknown.append(label)
            else:
                kept.append(line)
        return "\n".join(kept)

    if matches:
        scan_unknown(text[: matches[0].start()])
    else:
        scan_unknown(text)

    for i, m in enumerate(matches):
        name = m.lastgroup or ""
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        segment = text[m.end() : end]
        if "\n" in segment.strip("\n"):
            # Value is the first non-empty line(s); following "Label : x" lines are other fields.
            segment = scan_unknown(segment)
        value = clean(segment) or ""
        label = clean(text[m.start() : m.end()].rstrip(": ").rstrip()) or name
        raw_fields[label] = value
        if name and name not in fields and value:
            fields[name] = value
    return fields, raw_fields, unknown
