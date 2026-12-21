"""Scrape run orchestration: fetch -> archive -> normalise -> detect changes -> geocode -> alert."""

from __future__ import annotations

import gzip
import logging
import threading
from collections import defaultdict
from datetime import date, timedelta

from sqlalchemy import delete, func, select

from upw import anomalies, monitoring, progress, settings
from upw.alerts.dispatch import dispatch_pending
from upw.alerts.matching import evaluate_announcement
from upw.anomalies import AnomalyKind
from upw.connectors import REGISTRY, get_connector
from upw.connectors.base import FetchedPage, Fetcher, FetchResult
from upw.connectors.http import PoliteFetcher
from upw.db import session_scope, utcnow
from upw.geocoding import Nominatim, geocode_pending
from upw.models import Announcement, Breaker, Municipality, RunMode, RunStatus, RunTrigger, ScrapePage, ScrapeRun
from upw.monitoring import Condition
from upw.normalize.announcement import NormalizedAnnouncement, normalize_announcement
from upw.scraping.changes import BreakerConfig, ChangeEngine

log = logging.getLogger(__name__)

_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)


def ensure_municipalities() -> None:
    """Create a municipality row for every registered connector."""
    with session_scope() as s:
        existing = {m.code for m in s.scalars(select(Municipality))}
        for code, connector in REGISTRY.items():
            if code not in existing:
                s.add(Municipality(code=code, name=connector.name, connector_code=code, enabled=True))


def mark_interrupted_runs() -> None:
    """At startup, runs still marked as running were interrupted by a stop or a crash."""
    with session_scope() as s:
        for run in s.scalars(select(ScrapeRun).where(ScrapeRun.status == RunStatus.RUNNING)):
            run.status, run.error = RunStatus.FAILED, "Interrupted (the application stopped during the run)"
            run.finished_at = run.finished_at or utcnow()


def is_running(code: str) -> bool:
    return _locks[code].locked()


def _is_initial(session, municipality: Municipality) -> bool:
    query = select(func.count(ScrapeRun.id)).where(ScrapeRun.municipality_id == municipality.id)
    if settings.get("scraping.full_enabled"):
        query = query.where(ScrapeRun.status == RunStatus.SUCCESS, ScrapeRun.complete.is_(True))
    else:
        query = query.where(ScrapeRun.status.in_((RunStatus.SUCCESS, RunStatus.PARTIAL)),
                            ScrapeRun.mode != RunMode.REPROCESS)
    return session.scalar(query) == 0


def cache_lookup(url: str) -> tuple[str | None, str | None, str] | None:
    """Latest archived body for a URL, used for conditional requests."""
    with session_scope() as s:
        page = s.scalar(
            select(ScrapePage)
            .where(ScrapePage.url == url, ScrapePage.content_gzip.is_not(None))
            .order_by(ScrapePage.id.desc())
            .limit(1)
        )
        if page is None:
            return None
        return page.etag, page.last_modified, gzip.decompress(page.content_gzip).decode("utf-8")


def _archive(run_id: int, pages: list[FetchedPage]) -> None:
    with session_scope() as s:
        for idx, page in enumerate(pages):
            s.add(
                ScrapePage(
                    scrape_run_id=run_id,
                    page_index=idx,
                    url=page.url,
                    http_status=page.status,
                    fetched_at=page.fetched_at,
                    etag=page.etag,
                    last_modified=page.last_modified,
                    # 304 pages reuse the previous body: no need to store it twice.
                    content_gzip=None if page.not_modified else gzip.compress(page.body.encode("utf-8")),
                )
            )


def _breakers() -> BreakerConfig:
    return BreakerConfig(
        max_new=int(settings.get("scraping.breaker_max_new")),
        max_removed=int(settings.get("scraping.breaker_max_removed")),
        max_removed_pct=float(settings.get("scraping.breaker_max_removed_pct")),
    )


def _send_admin(messages: list) -> None:
    for build in messages:
        if build is not None:
            monitoring.notify_admins(build)


def _start_progress(run_id: int, code: str, mode: str) -> progress.RunProgress:
    progress.install_handler()
    return progress.start(run_id, code, mode)


