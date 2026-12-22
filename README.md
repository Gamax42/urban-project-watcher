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

The database is migrated automatically at startup. When a new version changes the database, a backup named `upw_backup_pre_migration_…` is made first, in `/config/backups/`.

Image tags:

- `latest`: the most recent release. This is the recommended tag.
- `0.2.0`, `0.2`: a given release, or the newest patch of a release line. Use one to choose when you upgrade.
- `edge`: the `main` branch, rebuilt on every change. It may contain unfinished work.
- `sha-<commit>`: one build of `main`, useful to go back to a known build.

Going back to an older version is not always possible: the database is migrated at startup, and an older version may not read a newer database. To go back, restore the `pre_migration` backup made by the upgrade (**Administration → System**), then switch to the older image.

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

```sh
uv sync
uv run python -m upw        # http://localhost:8785, data in ./config
uv run python -m pytest
```

Development notes (project layout, conventions, migrations, translations, adding a municipality, releases) are in [CLAUDE.md](CLAUDE.md). The expected behaviour is described in [specification.md](specification.md) (in French).

## Etiquette

The scraper identifies itself with an explicit `User-Agent`. It follows the crawl delay in `robots.txt` and sends conditional requests. Geocoding uses the public Nominatim service at no more than one request per second, with a permanent cache. Please keep these defaults.

## License

Copyright (C) 2026 Gamax42

Urban Project Watcher is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version. It comes with no warranty. See [LICENSE](LICENSE) for the full text.

The libraries in `upw/web/static/vendor/` (Leaflet, Leaflet.markercluster, htmx and Pico CSS) keep their own licenses.
