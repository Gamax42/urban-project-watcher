# Urban Project Watcher

Urban Project Watcher follows the urban planning announcements that municipalities publish: building permits, public inquiries, and so on. It keeps a full history of them, shows them on a map, and notifies you when a new project appears near a place you care about.

It is a small self-hosted web application. It runs in Docker, with the usual conventions of self-hosted applications: one `/config` volume, `PUID`/`PGID`, a configurable URL base, and direct HTTP on the LAN or HTTPS behind a reverse proxy.

Supported municipalities: **Liège** (Belgium). Each municipality is handled by a separate connector, so more can be added.

## Features

- **Collection**:
  - a quick scrape reads the first page every few hours to catch new announcements;
  - a full scrape reads every page once a day to detect changes and removals.
  - The site's `robots.txt` crawl delay is respected, and conditional requests (`ETag` / `Last-Modified`) are used.
- **History**: every version of an announcement is kept.
  - Announcements removed from the site stay available.
  - Republications and corrections by the municipality are detected.
- **List and map**:
  - filters by address, subject, dates, ongoing inquiries and locality;
  - an OpenStreetMap map with clustering.
- **Alerts**: each alert is either an address text such as "rue de Brumeval", or a radius around a point. An alert only fires for announcements detected after it was created.
- **Notification channels**: email over SMTP (Gmail works with an app password) and Discord webhooks.
- **Robustness to source errors**:
  - tolerant parsing;
  - automatic correction of obvious date typos;
  - safety breakers when unusually many announcements appear or disappear;
  - an archive of raw pages, so data can be reprocessed after a parser fix;
  - manual corrections by administrators;
  - an *Anomalies* page.
- **Accounts**: administrators and users, with a first-run setup page.
- **Monitoring**: administrators are notified when collection fails or the site structure changes, and again when things are back to normal.
- **Backups**: daily backups of the database, with restore from the web interface.
- **Languages**: English (default) and French.

## Installation