def _finish_progress(prog: progress.RunProgress) -> None:
    """Save the run's log on the run and mark its progress as finished."""
    progress.finish(prog)
    try:
        with session_scope() as s:
            run = s.get(ScrapeRun, prog.run_id)
            if run is not None:
                run.log = prog.text_log() or None
                run.finished_at = utcnow()  # includes geocoding and notifications
                if run.status == RunStatus.RUNNING:  # interrupted by an unexpected error
                    run.status = RunStatus.FAILED
    except Exception:
        log.exception("Could not save the log of run %s", prog.run_id)


def run_scrape(
    code: str,
    mode: RunMode = RunMode.QUICK,
    trigger: RunTrigger = RunTrigger.SCHEDULED,
    fetcher: Fetcher | None = None,
    geocoder: Nominatim | None = None,
    dispatch: bool = True,
) -> int | None:
    """Run one scrape for a municipality. Returns the run id, or None if skipped."""
    lock = _locks[code]
    if not lock.acquire(blocking=False):
        log.info("Scrape of %s already running, skipping", code)
        return None
    try:
        with session_scope() as s:
            mun = s.scalar(select(Municipality).where(Municipality.code == code))
            if mun is None or not mun.enabled:
                return None
            full_enabled = bool(settings.get("scraping.full_enabled"))
            if mode == RunMode.FULL and not full_enabled:
                mode = RunMode.QUICK
            initial = _is_initial(s, mun)
            if initial and full_enabled:
                mode = RunMode.FULL  # the initial import always reads every page
            run = ScrapeRun(municipality_id=mun.id, mode=mode, trigger=trigger, status=RunStatus.RUNNING)
            s.add(run)
            s.flush()
            run_id, mun_name, connector_code = run.id, mun.name, mun.connector_code
        prog = _start_progress(run_id, code, mode)
        try:
            log.info("Scrape %s started: %s (%s mode%s)", run_id, code, mode, ", initial import" if initial else "")
            return _run(run_id, mun_name, connector_code, mode, initial, fetcher, geocoder, dispatch)
        finally:
            _finish_progress(prog)
    finally:
        lock.release()


def _run(run_id: int, mun_name: str, connector_code: str, mode: RunMode, initial: bool,
         fetcher: Fetcher | None, geocoder: Nominatim | None, dispatch: bool) -> int:
    connector = get_connector(connector_code)
    fetcher = fetcher or PoliteFetcher(connector.default_crawl_delay, cache_lookup=cache_lookup)
    try:
        result = connector.fetch(mode, fetcher)  # type: ignore[arg-type]
    except Exception as exc:
        log.exception("Scrape %s failed", run_id)
        with session_scope() as s:
            run = s.get(ScrapeRun, run_id)
            run.status, run.error, run.finished_at = RunStatus.FAILED, str(exc)[:2000], utcnow()
            messages = monitoring.handle_conditions(
                s, run.municipality, {Condition.RUN_FAILED: (True, {"error": str(exc)[:300]})}
            )
        _send_admin(messages)
        return run_id

    _archive(run_id, result.pages)
    if result.not_modified:
        with session_scope() as s:
            run = s.get(ScrapeRun, run_id)
            run.status, run.pages_read, run.finished_at = RunStatus.NOT_MODIFIED, result.pages_read, utcnow()
            messages = monitoring.handle_conditions(s, run.municipality, {Condition.RUN_FAILED: (False, {})})
        _send_admin(messages)
        log.info("Scrape %s: source not modified", run_id)
        # Addresses still waiting to be located must not wait for a change on the site.
        geocode_retry_job(geocoder, dispatch=dispatch)
        return run_id

    process_result(run_id, result, initial=initial, geocoder=geocoder, dispatch=dispatch)
    log.info("Scrape %s of %s finished", run_id, mun_name)
    return run_id


