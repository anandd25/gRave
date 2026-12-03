"""Username + password accounts with signed session cookies.

- Passwords are hashed with scrypt (memory-hard, standard library) and a random salt.
- Sessions are an HMAC-signed token in an HttpOnly cookie, valid for SESSION_DAYS.
  The signing secret comes from GRAVE_SESSION_SECRET, or is generated once and kept
  in backend/cache/session_secret (gitignored).
- Repeated failed logins for the same username or address are slowed down.
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import time
import uuid

from . import db
from .llm import load_dotenv

COOKIE = "grave_session"
SESSION_DAYS = 7
USERNAME_RE = re.compile(r"[a-z0-9_.-]{3,24}")
MIN_PASSWORD, MAX_PASSWORD = 8, 128
SCRYPT = {"n": 2 ** 14, "r": 8, "p": 1, "dklen": 32}
MAX_FAILURES, FAILURE_WINDOW = 8, 600  # 8 wrong passwords per 10 minutes
USERS_FILE = "users.json"

_failures: dict[str, list[float]] = {}


class AuthError(ValueError):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


# ---- passwords -------------------------------------------------------------------

def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, **SCRYPT)
    return f"scrypt${SCRYPT['n']}${SCRYPT['r']}${SCRYPT['p']}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        expected = _unb64(digest)
        got = hashlib.scrypt(password.encode(), salt=_unb64(salt), n=int(n), r=int(r), p=int(p), dklen=len(expected))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(got, expected)


_DUMMY_HASH = hash_password(secrets.token_hex(8))  # so unknown usernames take as long as wrong passwords


# ---- validation -------------------------------------------------------------------

def clean_username(raw) -> str:
    name = raw.strip().lower() if isinstance(raw, str) else ""
    if not USERNAME_RE.fullmatch(name):
        raise AuthError("Usernames are 3-24 characters: letters, numbers, dots, dashes or underscores.")
    return name


def check_password(raw) -> str:
    if not isinstance(raw, str) or not MIN_PASSWORD <= len(raw) <= MAX_PASSWORD:
        raise AuthError(f"Passwords must be {MIN_PASSWORD}-{MAX_PASSWORD} characters.")
    return raw


# ---- user store ---------------------------------------------------------------------

def _find(username: str) -> dict | None:
    if db.supabase():
        rows = db.sb("GET", f"app_users?select=id,username,password_hash&username=eq.{username}&limit=1")
        return rows[0] if rows else None
    with db.lock:
        return next((u for u in db.local_read(USERS_FILE) if u.get("username") == username), None)


def _insert(username: str, password_hash: str) -> dict:
    if db.supabase():
        try:
            rows = db.sb("POST", "app_users", json={"username": username, "password_hash": password_hash})
        except db.Conflict:
            raise AuthError("That username is taken.", 409) from None
        return rows[0]
    with db.lock:
        users = db.local_read(USERS_FILE)
        if any(u.get("username") == username for u in users):
            raise AuthError("That username is taken.", 409)
        row = {"id": str(uuid.uuid4()), "username": username, "password_hash": password_hash,
               "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        users.append(row)
        db.local_write(USERS_FILE, users)
        return row


def signup(username, password) -> dict:
    name = clean_username(username)
    pw = check_password(password)
    row = _insert(name, hash_password(pw))
    return {"id": str(row["id"]), "username": row["username"]}


def _throttle_keys(username: str, client: str) -> list[str]:
    return [f"u:{username}", f"c:{client}"]


def _too_many(keys: list[str]) -> bool:
    now = time.time()
    for k in keys:
        _failures[k] = [t for t in _failures.get(k, []) if now - t < FAILURE_WINDOW]
        if len(_failures[k]) >= MAX_FAILURES:
            return True
    return False


def login(username, password, client: str = "") -> dict:
    name = username.strip().lower() if isinstance(username, str) else ""
    keys = _throttle_keys(name, client)
    if _too_many(keys):
        raise AuthError("Too many wrong passwords. Wait a few minutes and try again.", 429)
    user = _find(name) if USERNAME_RE.fullmatch(name) else None
    ok = verify_password(password if isinstance(password, str) else "", user["password_hash"] if user else _DUMMY_HASH)
    if not (user and ok):
        for k in keys:
            _failures.setdefault(k, []).append(time.time())
        raise AuthError("Wrong username or password.", 401)
    for k in keys:
        _failures.pop(k, None)
    return {"id": str(user["id"]), "username": user["username"]}


# ---- sessions -----------------------------------------------------------------------

def _secret() -> bytes:
    load_dotenv()
    env = os.environ.get("GRAVE_SESSION_SECRET", "").strip()
    if len(env) >= 32:
        return env.encode()
    path = db.CACHE / "session_secret"
    with db.lock:
        try:
            value = path.read_text(encoding="utf-8").strip()
        except OSError:
            value = ""
        if len(value) < 32:
            value = secrets.token_urlsafe(48)
            db.CACHE.mkdir(parents=True, exist_ok=True)
            path.write_text(value, encoding="utf-8")
    return value.encode()


def make_token(user: dict) -> str:
    body = _b64(json.dumps({"uid": user["id"], "un": user["username"],
                            "exp": int(time.time()) + SESSION_DAYS * 86400}).encode())
    sig = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def read_token(token: str | None) -> dict | None:
    """The signed-in user for a session token, or None if missing, forged or expired."""
    if not token or token.count(".") != 1:
        return None
    body, sig = token.split(".")
    expected = _b64(hmac.new(_secret(), body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(sig, expected):
        return None
    try:
        data = json.loads(_unb64(body))
    except ValueError:
        return None
    if not isinstance(data, dict) or data.get("exp", 0) < time.time():
        return None
    return {"id": str(data["uid"]), "username": data["un"]}