You need Docker with Docker Compose, on an amd64 (x86-64) machine. The image is published on the [GitHub Container Registry](https://github.com/Gamax42/urban-project-watcher/pkgs/container/urban-project-watcher), so there is no need to download the source code.

1. Create a folder for the application, and save this file in it as `docker-compose.yml`:

   ```yaml
   services:
     urban-project-watcher:
       image: ghcr.io/gamax42/urban-project-watcher:latest
       container_name: urban-project-watcher
       restart: unless-stopped
       environment:
         - PUID=1000      # user that owns ./config: run `id` to find yours
         - PGID=1000      # group of that user
         - UMASK=022
         - TZ=Europe/Brussels
       volumes:
         - ./config:/config
       ports:
         - "8785:8785"
   ```

2. Adapt it:
   - `PUID` / `PGID`: the user and group that should own the data. Run `id` to find yours;
   - `TZ`: your timezone;
   - `ports`: to use another port, change the first number only, e.g. `"9000:8785"`.
3. In that folder, start the application:

   ```sh
   docker compose up -d
   ```

4. Open `http://<server-ip>:8785` and create the administrator account.

The first full scrape imports the existing announcements without sending any alert.

If something goes wrong, look at the logs with `docker compose logs -f`.

### Updating

```sh
docker compose pull
docker compose up -d
```

The database is migrated automatically at startup.

The `latest` tag follows the `main` branch. To stay on a given release, replace `latest` with its version number, when one has been published.

### Data and backups

`/config` contains:

- the SQLite database (`upw.db`);
- the session secret key (`secret.key`);
- the logs (`logs/`);
- the backups (`backups/`).

Back up this folder to back up everything.

Keep `restart: unless-stopped`. Restoring a backup from the web interface stops the application so that the restore can be applied at the next start.

### HTTPS behind a reverse proxy

Point the reverse proxy at `http://<server-ip>:8785`. It must send the `X-Forwarded-For` and `X-Forwarded-Proto` headers.

Then, in **Settings → General**, set the **External URL** to `https://urbanisme.example.org`. Notifications use it to link to announcements.

The application stays reachable over plain HTTP on the LAN. Session cookies are marked `Secure` only when the request arrived over HTTPS. Only `X-Forwarded-*` headers from **trusted proxies** are honoured. By default these are the loopback and the Docker networks (`172.16.0.0/12`), which covers a proxy running on the same host. If your proxy runs elsewhere, add its address.

To serve the application under a sub-path such as `https://example.org/urbanisme`, set the **URL base** to `/urbanisme` and restart.

## Configuration

All settings are edited in the web interface (**Administration → Settings**) and stored in the database.

Any setting can also be forced by an environment variable named `UPW__<SECTION>__<KEY>`. The interface then shows that setting as read-only. Examples:

| Variable | Default | Meaning |
|---|---|---|
| `UPW__SERVER__PORT` | `8785` | Listening port (adapt the port mapping). |
| `UPW__SERVER__URL_BASE` | *(empty)* | Sub-path, e.g. `/urbanisme`. |
| `UPW__SERVER__EXTERNAL_URL` | *(empty)* | Public URL used in notification links. |
| `UPW__SERVER__TRUSTED_PROXIES` | loopback, Docker networks | Comma-separated networks whose `X-Forwarded-*` headers are trusted. |
| `UPW__SECURITY__AUTH_MODE` | `always` | `disabled_for_local` lets LAN clients in as the first administrator. |
| `UPW__GENERAL__DEFAULT_LOCALE` | `en` | `en` or `fr`. |
| `UPW__SCRAPING__QUICK_INTERVAL_HOURS` | `6` | Quick scrape interval. |
| `UPW__SCRAPING__FULL_ENABLED` | `true` | Disable to read only the first page (no pagination). |
| `UPW__SCRAPING__FULL_INTERVAL_HOURS` | `24` | Full scrape interval. |
| `UPW__EMAIL__HOST` / `_PORT` / `_SECURITY` / `_USERNAME` / `_PASSWORD` / `_FROM_ADDRESS` | Gmail defaults | SMTP server. |
| `UPW__SYSTEM__LOG_LEVEL` | `info` | `info`, `debug` or `trace`. |

Other environment variables:

- `PUID`, `PGID` and `UMASK` set the user, group and file mode the application runs with.
- `TZ` sets the display timezone.
- `UPW_CONFIG_DIR` sets the data directory. It defaults to `/config`, or `./config` outside Docker.

### Email with Gmail

1. Turn on 2-Step Verification on the Google account.
2. Create an **app password**: Google Account → Security → App passwords.
3. In **Settings → Email**, enter:
   - server: `smtp.gmail.com`;
   - port: `587`;
   - encryption: `STARTTLS`;
   - user: the Gmail address;
   - password: the app password.
4. Click **Send a test email to me**.

Each user then adds their own email channel under **My account → Channels**.

### Discord

In Discord, open the settings of the channel that should receive alerts and go to **Integrations → Webhooks → New webhook**. Copy the webhook URL and add it as a Discord channel in Urban Project Watcher. A test message is sent to check it.

## Development

Dependencies are locked in `uv.lock`, so that every build installs the same versions. With [uv](https://docs.astral.sh/uv/), the commands below create the virtual environment with the locked versions and the development dependencies, start the application, and run the tests:

```sh
uv sync
uv run python -m upw                    # http://localhost:8785, data in ./config
uv run python -m pytest
```

After changing the dependencies in `pyproject.toml`, run `uv lock` and commit `uv.lock` with the change. `uv lock --upgrade` moves every dependency to its latest allowed version.

`python -m upw --dev` restarts the application when a Python or translation file changes. Templates, CSS and JavaScript changes only need a page refresh. `--no-scheduler` starts the web interface without any scheduled task.

To build and run the Docker image from the source code:

```sh
docker build -t urban-project-watcher:dev .
docker run --rm -p 8785:8785 -v "$PWD/config:/config" urban-project-watcher:dev
```

### Publishing the image

`.github/workflows/docker.yml` runs the tests, builds the image, checks that it starts, and publishes it to `ghcr.io/gamax42/urban-project-watcher`:

- a push to `main` updates `latest`;
- a tag such as `v0.2.0` publishes `0.2.0` and `0.2`. Set the same version in `pyproject.toml` and `upw/__init__.py` first;
- a pull request is tested and built, but not published.

### Project layout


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

### Database changes

Change `upw/models.py`, then generate a migration. The command below migrates `./config/upw.db` to the latest revision, compares it with the models, and writes a new file to `upw/migrations/versions/`:

```sh
.venv/bin/python -m upw.migrate "describe the change"
```

### Translations

Source strings are written in English and marked with `_()` in templates, and with `tr()`, `gettext()` or `N_()` in Python. To find new strings:

```sh
.venv/bin/pybabel extract -F babel.cfg -k N_ -k tr -k ngettext:1,2 --no-location -o messages.pot .
.venv/bin/pybabel update -i messages.pot -d upw/translations -D messages --no-fuzzy-matching
```

Then translate the new entries in `upw/translations/fr/LC_MESSAGES/messages.po`. No compilation step is needed. `tests/test_i18n.py` fails if a string is missing from a catalogue.

To add a language, create `upw/translations/<code>/LC_MESSAGES/messages.po` (`pybabel init -l <code> ...`) and add the code to `LOCALES` in `upw/i18n.py`.

### Adding a municipality

1. Create `upw/connectors/<code>.py` with a class implementing the `Connector` protocol from `upw/connectors/base.py`:
   - `code`, `name`, `city`, `list_url`, `default_crawl_delay`;
   - `bbox`, the territory's bounding box, used to keep geocoding results inside the municipality;
   - `fetch(mode, fetcher)`, which reads the first page (`quick`) or every page (`full`) through the polite fetcher;
   - `parse(pages, complete)`, which turns pages into `RawAnnouncement` objects and reports problems as `SourceWarning`. It must work on archived pages so that data can be reprocessed.
2. Register it in `upw/connectors/__init__.py`.
3. Save copies of real pages under `tests/fixtures/` and add parser tests.

Connectors only extract data. Normalisation, change detection, geocoding and alerts are shared.

## Etiquette

The scraper identifies itself with an explicit `User-Agent`. It follows the crawl delay in `robots.txt` and sends conditional requests. Geocoding uses the public Nominatim service at no more than one request per second, with a permanent cache. Please keep these defaults.

## License

Copyright (C) 2026 Gamax42

Urban Project Watcher is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. It comes with no warranty. See [LICENSE](LICENSE) for the full text.

The libraries in `upw/web/static/vendor/` (Leaflet, Leaflet.markercluster, htmx and Pico CSS) keep their own licenses.
