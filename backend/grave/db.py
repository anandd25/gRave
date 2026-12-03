"""Storage shared by accounts and the sound library.

Supabase (Data API) when SUPABASE_URL and SUPABASE_SECRET_KEY are set in backend/.env,
otherwise small JSON files in backend/cache/. Only the backend touches the database;
the browser never sees the secret key.
"""
import json
import os
import re
import threading
from pathlib import Path

import httpx

from .llm import load_dotenv, tls

CACHE = Path(__file__).resolve().parent.parent / "cache"
TIMEOUT = 15.0
lock = threading.Lock()  # guards the local JSON files


class StoreError(ValueError):
    """The store refused the request or could not be reached."""

    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class Conflict(StoreError):
    """A unique value (e.g. a username) already exists."""

    def __init__(self, message: str):
        super().__init__(message, 409)


def supabase() -> tuple[str, str] | None:
    load_dotenv()
    url = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
    key = (os.environ.get("SUPABASE_SECRET_KEY") or os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
           or os.environ.get("SUPABASE_KEY") or "").strip()
    if not url or not key:
        return None
    url = url.strip("\"'")
    # Accept the REST address some Supabase pages show (https://x.supabase.co/rest/v1/) too.
    url = re.sub(r"/rest/v1/?$", "", url).rstrip("/")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+", url):
        raise StoreError("SUPABASE_URL must look like https://<project>.supabase.co (no path).")
    return url, key


def storage_name() -> str:
    try:
        return "supabase" if supabase() else "local"
    except StoreError:
        return "local"


def _headers(key: str) -> dict:
    h = {"apikey": key, "Content-Type": "application/json", "Prefer": "return=representation"}
    if key.startswith("eyJ"):  # legacy service_role JWT; new sb_secret_ keys go in apikey only
        h["Authorization"] = f"Bearer {key}"
    return h


def sb(method: str, path: str, **kw) -> list:
    """Call the Supabase Data API. `path` is "<table>?<query>"."""
    url, key = supabase()
    table = path.split("?", 1)[0]
    try:
        r = httpx.request(method, f"{url}/rest/v1/{path}", headers=_headers(key), timeout=TIMEOUT, verify=tls(), **kw)
    except httpx.HTTPError as e:
        raise StoreError(f"Could not reach Supabase ({type(e).__name__}).") from None
    if r.status_code in (401, 403):
        raise StoreError("Supabase rejected the key. Use the secret key (sb_secret_...) in SUPABASE_SECRET_KEY.")
    if "PGRST205" in r.text or "42P01" in r.text or r.status_code == 404:
        raise StoreError(f"Supabase has no '{table}' table yet. Run backend/supabase/schema.sql in the SQL editor.")
    if "42703" in r.text:  # undefined column: an older schema
        raise StoreError("Your Supabase tables are from an older version. Run backend/supabase/schema.sql again.")
    if r.status_code == 409 or "23505" in r.text:
        raise Conflict("That value is already taken.")
    if r.status_code >= 400:
        raise StoreError(f"Supabase returned {r.status_code}: {r.text[:200]}")
    return r.json() if r.text else []


def local_read(name: str) -> list[dict]:
    try:
        data = json.loads((CACHE / name).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def local_write(name: str, rows: list[dict]) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    path = CACHE / name
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
