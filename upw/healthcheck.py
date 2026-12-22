"""Docker HEALTHCHECK: query /ping on the configured port."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import urllib.request

from upw.paths import db_path
from upw.settings import env_name


def configured(key: str, default):
    env = os.environ.get(env_name(key))
    if env:
        return env
    try:
        conn = sqlite3.connect(f"file:{db_path()}?mode=ro", uri=True, timeout=5)
        try:
            row = conn.execute("SELECT value FROM setting WHERE key = ?", (key,)).fetchone()
        finally:
            conn.close()
        if row and row[0] is not None:
            value = row[0]
            return json.loads(value) if isinstance(value, (str, bytes)) else value
    except (sqlite3.Error, ValueError):
        pass
    return default


def main() -> int:
    port = int(configured("server.port", 8785))
    base = str(configured("server.url_base", "") or "").strip().strip("/")
    path = f"/{base}/ping" if base else "/ping"
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as resp:
            return 0 if resp.status == 200 else 1
    except Exception:
        return 1


if __name__ == "__main__":
    sys.exit(main())