def process_result(
    run_id: int,
    result: FetchResult,
    *,
    initial: bool,
    suppress_alerts: bool = False,
    reference_date: date | None = None,
    geocoder: Nominatim | None = None,
    dispatch: bool = True,
) -> None:
    admin_messages: list = []
    created_ids: list[int] = []
    held = False
    progress.current().step("processing", 0, len(result.announcements))
    log.info("%d page(s) read, %d announcement(s) found", result.pages_read, len(result.announcements))
    with session_scope() as s:
        run = s.get(ScrapeRun, run_id)
        mun = run.municipality
        run.pages_read = result.pages_read
        for w in result.warnings:
            key = "|".join(f"{k}={w.details.get(k)}" for k in ("source_id", "label", "url") if w.details.get(k))
            anomalies.record(s, w.kind, w.details, municipality_id=mun.id, scrape_run_id=run_id,
                             dedupe_key=key or None)

        if not result.structure_ok or not result.announcements:
            run.status = RunStatus.FAILED
            run.error = "Unexpected page structure" if not result.structure_ok else "No announcement found"
            run.finished_at = utcnow()
            admin_messages += monitoring.handle_conditions(
                s, mun, {Condition.NO_ANNOUNCEMENTS: (True, {"error": run.error, "pages": result.pages_read})}
            )
            items: list[NormalizedAnnouncement] = []
        else:
            items = []
            for raw in result.announcements:
                try:
                    items.append(normalize_announcement(raw))
                except Exception as exc:  # isolate broken items (spec §4.8)
                    log.exception("Normalisation failed for %s", raw.source_id)
                    anomalies.record(s, AnomalyKind.ITEM_ERROR, {"source_id": raw.source_id, "error": str(exc)},
                                     municipality_id=mun.id, scrape_run_id=run_id,
                                     dedupe_key=f"{raw.source_id}:{exc}")
            engine = ChangeEngine(
                s, mun, run, utcnow(),
                reference_date=reference_date,
                complete=result.complete and not suppress_alerts,
                initial=initial,
                suppress_alerts=suppress_alerts,
                breakers=_breakers(),
            )
            changes = engine.apply(items)
            created_ids = changes.created_ids
            held = changes.breaker == Breaker.NEW_FLOOD

            run.found = len(items)
            run.created = len(changes.created_ids)
            run.updated = len(changes.updated_ids)
            run.removed = len(changes.removed_ids)
            run.breaker_tripped = changes.breaker
            run.complete = result.complete
            run.status = RunStatus.PARTIAL if result.error else RunStatus.SUCCESS
            run.error = result.error
            run.warnings = [{"kind": w.kind, **{k: v for k, v in w.details.items() if k != "html"}}
                            for w in result.warnings][:200]
            run.finished_at = utcnow()

            if changes.breaker:
                anomalies.record(s, AnomalyKind.BREAKER, {"breaker": changes.breaker, "created": run.created,
                                                "removal_candidates": run.removed},
                                 municipality_id=mun.id, scrape_run_id=run_id)

            conditions: dict[Condition, tuple[bool, dict]] = {
                Condition.RUN_FAILED: (bool(result.error), {"error": result.error} if result.error else {}),
                Condition.NO_ANNOUNCEMENTS: (False, {}),
            }
            if not suppress_alerts:
                conditions[Condition.NEW_FLOOD] = (held, {"created": run.created})
            if result.complete:
                prev = s.scalar(
                    select(ScrapeRun.found)
                    .where(ScrapeRun.municipality_id == mun.id, ScrapeRun.id != run_id,
                           ScrapeRun.complete.is_(True), ScrapeRun.status == RunStatus.SUCCESS)
                    .order_by(ScrapeRun.id.desc())
                    .limit(1)
                )
                drop = bool(prev) and len(items) < 0.5 * prev
                conditions[Condition.COUNT_DROP] = (drop, {"previous": prev, "now": len(items)} if drop else {})
                conditions[Condition.REMOVAL_FLOOD] = (changes.breaker == Breaker.REMOVAL_FLOOD, {})
            admin_messages += monitoring.handle_conditions(s, mun, conditions)
            log.info(
                "Run %s: %d found, %d new, %d updated, %d removed, breaker=%s",
                run_id, run.found, run.created, run.updated, run.removed, changes.breaker,
            )

    if items:
        with session_scope() as s:
            gained = geocode_pending(s, geocoder)
        progress.current().step("notifying")
        with session_scope() as s:
            if not suppress_alerts:
                for ann_id in dict.fromkeys(created_ids + gained):
                    ann = s.get(Announcement, ann_id)
                    if ann is not None:
                        evaluate_announcement(s, ann, held=held and ann_id in created_ids)
            run = s.get(ScrapeRun, run_id)
            admin_messages.append(monitoring.anomaly_digest(s, run.municipality, run_id))

    _send_admin(admin_messages)
    if dispatch:
        dispatch_pending()


