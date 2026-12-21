# Urban Project Watcher

Self-hosted app that scrapes municipal urban planning announcements, maps them and sends alerts. See `README.md` for usage and layout.

## Reference documents
- `specification.md` (French) is the source of truth for behaviour. Check it before changing features, and update it when a decision changes.
- `user-spec.md` is the original request: leave it untouched.

## Conventions
- Code, comments, docstrings and README are in English. The UI defaults to English, with a full French translation.
- Run tests with `python -m pytest`. Parser tests use the saved pages in `tests/fixtures/`, never the live site.
- Dependencies are locked in `uv.lock`: after changing them in `pyproject.toml`, run `uv lock` and keep both files in the same change.
- Columns with a fixed set of values use the `StrEnum`s in `upw/models.py`; anomaly kinds are listed once in `upw/anomalies.py`, settings (with their labels) in `upw/settings.py`.
- Web routes start background work with `scheduler.run_now(...)`, never with their own threads.

## Translations
- Mark every UI string: `_()` in templates; `tr()`, `gettext()` or `N_()` in Python. Babel cannot extract `get_translator(...)("text")`, so assign the translator to `tr` first.
- Add each new string to `upw/translations/fr/LC_MESSAGES/messages.po`. `tests/test_i18n.py` fails on any missing translation.

## Database
- After changing `upw/models.py`, generate a migration with `python -m upw.migrate "describe the change"` and review it. Migrations run automatically at startup.

## Connectors
- A connector (`upw/connectors/<code>.py`) only fetches pages and parses them into `RawAnnouncement`s. Normalisation, change detection, geocoding and alerts are shared and stay out of connectors.
- `parse()` must work on archived pages, so that data can be reprocessed.
- Parsing must be tolerant: report problems as `SourceWarning`s and do not raise.

## Scraping etiquette
- Keep the explicit User-Agent, the robots.txt crawl delay, conditional requests, and the Nominatim limit of 1 request per second.
- Do not add anything that disguises the scraper or works around a site's restrictions.

## Workflow
- Do not commit unless asked.
