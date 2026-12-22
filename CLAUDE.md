# Urban Project Watcher

Self-hosted app that scrapes municipal urban planning announcements, maps them and sends alerts. `README.md` is the user guide (installation, configuration); development notes are here.

## Reference documents
- `specification.md` (French) is the source of truth for behaviour. Check it before changing features, and update it when a decision changes.
- `user-spec.md` is the original request: leave it untouched.
- `README.md` is written for people who install and run the app. Keep developer details out of it.

## Development commands
```sh
uv sync                                  # virtual environment with locked and dev dependencies
uv run python -m upw                     # http://localhost:8785, data in ./config
uv run python -m upw --dev               # restart on Python or translation changes
uv run python -m upw --no-scheduler      # web interface only, no scheduled task
uv run python -m pytest
docker build -t urban-project-watcher:dev .
docker run --rm -p 8785:8785 -v "$PWD/config:/config" urban-project-watcher:dev
```
Templates, CSS and JavaScript changes only need a page refresh.

## Project layout
```
upw/
  connectors/     one module per municipality (fetch + parse into RawAnnouncement)
  normalize/      text, address, date and file number normalisation, and of whole announcements
  scraping/       pipeline (fetch → normalise → change detection → geocoding → alerts)
  alerts/         alert matching, delivery and notifiers (email, Discord)
  web/            FastAPI app, routes (admin/ for the administration), templates, static files
  migrations/     Alembic migrations, applied automatically at startup
  translations/   gettext catalogues (.po, compiled in memory at startup)
  models.py       database models, and the enums of their status columns
  settings.py     setting definitions with their labels, stored in the database
  anomalies.py    anomaly kinds (labels, digest) and recording
  corrections.py  manual corrections by administrators
  geocoding.py    Nominatim client and geocoding passes
  monitoring.py   run conditions and administrator notifications
  scheduler.py    scheduled tasks, and `run_now` for background work started from the web
  progress.py     live progress and log of scrape runs
tests/            unit and end-to-end tests, with saved copies of the Liège pages
```

## Conventions
- Code, comments, docstrings and README are in English. The UI defaults to English, with a full French translation.
- Run tests with `python -m pytest`. Parser tests use the saved pages in `tests/fixtures/`, never the live site.
- Dependencies are locked in `uv.lock`: after changing them in `pyproject.toml`, run `uv lock` and keep both files in the same change. `uv lock --upgrade` moves every dependency to its latest allowed version.
- Columns with a fixed set of values use the `StrEnum`s in `upw/models.py`; anomaly kinds are listed once in `upw/anomalies.py`, settings (with their labels) in `upw/settings.py`.
- Web routes start background work with `scheduler.run_now(...)`, never with their own threads.

## Translations
- Mark every UI string: `_()` in templates; `tr()`, `gettext()` or `N_()` in Python. Babel cannot extract `get_translator(...)("text")`, so assign the translator to `tr` first.
- Add each new string to `upw/translations/fr/LC_MESSAGES/messages.po`. `tests/test_i18n.py` fails on any missing translation. No compilation step is needed.
- To find new strings:
  ```sh
  uv run pybabel extract -F babel.cfg -k N_ -k tr -k ngettext:1,2 --no-location -o messages.pot .
  uv run pybabel update -i messages.pot -d upw/translations -D messages --no-fuzzy-matching
  ```
- To add a language: create `upw/translations/<code>/LC_MESSAGES/messages.po` (`pybabel init -l <code> ...`) and add the code to `LOCALES` in `upw/i18n.py`.

## Database
- After changing `upw/models.py`, generate a migration with `uv run python -m upw.migrate "describe the change"` and review it. The command migrates `./config/upw.db` to the latest revision, compares it with the models, and writes a new file to `upw/migrations/versions/`. Migrations run automatically at startup.

## Connectors
- A connector (`upw/connectors/<code>.py`) only fetches pages and parses them into `RawAnnouncement`s. Normalisation, change detection, geocoding and alerts are shared and stay out of connectors.
- It implements the `Connector` protocol from `upw/connectors/base.py`:
  - `code`, `name`, `city`, `list_url`, `default_crawl_delay`;
  - `bbox`, the territory's bounding box, used to keep geocoding results inside the municipality;
  - `fetch(mode, fetcher)`, which reads the first page (`quick`) or every page (`full`) through the polite fetcher;
  - `parse(pages, complete)`, which turns pages into `RawAnnouncement`s.
- Register it in `upw/connectors/__init__.py`, save copies of real pages under `tests/fixtures/` and add parser tests.
- `parse()` must work on archived pages, so that data can be reprocessed.
- Parsing must be tolerant: report problems as `SourceWarning`s and do not raise.

## Scraping etiquette
- Keep the explicit User-Agent, the robots.txt crawl delay, conditional requests, and the Nominatim limit of 1 request per second.
- Do not add anything that disguises the scraper or works around a site's restrictions.

## Releases and Docker image
- `.github/workflows/docker.yml` runs the tests, builds the image, checks that it starts, and publishes it to `ghcr.io/gamax42/urban-project-watcher`:
  - push to `main` → `edge` and `sha-<commit>`;
  - tag `vX.Y.Z` → `X.Y.Z`, `X.Y` and `latest` (a pre-release tag such as `v0.3.0-rc.1` publishes only `0.3.0-rc.1`);
  - pull request → tested and built, not published.
- To release: set the same version in `pyproject.toml` and `upw/__init__.py`, run `uv lock`, commit, check the `edge` image, then `git tag vX.Y.Z` and `git push origin vX.Y.Z`.

## Workflow
- Do not commit unless asked.