def reprocess(code: str, geocoder: Nominatim | None = None) -> int | None:
    """Re-run normalisation on the latest archived pages, without contacting the site nor alerting."""
    lock = _locks[code]
    if not lock.acquire(blocking=False):
        return None
    try:
        with session_scope() as s:
            mun = s.scalar(select(Municipality).where(Municipality.code == code))
            if mun is None:
                return None
            last_run_id = s.scalar(
                select(ScrapePage.scrape_run_id)
                .join(ScrapeRun)
                .where(ScrapeRun.municipality_id == mun.id)
                .order_by(ScrapePage.scrape_run_id.desc())
                .limit(1)
            )
            if last_run_id is None:
                return None
            urls = s.execute(
                select(ScrapePage.url, ScrapePage.fetched_at)
                .where(ScrapePage.scrape_run_id == last_run_id)
                .order_by(ScrapePage.page_index)
            ).all()
            run = ScrapeRun(municipality_id=mun.id, mode=RunMode.REPROCESS, trigger=RunTrigger.MANUAL,
                            status=RunStatus.RUNNING)
            s.add(run)
            s.flush()
            run_id, connector_code = run.id, mun.connector_code
        prog = _start_progress(run_id, code, RunMode.REPROCESS)
        try:
            log.info("Reprocessing the pages archived by run %s", last_run_id)
            return _reprocess(run_id, connector_code, urls, geocoder)
        finally:
            _finish_progress(prog)
    finally:
        lock.release()


def _reprocess(run_id: int, connector_code: str, urls: list, geocoder: Nominatim | None) -> int:
    pages: list[FetchedPage] = []
    for url, fetched_at in urls:
        cached = cache_lookup(url)
        if cached:
            pages.append(FetchedPage(url=url, status=200, body=cached[2], fetched_at=fetched_at,
                                     etag=cached[0], last_modified=cached[1]))
    connector = get_connector(connector_code)
    result = connector.parse(pages, complete=False)
    ref = pages[0].fetched_at.date() if pages else None
    process_result(run_id, result, initial=False, suppress_alerts=True, reference_date=ref,
                   geocoder=geocoder, dispatch=False)
    return run_id


def geocode_retry_job(geocoder: Nominatim | None = None, dispatch: bool = True) -> None:
    """Geocode pending addresses and retry failed ones; radius alerts are re-evaluated for
    announcements that gain a point."""
    with session_scope() as s:
        gained = geocode_pending(s, geocoder)
    if gained:
        progress.current().step("notifying")
        with session_scope() as s:
            for ann_id in gained:
                ann = s.get(Announcement, ann_id)
                if ann is not None:
                    evaluate_announcement(s, ann)
        if dispatch:
            dispatch_pending()


def cleanup_archive() -> int:
    """Delete archived pages past the retention period, keeping the latest body of each URL."""
    days = int(settings.get("scraping.archive_retention_days"))
    cutoff = utcnow() - timedelta(days=days)
    with session_scope() as s:
        keep = set(
            s.scalars(
                select(func.max(ScrapePage.id)).where(ScrapePage.content_gzip.is_not(None)).group_by(ScrapePage.url)
            )
        )
        stmt = delete(ScrapePage).where(ScrapePage.fetched_at < cutoff)
        if keep:
            stmt = stmt.where(ScrapePage.id.not_in(keep))
        result = s.execute(stmt)
        return result.rowcount or 0
