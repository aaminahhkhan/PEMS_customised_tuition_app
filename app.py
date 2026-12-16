import os
from copy import deepcopy
from functools import wraps
import re
import gzip
import math
import hmac
import secrets
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from urllib.parse import urlparse
import requests
from requests.adapters import HTTPAdapter
from flask import Flask, render_template, request, jsonify, session, redirect, url_for, send_from_directory, g, abort, has_request_context
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import generate_password_hash, check_password_hash
import random, logging, json
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import base64
import hashlib
import ipaddress

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:
    Fernet = None
    InvalidToken = Exception

try:
    from pywebpush import webpush, WebPushException
except ImportError:
    webpush = None
    WebPushException = Exception

# Load local .env values for direct server startup.
_env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
if os.path.exists(_env_path):
    with open(_env_path) as _env_file:
        for _line in _env_file:
            _line = _line.strip()
            if _line and not _line.startswith('#') and '=' in _line:
                _key, _value = _line.split('=', 1)
                os.environ.setdefault(_key.strip(), _value.strip())

app = Flask(__name__)
STATIC_ASSET_VERSION = "20261216-parent-1"
_env_secret_key = os.environ.get("SECRET_KEY", "").strip()
if not _env_secret_key and os.environ.get("RENDER"):
    logging.warning(
        "SECRET_KEY is not set in Render Environment Variables! "
        "Set a fixed SECRET_KEY in Render Dashboard -> Environment so parent/staff sessions survive restarts and work across workers."
    )
app.secret_key = _env_secret_key or secrets.token_hex(32)
app.permanent_session_lifetime = timedelta(days=180)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(
    os.environ.get("RENDER") or os.environ.get("HTTPS_ONLY")
)
if os.environ.get("RENDER") or os.environ.get("HTTPS_ONLY"):
    app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip()
SUPABASE_KEY = os.environ.get("SUPABASE_KEY", "").strip()
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()
TEACHER_PASSWORD = os.environ.get("TEACHER_PASSWORD", "").strip()
VAPID_PUBLIC_KEY = os.environ.get("VAPID_PUBLIC_KEY", "").strip()
VAPID_PRIVATE_KEY = os.environ.get("VAPID_PRIVATE_KEY", "").strip()
PASSWORD_ENC_KEY = os.environ.get("PASSWORD_ENC_KEY", "").strip()
_raw_vapid_email = os.environ.get("VAPID_EMAIL", "mailto:support@pemsacademy.org").strip()
if _raw_vapid_email and "@" in _raw_vapid_email and not _raw_vapid_email.startswith(("mailto:", "https://", "http://")):
    _raw_vapid_email = f"mailto:{_raw_vapid_email}"
VAPID_EMAIL = _raw_vapid_email


def _parse_teacher_accounts(raw: str) -> dict:
    accounts = {}
    for entry in (raw or "").split(","):
        entry = entry.strip()
        if ":" in entry:
            name, pw = entry.split(":", 1)
            name, pw = name.strip(), pw.strip()
            if name and pw:
                accounts[name] = pw
    return accounts


TEACHER_ACCOUNTS = _parse_teacher_accounts(os.environ.get("TEACHER_ACCOUNTS", ""))


PKT_TZ = timezone(timedelta(hours=5))


def pkt_now():
    return datetime.now(PKT_TZ)


def pkt_today():
    return pkt_now().date()


def format_ordinal_day(day) -> str:
    n = int(day or 5)
    if 11 <= (n % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def get_headers():
    """Return Supabase auth headers with return=representation preference."""
    return {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": "application/json",
        "Prefer": "return=representation"
    }


_password_key_warning_logged = False
_password_schema_state = {
    "families": {"available": None, "checked_at": 0.0},
    "students": {"available": None, "checked_at": 0.0},
}


def _password_fernet():
    global _password_key_warning_logged
    if not PASSWORD_ENC_KEY or Fernet is None:
        if not _password_key_warning_logged:
            logging.warning("PASSWORD_ENC_KEY or cryptography is unavailable; password migration is disabled.")
            _password_key_warning_logged = True
        return None
    try:
        return Fernet(PASSWORD_ENC_KEY.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        if not _password_key_warning_logged:
            logging.warning("PASSWORD_ENC_KEY is invalid; password migration is disabled.")
            _password_key_warning_logged = True
        return None


def _password_storage_schema_can_be_tried(table):
    state = _password_schema_state[table]
    return state["available"] is not False or time.time() - state["checked_at"] >= 60


def _password_schema_missing(response):
    message = str(getattr(response, "text", "") or "").lower()
    return ("password_hash" in message or "password_encrypted" in message) and (
        "column" in message or "schema cache" in message or "does not exist" in message
    )


def _password_storage_payload(password, table):
    fernet = _password_fernet()
    if not fernet or not _password_storage_schema_can_be_tried(table):
        return None
    return {
        "password": "",
        "password_hash": generate_password_hash(str(password).upper()),
        "password_encrypted": fernet.encrypt(str(password).encode("utf-8")).decode("ascii"),
    }


def _password_from_record(record):
    plain = str(record.get("password") or "").strip()
    if plain:
        return plain
    encrypted = record.get("password_encrypted")
    fernet = _password_fernet() if encrypted else None
    if not fernet:
        return None
    try:
        return fernet.decrypt(str(encrypted).encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeEncodeError, UnicodeDecodeError):
        logging.warning("Could not decrypt a stored password; verify PASSWORD_ENC_KEY is the original key.")
        return None


def _parent_password_matches(record, provided_password):
    provided = str(provided_password or "").strip()
    if not provided or provided.upper() in WEAK_BANNED_PASSWORDS:
        return False
    stored_hash = record.get("password_hash")
    if stored_hash:
        try:
            if check_password_hash(stored_hash, provided.upper()):
                return True
        except (ValueError, TypeError):
            pass
    stored_plain = str(record.get("password") or "").strip()
    if stored_plain and hmac.compare_digest(provided.upper(), stored_plain.upper()):
        return True
    decrypted = _password_from_record(record)
    return bool(decrypted and hmac.compare_digest(provided.upper(), decrypted.upper()))


def _migrate_password_record(table, record, password=None):
    record_id = record.get("id")
    if not record_id:
        return False
    if record.get("password_hash") and record.get("password_encrypted") and not record.get("password"):
        return True
    fernet = _password_fernet()
    if not fernet or not _password_storage_schema_can_be_tried(table):
        return False
    clear_password = str(password or record.get("password") or "").strip()
    if not clear_password:
        clear_password = _password_from_record(record) or ""
    if not clear_password:
        return False

    encrypted = record.get("password_encrypted") or fernet.encrypt(clear_password.encode("utf-8")).decode("ascii")
    payload = {
        "password": "",
        "password_hash": record.get("password_hash") or generate_password_hash(clear_password.upper()),
        "password_encrypted": encrypted,
    }

    response = _sb_patch(
        f"{SUPABASE_URL}/rest/v1/{table}",
        headers=get_headers(),
        params={"id": f"eq.{record_id}"},
        json=payload,
        timeout=10,
    )
    state = _password_schema_state[table]
    state["checked_at"] = time.time()
    if response.ok:
        state["available"] = True
        record.update(payload)
        return True
    if _password_schema_missing(response):
        state["available"] = False
        logging.warning("Password storage columns are not installed for %s; legacy password storage remains active.", table)
    else:
        logging.warning("Could not migrate a password record in %s (HTTP %s).", table, getattr(response, "status_code", "unknown"))
    return False


_password_migration_lock = threading.Lock()
_password_migration_running = False


def _needs_password_migration(record):
    if not isinstance(record, dict) or not record.get("id"):
        return False
    has_material = bool(record.get("password") or record.get("password_encrypted"))
    missing_target = bool(record.get("password") or not (record.get("password_hash") and record.get("password_encrypted")))
    return has_material and missing_target


def _start_background_password_migration(items):
    global _password_migration_running
    if not items or app.config.get("TESTING") or not _password_fernet():
        return False
    with _password_migration_lock:
        if _password_migration_running:
            return False
        _password_migration_running = True

    def _run():
        global _password_migration_running
        try:
            for table, row in items:
                if _password_schema_state.get(table, {}).get("available") is False:
                    continue
                try:
                    _migrate_password_record(table, row)
                except Exception:
                    logging.warning("Background password migration error for %s.", table)
        finally:
            with _password_migration_lock:
                _password_migration_running = False

    try:
        threading.Thread(target=_run, daemon=True, name="password-migration").start()
    except Exception:
        with _password_migration_lock:
            _password_migration_running = False
        return False
    return True


def _admin_password_view(record):
    password = _password_from_record(record)
    record["password"] = password or ""
    record.pop("password_hash", None)
    record.pop("password_encrypted", None)
    if isinstance(record.get("students"), list):
        for student in record["students"]:
            _admin_password_view(student)
    return record


# Persistent HTTP session for Supabase connection reuse (avoids repeated TLS handshakes)
_http_session = requests.Session()
_http_adapter = HTTPAdapter(pool_connections=20, pool_maxsize=20)
_http_session.mount("https://", _http_adapter)
_http_session.mount("http://", _http_adapter)


def _sb_get(url, **kwargs):
    if app.config.get("TESTING"):
        return requests.get(url, **kwargs)
    kwargs.setdefault("timeout", 15)
    return _http_session.get(url, **kwargs)


def _sb_post(url, **kwargs):
    if app.config.get("TESTING"):
        return requests.post(url, **kwargs)
    kwargs.setdefault("timeout", 15)
    return _http_session.post(url, **kwargs)


def _sb_patch(url, **kwargs):
    if app.config.get("TESTING"):
        return requests.patch(url, **kwargs)
    kwargs.setdefault("timeout", 15)
    return _http_session.patch(url, **kwargs)


def _sb_delete(url, **kwargs):
    if app.config.get("TESTING"):
        return requests.delete(url, **kwargs)
    kwargs.setdefault("timeout", 15)
    return _http_session.delete(url, **kwargs)


def fetch_all(table, params=None, page_size=1000, max_pages=100):
    """Fetch every PostgREST page; return (rows, error) and fail rather than silently truncate."""
    rows = []
    base_params = dict(params or {})
    headers = get_headers()
    headers["Range-Unit"] = "items"
    for page in range(max_pages):
        start = page * page_size
        page_headers = {**headers, "Range": f"{start}-{start + page_size - 1}"}
        response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/{table}" + ("?" if base_params else ""),
            headers=page_headers,
            params=base_params,
        )
        if not response.ok:
            return None, response
        page_rows = response.json()
        if not isinstance(page_rows, list):
            return None, "Database returned an invalid list response."
        rows.extend(page_rows)
        if len(page_rows) < page_size:
            return rows, None
    logging.error("Pagination safety cap reached for table %s (%s pages).", table, max_pages)
    return None, "The result is too large to load safely. Narrow the date range or filters and try again."


# Short-lived in-memory TTL cache for rarely changing Supabase reads
_ttl_cache = {}
_ttl_cache_lock = threading.Lock()


def _cache_get(key):
    if app.config.get("TESTING"):
        return None
    with _ttl_cache_lock:
        entry = _ttl_cache.get(key)
        if entry and entry[1] > time.time():
            return entry[0]
        return None


def _cache_set(key, value, ttl_seconds=60):
    if app.config.get("TESTING"):
        return
    with _ttl_cache_lock:
        _ttl_cache[key] = (value, time.time() + ttl_seconds)


def _cache_invalidate(*keys):
    with _ttl_cache_lock:
        for k in keys:
            _ttl_cache.pop(k, None)


def get_cached_academy_settings(headers, timeout=15):
    cached = _cache_get("academy_settings")
    if cached is not None:
        return cached, True
    r_set = _sb_get(f"{SUPABASE_URL}/rest/v1/academy_settings?id=eq.1", headers=headers, timeout=timeout)
    if not r_set.ok:
        return None, False
    settings = r_set.json()[0] if r_set.json() else {"online_extra_fee": 100}
    _cache_set("academy_settings", settings, ttl_seconds=120)
    return settings, True


@app.context_processor
def inject_static_asset_version():
    return {"asset_version": STATIC_ASSET_VERSION}


@app.after_request
def optimize_response_headers_and_compression(response):
    """Add safe caching headers, security headers, and gzip-compress HTML/JSON/CSS/JS responses."""
    path = request.path or ""
    if path.startswith("/static/"):
        if request.args.get("v") == STATIC_ASSET_VERSION:
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        else:
            response.headers["Cache-Control"] = "public, max-age=86400"
    elif path.startswith("/api/"):
        response.headers["Cache-Control"] = "private, no-store"
        if request.method in ("POST", "PATCH", "DELETE") and response.status_code < 400:
            if path.startswith(("/api/students", "/api/families", "/api/admin/create-family-student", "/api/halls", "/api/teacher/edit-names")):
                _cache_invalidate("active_students_att")
            if path.startswith("/api/announcements"):
                _cache_invalidate("announcements_top30")
            if path.startswith("/api/settings"):
                _cache_invalidate("academy_settings")
    elif path != "/sw.js":
        response.headers["Cache-Control"] = "private, no-cache, must-revalidate"

    if path in ("/parent", "/portal") and response.status_code == 200:
        response.headers["X-Pems-Offline-Shell"] = "public"

    # Baseline browser security headers (100% compatible with existing sessions, Tailwind CDN, and PWA standalone mode)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault(
        "Content-Security-Policy",
        "frame-ancestors 'none'; base-uri 'self'; object-src 'none'",
    )
    supabase_origin = ""
    if SUPABASE_URL:
        parsed_supabase = urlparse(SUPABASE_URL)
        if parsed_supabase.scheme and parsed_supabase.netloc:
            supabase_origin = f"{parsed_supabase.scheme}://{parsed_supabase.netloc}"
    connect_origins = " ".join(filter(None, (
        "'self'",
        supabase_origin,
        "https://cdn.tailwindcss.com",
        "https://cdnjs.cloudflare.com",
        "https://graph.facebook.com",
        "https://api.twilio.com",
        "https://fcm.googleapis.com",
        "https://*.push.services.mozilla.com",
        "https://*.push.apple.com",
        "https://*.notify.windows.com",
    )))
    response.headers["Content-Security-Policy-Report-Only"] = "; ".join((
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' 'unsafe-eval' https://cdn.tailwindcss.com https://cdnjs.cloudflare.com",
        "style-src 'self' 'unsafe-inline' https://cdn.tailwindcss.com https://cdnjs.cloudflare.com",
        "img-src 'self' data: blob: https:",
        "font-src 'self' data: https://cdnjs.cloudflare.com https://fonts.gstatic.com",
        f"connect-src {connect_origins}",
        "manifest-src 'self'",
        "worker-src 'self' blob:",
        "form-action 'self'",
        "base-uri 'self'",
        "object-src 'none'",
        "frame-ancestors 'none'",
    ))

    if request.is_secure:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")

    if (
        not app.config.get("TESTING")
        and response.status_code == 200
        and not response.direct_passthrough
        and "Content-Encoding" not in response.headers
        and "gzip" in (request.headers.get("Accept-Encoding") or "").lower()
    ):
        ctype = (response.content_type or "").lower()
        if any(t in ctype for t in ("text/html", "application/json", "text/css", "javascript")):
            raw = response.get_data()
            if len(raw) >= 1024:
                compressed = gzip.compress(raw, compresslevel=5)
                response.set_data(compressed)
                response.headers["Content-Encoding"] = "gzip"
                response.headers["Content-Length"] = str(len(compressed))
                response.headers.add("Vary", "Accept-Encoding")
    return response


def _friendly_supabase_error(resp, fallback="Database request failed. Please try again."):
    """Translate raw Supabase REST error payloads into clean, user-friendly (message, status_code)."""
    status = getattr(resp, "status_code", 502) or 502
    code = ""
    raw_msg = ""
    try:
        body = resp.json()
        if isinstance(body, dict):
            code = str(body.get("code") or "").strip()
            raw_msg = str(body.get("message") or body.get("error") or "").strip()
    except Exception:
        raw_msg = (getattr(resp, "text", "") or "").strip()[:200]

    if status in (401, 403):
        return "Database authentication failed. Please verify SUPABASE_KEY in server settings.", 503
    if code == "42501":
        return "Database permission denied for this table. Please check service_role grants in Supabase.", 503
    if code == "23505":
        return "A record with this unique value already exists.", 409
    if code == "23503":
        return "This action references a related record that does not exist or is still linked.", 400
    if code in ("42P01", "PGRST205"):
        return "Required database table is missing. Please run the schema setup SQL in Supabase.", 500
    if status >= 500:
        return fallback, 502
    if raw_msg and not raw_msg.startswith("{") and not raw_msg.startswith("<"):
        return raw_msg, status
    return fallback, status


def _supabase_error_response(resp, fallback="Database request failed. Please try again."):
    msg, code = _friendly_supabase_error(resp, fallback=fallback)
    return jsonify({"error": msg}), code


@app.errorhandler(requests.exceptions.Timeout)
def _handle_upstream_timeout(err):
    logging.warning("Upstream request timed out: %s", err)
    if (request.path or "").startswith("/api/"):
        return jsonify({"error": "Database request timed out. Please try again."}), 504
    return "Service temporarily timed out. Please refresh and try again.", 504


@app.errorhandler(requests.exceptions.ConnectionError)
def _handle_upstream_connection_error(err):
    logging.warning("Upstream connection error: %s", err)
    if (request.path or "").startswith("/api/"):
        return jsonify({"error": "Could not reach the database server. Check your internet connection."}), 503
    return "Database connection unavailable. Please try again shortly.", 503


@app.errorhandler(requests.exceptions.RequestException)
def _handle_upstream_request_error(err):
    logging.warning("Upstream request error: %s", err)
    if (request.path or "").startswith("/api/"):
        return jsonify({"error": "Upstream database error. Please try again."}), 502
    return "Upstream service error. Please try again.", 502


@app.errorhandler(Exception)
def _handle_unexpected_exception(err):
    if isinstance(err, HTTPException):
        return err
    logging.exception("Unhandled error on %s", request.path)
    if (request.path or "").startswith("/api/"):
        return jsonify({"error": "An unexpected server error occurred. Please try again."}), 500
    return "An unexpected server error occurred. Please refresh and try again.", 500


def generate_password() -> str:
    """Generate a stronger 8-char readable password (e.g. K7M4-P9X2), easy to type or copy."""
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
    part1 = "".join(secrets.choice(alphabet) for _ in range(4))
    part2 = "".join(secrets.choice(alphabet) for _ in range(4))
    return f"{part1}-{part2}"


def generate_unique_family_password(headers=None) -> str:
    """Generate an 8-char readable password checked against existing family passwords in Supabase."""
    existing = set()
    if SUPABASE_URL and SUPABASE_KEY and not app.config.get("TESTING"):
        try:
            rows, error = fetch_all("families", {"select": "password"})
            if not error:
                existing = {
                    (row.get("password") or "").strip().upper()
                    for row in rows
                    if row.get("password")
                }
        except Exception:
            pass
    for _ in range(25):
        candidate = generate_password()
        if candidate.upper() not in existing:
            return candidate
    return generate_password()


_missing_staff_auth_warned = False


def _is_production_env():
    return bool(os.environ.get("RENDER") or os.environ.get("HTTPS_ONLY"))


def _auth_enabled():
    global _missing_staff_auth_warned
    if app.config.get("TESTING") and not app.config.get("ENFORCE_AUTH_IN_TESTS"):
        return False
    if ADMIN_PASSWORD or TEACHER_PASSWORD or TEACHER_ACCOUNTS:
        return True
    if _is_production_env() or app.config.get("ENFORCE_AUTH_IN_TESTS"):
        if not _missing_staff_auth_warned:
            _missing_staff_auth_warned = True
            logging.error(
                "No ADMIN_PASSWORD, TEACHER_PASSWORD, or TEACHER_ACCOUNTS configured in production; "
                "failing closed and denying all staff routes."
            )
        return True
    return False


# Server-side session revocation on logout + role-specific idle timeouts (Parents stay at 180 days)
STAFF_IDLE_TIMEOUT_SECONDS = {
    "admin": 7 * 86400,
    "teacher": 30 * 86400,
}
_REVOKED_SESSION_TTL_SECONDS = 180 * 86400
_revoked_sessions = {}
_revoked_sessions_lock = threading.Lock()
_revoked_sessions_loaded = False


def _prune_revoked_sessions(store, now_ts):
    for sid, exp_ts in list(store.items()):
        if not isinstance(exp_ts, (int, float)) or exp_ts <= now_ts:
            store.pop(sid, None)


def _ensure_revoked_sessions_loaded():
    global _revoked_sessions_loaded
    if _revoked_sessions_loaded or app.config.get("TESTING"):
        return
    remote = supabase_kv_get("revoked_sessions")
    if isinstance(remote, dict):
        now_ts = time.time()
        for sid, exp_ts in remote.items():
            if isinstance(sid, str) and isinstance(exp_ts, (int, float)) and exp_ts > now_ts:
                _revoked_sessions[sid] = float(exp_ts)
    _revoked_sessions_loaded = True


def _revoke_session_id(sid):
    if not sid:
        return
    now_ts = time.time()
    exp_ts = now_ts + _REVOKED_SESSION_TTL_SECONDS
    with _revoked_sessions_lock:
        _ensure_revoked_sessions_loaded()
        _prune_revoked_sessions(_revoked_sessions, now_ts)
        _revoked_sessions[str(sid)] = exp_ts
        if len(_revoked_sessions) > 2000:
            oldest = sorted(_revoked_sessions.items(), key=lambda kv: kv[1])[:500]
            for k, _ in oldest:
                _revoked_sessions.pop(k, None)
        snapshot = dict(_revoked_sessions)
    if _supabase_kv_enabled():
        supabase_kv_set("revoked_sessions", snapshot)


def _is_session_revoked(sid) -> bool:
    if not sid:
        return False
    now_ts = time.time()
    with _revoked_sessions_lock:
        _ensure_revoked_sessions_loaded()
        exp_ts = _revoked_sessions.get(str(sid))
        if exp_ts is None:
            return False
        if exp_ts <= now_ts:
            _revoked_sessions.pop(str(sid), None)
            return False
        return True


WEAK_BANNED_PASSWORDS = {"123456"}


def _get_active_kv_teacher(teacher_id):
    """Look up a KV-managed teacher by id (memoized per request); returns None if not found or deactivated."""
    if not teacher_id:
        return None
    req_cache = getattr(g, "_kv_teacher_lookup", None)
    if req_cache is None:
        req_cache = {}
        g._kv_teacher_lookup = req_cache
    key = str(teacher_id)
    if key in req_cache:
        return req_cache[key]
    found = None
    for t in load_teachers():
        if str(t.get("id")) == key:
            found = t if t.get("is_active", True) else None
            break
    req_cache[key] = found
    return found


def _is_cross_site_csrf_request() -> bool:
    """Block cross-origin CSRF on state-changing requests & /logout without disrupting any live sessions."""
    if request.method not in ("POST", "PUT", "PATCH", "DELETE") and request.path != "/logout":
        return False
    sec_site = (request.headers.get("Sec-Fetch-Site") or "").strip().lower()
    if sec_site in ("same-origin", "none"):
        return False
    if sec_site == "cross-site":
        return True
    expected_host = (request.host or "").split(":", 1)[0].strip().lower()
    if not expected_host:
        return False
    origin = (request.headers.get("Origin") or "").strip()
    if origin and origin.lower() != "null":
        parsed_host = (urlparse(origin).hostname or "").strip().lower()
        if parsed_host and parsed_host != expected_host:
            return True
        return False
    referer = (request.headers.get("Referer") or "").strip()
    if referer:
        parsed_ref_host = (urlparse(referer).hostname or "").strip().lower()
        if parsed_ref_host and parsed_ref_host != expected_host:
            return True
    return False


def _get_allowed_teacher_halls():
    """Return None if user can access all halls (Admin or legacy teacher), or a set of allowed hall names."""
    if session.get("role") != "teacher":
        return None
    teacher_id = session.get("teacher_id")
    if not teacher_id:
        # Legacy teacher session (TEACHER_PASSWORD / TEACHER_ACCOUNTS) keeps full hall access.
        return None
    teacher = _get_active_kv_teacher(teacher_id)
    if not teacher:
        return set()
    halls = teacher.get("halls") or ["ALL"]
    if "ALL" in halls or not halls:
        return None
    return set(halls)


def teacher_can_access_students(teacher, student_ids, known_students=None):
    """Check every requested student against the current teacher hall assignment."""
    if session.get("role") == "admin":
        return True

    if isinstance(teacher, dict) and "halls" in teacher:
        teacher_halls = teacher.get("halls") or ["ALL"]
        allowed_halls = None if not teacher_halls or "ALL" in teacher_halls else set(teacher_halls)
    else:
        allowed_halls = _get_allowed_teacher_halls()
    if allowed_halls is None:
        return True

    requested_ids = {str(student_id).strip() for student_id in (student_ids or []) if str(student_id).strip()}
    if not requested_ids:
        return False

    student_rows = {}
    if isinstance(known_students, dict) and known_students.get("id"):
        student_rows[str(known_students["id"])] = known_students
    elif isinstance(known_students, list):
        student_rows = {
            str(student.get("id")): student
            for student in known_students
            if isinstance(student, dict) and student.get("id")
        }

    missing_ids = requested_ids - set(student_rows)
    if missing_ids:
        response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/students",
            headers=get_headers(),
            params={
                "id": f"in.({','.join(sorted(missing_ids))})",
                "select": "id,hall_name",
            },
        )
        if not response.ok:
            return False
        student_rows.update({str(row.get("id")): row for row in response.json() if row.get("id")})

    return requested_ids.issubset(student_rows) and all(
        (student_rows[student_id].get("hall_name") or "Hall 1") in allowed_halls
        for student_id in requested_ids
    )


def teacher_can_access_student(teacher, student_id, known_student=None):
    return teacher_can_access_students(teacher, [student_id], known_students=known_student)


@app.before_request
def enforce_staff_auth():
    if _is_cross_site_csrf_request():
        if (request.path or "").startswith("/api/"):
            return jsonify({"error": "Cross-site request blocked for security."}), 403
        return "Cross-site request blocked for security.", 403
    if not _auth_enabled():
        return None
    path = request.path
    # Public routes (parent/student portal, auth endpoints, health check, static assets, service worker)
    if (
        path in ("/login", "/logout", "/parent", "/portal", "/sw.js", "/health")
        or path.startswith("/static/")
        or path.startswith("/api/parent/")
        or path.startswith("/api/student/")
    ):
        return None

    role = session.get("role")
    if role in ("admin", "teacher"):
        if _is_session_revoked(session.get("sid")):
            session.clear()
            if path.startswith("/api/"):
                return jsonify({"error": "Session has been signed out. Please sign in again."}), 401
            desired_role = "teacher" if path == "/teacher" else "admin"
            return redirect(url_for("staff_login", next=path, role=desired_role))
        now_ts = int(time.time())
        last_seen = session.get("last_seen_ts")
        idle_limit = STAFF_IDLE_TIMEOUT_SECONDS.get(role)
        if isinstance(last_seen, (int, float)) and idle_limit and (now_ts - last_seen) > idle_limit:
            _revoke_session_id(session.get("sid"))
            session.clear()
            if path.startswith("/api/"):
                return jsonify({"error": "Your staff session expired due to inactivity. Please sign in again."}), 401
            desired_role = "teacher" if path == "/teacher" else "admin"
            return redirect(url_for("staff_login", next=path, role=desired_role))
        if not isinstance(last_seen, (int, float)) or (now_ts - last_seen) >= 300:
            session["last_seen_ts"] = now_ts

    if role == "admin":
        return None

    # Teacher-accessible routes
    teacher_allowed = (
        path == "/teacher"
        or (path == "/api/attendance" and request.method in ("GET", "POST"))
        or (path == "/api/attendance/hall-status" and request.method == "GET")
        or (path == "/api/attendance/history" and request.method == "GET")
        or (path == "/api/halls" and request.method == "GET")
        or (path == "/api/classes" and request.method == "GET")
        or (path == "/api/students" and request.method == "GET")
        or (path == "/api/sunday-schedule" and request.method in ("GET", "POST", "DELETE"))
        or path == "/api/quizzes"
        or path.startswith("/api/quizzes/")
        or path.startswith("/api/teacher/")
    )
    if role == "teacher" and teacher_allowed:
        # Live re-validation ONLY for KV-managed teachers (never logs out legacy env-auth teachers)
        tid = session.get("teacher_id")
        if tid:
            active_t = _get_active_kv_teacher(tid)
            if not active_t:
                session.clear()
                if path.startswith("/api/"):
                    return jsonify({"error": "Your teacher account has been deactivated. Please contact Admin."}), 401
                return redirect(url_for("staff_login", role="teacher"))
            session["teacher_name"] = active_t.get("name") or session.get("teacher_name") or "Teacher"
            session["teacher_halls"] = active_t.get("halls") or ["ALL"]
        return None

    if path.startswith("/api/"):
        return jsonify({"error": "Authentication required."}), 401

    desired_role = "teacher" if path == "/teacher" else "admin"
    return redirect(url_for("staff_login", next=path, role=desired_role))


CLASS_LEVELS = (
    "Nursery", "Prep", *(f"Class {level}" for level in range(1, 9)),
    "Pre-9th", "Class 9", "Class 10",
    "1st Year", "2nd Year",
)
CLASSES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "classes.json")
TEACHERS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "teachers.json")
TEACHER_PERMISSIONS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "teacher_permissions.json")
PAYMENT_METHODS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "payment_methods.json")
WHATSAPP_CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "whatsapp_config.json")


def load_classes():
    """Return dynamic class list (KV-backed with local fallback to default CLASS_LEVELS)."""
    remote = supabase_kv_get("classes_list")
    if isinstance(remote, list) and remote:
        cleaned = [str(c).strip() for c in remote if str(c).strip()]
        if cleaned:
            return cleaned
    if os.path.exists(CLASSES_FILE):
        try:
            with open(CLASSES_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list) and data:
                cleaned = [str(c).strip() for c in data if str(c).strip()]
                if cleaned:
                    return cleaned
        except (OSError, ValueError):
            pass
    return list(CLASS_LEVELS)


def save_classes(classes):
    cleaned = []
    seen = set()
    for item in (classes or []):
        name = str(item).strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            cleaned.append(name)
    if not cleaned:
        cleaned = list(CLASS_LEVELS)
    supabase_kv_set("classes_list", cleaned)
    try:
        with open(CLASSES_FILE, "w", encoding="utf-8") as f:
            json.dump(cleaned, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return cleaned


def load_teacher_permissions():
    default = {"allow_teacher_sunday_schedule": True}
    remote = supabase_kv_get("teacher_permissions")
    if isinstance(remote, dict):
        return {
            "allow_teacher_sunday_schedule": bool(remote.get("allow_teacher_sunday_schedule", True)),
        }
    if os.path.exists(TEACHER_PERMISSIONS_FILE):
        try:
            with open(TEACHER_PERMISSIONS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {
                    "allow_teacher_sunday_schedule": bool(data.get("allow_teacher_sunday_schedule", True)),
                }
        except (OSError, ValueError):
            pass
    return default


def save_teacher_permissions(perms):
    clean = {
        "allow_teacher_sunday_schedule": bool((perms or {}).get("allow_teacher_sunday_schedule", True)),
    }
    supabase_kv_set("teacher_permissions", clean)
    try:
        with open(TEACHER_PERMISSIONS_FILE, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return clean


def _normalize_phone_digits(phone: str) -> str:
    digits = re.sub(r"\D+", "", str(phone or ""))
    if digits.startswith("92") and len(digits) == 12:
        digits = "0" + digits[2:]
    return digits


def _normalize_teacher_subjects(raw):
    if isinstance(raw, str):
        items = [p.strip() for p in raw.split(",")]
    elif isinstance(raw, list):
        items = [str(p).strip() for p in raw]
    else:
        items = []
    out = []
    seen = set()
    for s in items:
        if s and s.lower() not in seen:
            seen.add(s.lower())
            out.append(s[:40])
    return out[:20]


DEFAULT_SEED_TEACHERS = (
    {"name": "Khadija", "phone": "03270283606", "halls": ["ALL"], "subjects": []},
    {"name": "Abdullah", "phone": "03267648478", "halls": ["ALL"], "subjects": []},
    {"name": "Amina", "phone": "03267206288", "halls": ["ALL"], "subjects": []},
)


def _build_default_seeded_teachers():
    """Auto-seed existing logged-in teachers (Khadija, Abdullah, and any TEACHER_ACCOUNTS) once without logging anyone out."""
    seeded = []
    seen_names = set()

    def _pw_for(name):
        for k, v in TEACHER_ACCOUNTS.items():
            if name.lower() in k.lower() or k.lower() in name.lower():
                return v
        return TEACHER_PASSWORD or generate_password()

    for base in DEFAULT_SEED_TEACHERS:
        seen_names.add(base["name"].lower())
        seeded.append({
            "id": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"pems-teacher-{base['phone']}")),
            "name": base["name"],
            "phone": base["phone"],
            "password_hash": generate_password_hash(_pw_for(base["name"])),
            "halls": list(base["halls"]),
            "subjects": list(base["subjects"]),
            "is_active": True,
            "created_at": pkt_now().isoformat(),
        })
    # Also include any additional TEACHER_ACCOUNTS env entries not already listed
    for acct_name, acct_pw in TEACHER_ACCOUNTS.items():
        if any(acct_name.lower() in n or n in acct_name.lower() for n in seen_names):
            continue
        seen_names.add(acct_name.lower())
        seeded.append({
            "id": str(uuid.uuid5(uuid.NAMESPACE_DNS, f"pems-teacher-{acct_name.lower()}")),
            "name": acct_name,
            "phone": "",
            "password_hash": generate_password_hash(acct_pw),
            "halls": ["ALL"],
            "subjects": [],
            "is_active": True,
            "created_at": pkt_now().isoformat(),
        })
    return seeded


def load_teachers():
    def _ensure_amina_if_initial_seed(rows):
        if app.config.get("TESTING") or not rows:
            return rows
        phones = {_normalize_phone_digits(t.get("phone", "")) for t in rows}
        # If Render already seeded Khadija & Abdullah before Amina was added, append Amina once
        if len(rows) == 2 and "03270283606" in phones and "03267648478" in phones and "03267206288" not in phones:
            amina_seed = next((t for t in _build_default_seeded_teachers() if t["phone"] == "03267206288"), None)
            if amina_seed:
                rows = list(rows) + [amina_seed]
                save_teachers(rows)
        return rows

    remote = supabase_kv_get("teachers_list")
    if isinstance(remote, list):
        clean_remote = [t for t in remote if isinstance(t, dict)]
        if clean_remote or app.config.get("TESTING"):
            return _ensure_amina_if_initial_seed(clean_remote)
    if os.path.exists(TEACHERS_FILE):
        try:
            with open(TEACHERS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list):
                clean_local = [t for t in data if isinstance(t, dict)]
                if clean_local or app.config.get("TESTING"):
                    return _ensure_amina_if_initial_seed(clean_local)
        except (OSError, ValueError):
            pass
    if app.config.get("TESTING"):
        return []
    seeded = _build_default_seeded_teachers()
    if seeded:
        save_teachers(seeded)
    return seeded


def save_teachers(teachers):
    clean = [t for t in (teachers or []) if isinstance(t, dict)]
    supabase_kv_set("teachers_list", clean)
    try:
        with open(TEACHERS_FILE, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return clean


def _public_teacher(t):
    return {
        "id": t.get("id"),
        "name": t.get("name", ""),
        "phone": t.get("phone", ""),
        "halls": t.get("halls") or ["ALL"],
        "classes": t.get("classes") or [],
        "subjects": t.get("subjects") or [],
        "is_active": bool(t.get("is_active", True)),
        "has_password": bool(t.get("password_hash")),
        "created_at": t.get("created_at", ""),
    }


def teacher_quiz_class_scope():
    """Return the classes a teacher may manage, or None for unrestricted legacy access."""
    if session.get("role") != "teacher":
        return None

    teacher_id = session.get("teacher_id")
    teacher = _get_active_kv_teacher(teacher_id) if teacher_id else None
    assigned_classes = set(teacher.get("classes") or []) if teacher else set()
    allowed_halls = _get_allowed_teacher_halls()
    if allowed_halls is None:
        return assigned_classes or None
    if not allowed_halls:
        return set()

    rows, error = fetch_all("students", {"is_active": "eq.true", "select": "class_level,hall_name"})
    if error:
        return set()
    hall_classes = {
        row.get("class_level")
        for row in rows
        if row.get("class_level") and (row.get("hall_name") or "Hall 1") in allowed_halls
    }
    return hall_classes & assigned_classes if assigned_classes else hall_classes


def teacher_can_manage_quiz_class(class_level):
    scope = teacher_quiz_class_scope()
    return scope is None or class_level in scope


def _default_payment_methods(settings_row=None):
    s = settings_row or {}
    extra = float(s.get("online_extra_fee", 100) or 0)
    jc_title = (s.get("jazzcash_title") or "PEMS ACADEMY").strip()
    jc_num = (s.get("jazzcash_number") or "03001234567").strip()
    ep_title = (s.get("easypaisa_title") or "PEMS ACADEMY").strip()
    ep_num = (s.get("easypaisa_number") or "").strip()
    methods = [
        {
            "id": "cash",
            "code": "CASH",
            "label": "Cash at Academy",
            "account_title": "Academy Counter",
            "account_number": "",
            "extra_fee": 0,
            "enabled": True,
            "locked": True,
        },
        {
            "id": "jazzcash",
            "code": "JAZZCASH",
            "label": "JazzCash",
            "account_title": jc_title,
            "account_number": jc_num,
            "extra_fee": extra,
            "enabled": True,
        },
    ]
    if ep_num:
        methods.append({
            "id": "easypaisa",
            "code": "EASYPAISA",
            "label": "EasyPaisa",
            "account_title": ep_title,
            "account_number": ep_num,
            "extra_fee": extra,
            "enabled": False,
        })
    return methods


def load_payment_methods(settings_row=None, *, lookup_timeout=8):
    remote = supabase_kv_get("payment_methods", timeout=lookup_timeout)
    if isinstance(remote, list) and remote:
        return _normalize_payment_methods(remote)
    if os.path.exists(PAYMENT_METHODS_FILE):
        try:
            with open(PAYMENT_METHODS_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, list) and data:
                return _normalize_payment_methods(data)
        except (OSError, ValueError):
            pass
    return _default_payment_methods(settings_row)


def _normalize_payment_methods(raw_list):
    out = []
    has_cash = False
    for idx, item in enumerate(raw_list or []):
        if not isinstance(item, dict):
            continue
        code = str(item.get("code") or "OTHER").strip().upper()
        mid = str(item.get("id") or f"pm-{idx+1}").strip()
        is_cash = code == "CASH" or mid == "cash"
        if is_cash:
            if has_cash:
                continue
            has_cash = True
            out.insert(0, {
                "id": "cash",
                "code": "CASH",
                "label": str(item.get("label") or "Cash at Academy").strip(),
                "account_title": str(item.get("account_title") or "Academy Counter").strip(),
                "account_number": "",
                "extra_fee": 0,
                "enabled": True,
                "locked": True,
            })
            continue
        try:
            extra_fee = max(0.0, float(item.get("extra_fee", 0) or 0))
        except (TypeError, ValueError):
            extra_fee = 0.0
        out.append({
            "id": mid,
            "code": code,
            "label": str(item.get("label") or code.title()).strip(),
            "account_title": str(item.get("account_title") or "").strip(),
            "account_number": str(item.get("account_number") or "").strip(),
            "extra_fee": extra_fee,
            "enabled": bool(item.get("enabled", True)),
        })
    if not has_cash:
        out.insert(0, {
            "id": "cash",
            "code": "CASH",
            "label": "Cash at Academy",
            "account_title": "Academy Counter",
            "account_number": "",
            "extra_fee": 0,
            "enabled": True,
            "locked": True,
        })
    return out


def save_payment_methods(methods):
    clean = _normalize_payment_methods(methods)
    supabase_kv_set("payment_methods", clean)
    try:
        with open(PAYMENT_METHODS_FILE, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return clean


def load_whatsapp_config():
    default = {
        "enabled": False,
        "phone_number_id": os.environ.get("WHATSAPP_PHONE_NUMBER_ID", "").strip(),
        "access_token": os.environ.get("WHATSAPP_ACCESS_TOKEN", "").strip(),
        "template_name": os.environ.get("WHATSAPP_TEMPLATE_NAME", "fee_reminder").strip() or "fee_reminder",
    }
    remote = supabase_kv_get("whatsapp_config")
    if isinstance(remote, dict):
        merged = {**default, **remote}
        if not merged.get("access_token"):
            merged["access_token"] = default["access_token"]
        if not merged.get("phone_number_id"):
            merged["phone_number_id"] = default["phone_number_id"]
        return merged
    if os.path.exists(WHATSAPP_CONFIG_FILE):
        try:
            with open(WHATSAPP_CONFIG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                return {**default, **data}
        except (OSError, ValueError):
            pass
    return default


def save_whatsapp_config(cfg):
    existing = load_whatsapp_config()
    new_token = str((cfg or {}).get("access_token") or "").strip()
    if not new_token or new_token.startswith("••••"):
        new_token = existing.get("access_token", "")
    clean = {
        "enabled": bool((cfg or {}).get("enabled", False)),
        "phone_number_id": str((cfg or {}).get("phone_number_id") or "").strip(),
        "access_token": new_token,
        "template_name": str((cfg or {}).get("template_name") or "fee_reminder").strip() or "fee_reminder",
    }
    supabase_kv_set("whatsapp_config", clean)
    try:
        with open(WHATSAPP_CONFIG_FILE, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return clean


def _public_whatsapp_config(cfg):
    token = (cfg or {}).get("access_token") or ""
    masked = f"••••{token[-4:]}" if len(token) >= 4 else ("••••" if token else "")
    return {
        "enabled": bool((cfg or {}).get("enabled", False)),
        "phone_number_id": (cfg or {}).get("phone_number_id") or "",
        "template_name": (cfg or {}).get("template_name") or "fee_reminder",
        "has_access_token": bool(token),
        "access_token_masked": masked,
    }
# On by default. Set the environment variable OVERDUE_MODE_ENABLED=0 to switch it off again.
OVERDUE_MODE_ENABLED = os.environ.get("OVERDUE_MODE_ENABLED", "1").strip().lower() not in ("0", "false", "no", "off")


def is_fee_overdue(family, invoice, today=None, month_name=None):
    """True when this month's tuition is unpaid and the due day has passed.

    A family with no invoice row yet is unpaid. A payment waiting for approval is not overdue."""
    if not OVERDUE_MODE_ENABLED:
        return False
    today = today or pkt_today()
    month = month_name or (invoice or {}).get("month_year") or today.strftime("%B %Y")
    if today.strftime("%B %Y") != month:
        return False
    if float((family or {}).get("custom_monthly_fee") or 0) <= 0:
        return False
    if (invoice or {}).get("status") in ("PAID", "VERIFICATION_PENDING"):
        return False
    due_day = int((family or {}).get("custom_due_day") or 10)
    return today.day > due_day


def family_billing_mode(family):
    if family.get("approved_shared_tuition"):
        return "FAMILY"
    students = [student for student in family.get("students", []) if student.get("is_active", True)]
    family_fee = float(family.get("custom_monthly_fee") or 0)
    student_fees = [float(student.get("custom_monthly_fee") or 0) for student in students]
    if students and all(fee > 0 for fee in student_fees) and abs(sum(student_fees) - family_fee) < 0.01:
        return "STUDENT"
    return "FAMILY"


def _family_is_billable(family):
    """False for a deactivated family, or one whose children are all deactivated.

    Such a family has nobody to bill, so fee lists and reminders leave it out. A family
    with no students on file at all is not touched by this rule."""
    if family.get("is_active") is False:
        return False
    students = family.get("students") or []
    return not students or any(student.get("is_active", True) for student in students)


def summarize_family_fee(family, family_invoice, student_invoices):
    students = [student for student in family.get("students", []) if student.get("is_active", True)]
    billing_mode = family_billing_mode(family)
    family_fee = float(family.get("custom_monthly_fee") or 0)
    base_fee = (
        sum(float(student.get("custom_monthly_fee") or 0) for student in students)
        if billing_mode == "STUDENT"
        else family_fee
    )
    family_paid = bool(family_invoice and family_invoice.get("status") == "PAID")
    student_payments = []
    for student in students:
        invoice = student_invoices.get(student["id"])
        student_paid = family_paid or bool(invoice and invoice.get("status") == "PAID")
        student_payments.append({
            "student_id": student["id"],
            "name": student.get("name", ""),
            "class_level": student.get("class_level", ""),
            "base_fee": float(student.get("custom_monthly_fee") or 0),
            "status": "PAID" if student_paid else (invoice or {}).get("status", "PENDING"),
            "payment_method": family_invoice.get("payment_method") if family_paid else (invoice or {}).get("payment_method"),
            "invoice_id": family_invoice.get("id") if family_paid else (invoice or {}).get("id"),
            "covered_by_family": family_paid,
        })

    paid_students = [
        payment for payment in student_payments
        if payment["status"] == "PAID"
    ] if billing_mode == "STUDENT" else []
    if family_paid:
        status = "PAID"
        amount_paid = base_fee
    elif billing_mode == "STUDENT" and students and len(paid_students) == len(students):
        status = "PAID"
        amount_paid = base_fee
    elif paid_students:
        status = "PARTIALLY_PAID"
        amount_paid = sum(payment["base_fee"] for payment in paid_students)
    else:
        status = (family_invoice or {}).get("status", "PENDING")
        amount_paid = base_fee if status == "PAID" else 0

    payment_methods = {
        payment["payment_method"]
        for payment in paid_students
        if payment["payment_method"]
    }
    payment_method = (
        family_invoice.get("payment_method") if family_paid
        else next(iter(payment_methods)) if len(payment_methods) == 1
        else "MIXED" if len(payment_methods) > 1
        else (family_invoice or {}).get("payment_method")
    )
    return {
        "billing_mode": billing_mode,
        "base_fee": base_fee,
        "amount_paid": amount_paid,
        "balance_due": max(0, base_fee - amount_paid),
        "status": status,
        "payment_method": payment_method,
        "student_payments": student_payments,
    }


def _load_monthly_billing_family(family_id):
    family_response = _sb_get(
        f"{SUPABASE_URL}/rest/v1/families",
        headers=get_headers(),
        params={
            "id": f"eq.{family_id}",
            "select": "id,custom_monthly_fee,custom_due_day,students(id,name,class_level,custom_monthly_fee,is_active)",
        },
    )
    if not family_response.ok:
        return None, "Could not load family fee details.", 502
    if not family_response.json():
        return None, "Family not found.", 404
    return family_response.json()[0], None, None


def _family_fee_summary_for_month(family_id, month_year):
    family, error, status = _load_monthly_billing_family(family_id)
    if error:
        return None, None, error, status
    family = _family_with_approved_tuition(family, month_year)
    invoice_response = _sb_get(
        f"{SUPABASE_URL}/rest/v1/fee_invoices",
        headers=get_headers(),
        params={
            "family_id": f"eq.{family_id}",
            "month_year": f"eq.{month_year}",
            "select": "id,family_id,student_id,month_year,status,base_fee,online_surcharge,payment_method,transaction_ref,paid_at",
        },
    )
    if not invoice_response.ok and "student_id" in invoice_response.text and "does not exist" in invoice_response.text:
        invoice, error, status_code = find_fee_invoice(family_id, month_year)
        if error:
            return None, None, error, status_code
        invoices = [invoice] if invoice else []
    elif not invoice_response.ok:
        return None, None, "Could not load monthly invoice.", 502
    else:
        invoices = invoice_response.json()

    family_invoice = next((row for row in invoices if not row.get("student_id")), None)
    student_invoices = {row["student_id"]: row for row in invoices if row.get("student_id")}
    try:
        summary = summarize_family_fee(family, family_invoice, student_invoices)
    except (TypeError, ValueError, KeyError) as err:
        return None, None, f"Stored family fee data is invalid: {err}", 502
    return summary, family_invoice, None, None


def find_fee_invoice(family_id, month_year, student_id=None):
    select_fields = "id,family_id,student_id,month_year,status,base_fee,online_surcharge,payment_method,transaction_ref,paid_at"
    params = {
        "family_id": f"eq.{family_id}",
        "month_year": f"eq.{month_year}",
        "select": select_fields,
    }
    params["student_id"] = f"eq.{student_id}" if student_id else "is.null"
    response = _sb_get(
        f"{SUPABASE_URL}/rest/v1/fee_invoices",
        headers=get_headers(),
        params=params,
    )
    if not response.ok and "student_id" in response.text and "does not exist" in response.text:
        if student_id:
            return None, "Run docs/fee_invoice_student_migration.sql in Supabase to enable individual fee marking.", 503
        legacy_params = {key: value for key, value in params.items() if key != "student_id"}
        legacy_params["select"] = select_fields.replace("student_id,", "")
        response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/fee_invoices",
            headers=get_headers(),
            params=legacy_params,
        )
    if not response.ok:
        return None, response.text, response.status_code
    invoices = response.json()
    if len(invoices) > 1:
        return None, "Duplicate invoices exist for this family/student and month.", 409
    return (invoices[0] if invoices else None), None, None


def parse_money(value, allow_zero=True, max_rupees=10_000_000):
    if isinstance(value, bool) or value is None:
        raise ValueError("Enter a valid amount in rupees.")
    try:
        amount = Decimal(str(value).strip())
    except (InvalidOperation, ValueError, AttributeError):
        raise ValueError("Enter a valid amount in rupees.") from None
    if not amount.is_finite():
        raise ValueError("Amount must be a finite number.")
    if amount < 0 or (not allow_zero and amount == 0):
        raise ValueError("Amount must be greater than zero." if not allow_zero else "Amount cannot be negative.")
    if amount > Decimal(max_rupees):
        raise ValueError(f"Amount cannot exceed Rs. {max_rupees:,}.")
    rounded = amount.quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    if not allow_zero and rounded == 0:
        raise ValueError("Amount must be at least one rupee.")
    return int(rounded)


def require_json_object():
    """Return (dict, None) or (None, (response, 400)) ensuring request body is a JSON object."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return None, (jsonify({"error": "Request body must be a JSON object."}), 400)
    return data, None


def parse_text(value, field_name, *, required=False, max_len=200, min_len=0):
    if value is None:
        if required:
            raise ValueError(f"{field_name} is required.")
        return ""
    if isinstance(value, (bool, dict, list)):
        raise ValueError(f"{field_name} must be text.")
    text = str(value).strip()
    if required and not text:
        raise ValueError(f"{field_name} is required.")
    if min_len and len(text) < min_len:
        raise ValueError(f"{field_name} must be at least {min_len} characters.")
    if len(text) > max_len:
        raise ValueError(f"{field_name} cannot exceed {max_len} characters.")
    return text


def parse_bounded_int(value, field_name, *, min_val, max_val, default=None):
    if value is None or (isinstance(value, str) and not value.strip()):
        if default is not None:
            return default
        raise ValueError(f"{field_name} is required.")
    if isinstance(value, bool) or isinstance(value, (dict, list)):
        raise ValueError(f"{field_name} must be a whole number between {min_val} and {max_val}.")
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field_name} must be a whole number between {min_val} and {max_val}.") from None
    if not dec.is_finite() or dec != dec.to_integral_value():
        raise ValueError(f"{field_name} must be a whole number between {min_val} and {max_val}.")
    num = int(dec)
    if num < min_val or num > max_val:
        raise ValueError(f"{field_name} must be between {min_val} and {max_val}.")
    return num


def parse_bounded_float(value, field_name, *, min_val=0.0, max_val=10_000.0, allow_zero=True, default=None):
    if value is None or (isinstance(value, str) and not value.strip()):
        if default is not None:
            return float(default)
        raise ValueError(f"{field_name} is required.")
    if isinstance(value, bool) or isinstance(value, (dict, list)):
        raise ValueError(f"{field_name} must be a valid number.")
    try:
        num = float(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{field_name} must be a valid number.") from None
    if not math.isfinite(num):
        raise ValueError(f"{field_name} must be a finite number.")
    if num < min_val or (not allow_zero and num <= 0):
        raise ValueError(f"{field_name} must be greater than 0." if not allow_zero else f"{field_name} cannot be less than {min_val}.")
    if num > max_val:
        raise ValueError(f"{field_name} cannot exceed {max_val:g}.")
    return round(num, 2)


_fee_invoice_save_lock = threading.RLock()


def save_fee_invoice(family_id, month_year, student_id, payload, allow_create=False, *, combined_payment_id=None):
    payload = dict(payload or {})
    try:
        if "base_fee" in payload:
            payload["base_fee"] = parse_money(payload["base_fee"])
        if "online_surcharge" in payload:
            payload["online_surcharge"] = parse_money(payload["online_surcharge"])
    except ValueError as err:
        return None, str(err), 400

    with _fee_invoice_save_lock:
        pending = _pending_combined_payment(family_id)
        if (pending and pending["tuition"] and pending["month"] == month_year
                and pending["id"] != combined_payment_id):
            return None, "Review the combined payment before changing this month's tuition.", 409
        existing, error, status_code = find_fee_invoice(family_id, month_year, student_id)
        if error:
            return None, error, status_code
        if not payload.get("status") == "PAID" and not existing and not allow_create:
            return None, None, None

        url = f"{SUPABASE_URL}/rest/v1/fee_invoices"
        if existing:
            response = _sb_patch(
                f"{url}?id=eq.{existing['id']}",
                headers=get_headers(),
                json=payload,
            )
        else:
            invoice_payload = {
                "family_id": family_id,
                "month_year": month_year,
                **payload,
            }
            if student_id:
                invoice_payload["student_id"] = student_id
            response = _sb_post(url, headers=get_headers(), json=invoice_payload)
            if not response.ok and response.status_code == 409:
                existing, error, status_code = find_fee_invoice(family_id, month_year, student_id)
                if error:
                    return None, error, status_code
                if existing:
                    response = _sb_patch(
                        f"{url}?id=eq.{existing['id']}",
                        headers=get_headers(),
                        json=payload,
                    )
        if not response.ok:
            return None, response.text, response.status_code
        rows = response.json()
        return (rows[0] if rows else payload), None, None


_payment_request_cache = {}
_payment_request_lock = threading.Lock()
_payment_request_table_state = {"available": None, "checked_at": 0.0}


def _parse_payment_request_id(data):
    request_id = data.get("request_id")
    if request_id in (None, ""):
        return None, None
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", request_id.strip()):
        return None, "Payment request ID is invalid."
    return request_id.strip(), None


def _payment_request_table_available():
    if app.config.get("TESTING") or not (SUPABASE_URL and SUPABASE_KEY):
        return False
    state = _payment_request_table_state
    now = time.time()
    if state["available"] is False and now - state["checked_at"] < 60:
        return False
    if state["available"] is True and now - state["checked_at"] < 300:
        return True
    try:
        response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/payment_requests",
            headers=get_headers(),
            params={"select": "request_id", "limit": "1"},
            timeout=5,
        )
        state["available"] = response.ok
        state["checked_at"] = now
        return response.ok
    except Exception:
        state.update({"available": False, "checked_at": now})
        return False


def _payment_request_lookup(request_id, family_id):
    if not request_id:
        return None, False
    now = time.time()
    with _payment_request_lock:
        for key, entry in list(_payment_request_cache.items()):
            if entry["expires_at"] <= now:
                _payment_request_cache.pop(key, None)
        cached = _payment_request_cache.get(request_id)
    if cached:
        if str(cached["family_id"]) != str(family_id):
            return None, True
        return cached["response_payload"], False
    if not _payment_request_table_available():
        return None, False
    try:
        response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/payment_requests",
            headers=get_headers(),
            params={"request_id": f"eq.{request_id}", "select": "family_id,response_payload", "limit": "1"},
            timeout=5,
        )
        if not response.ok or not response.json():
            return None, False
        row = response.json()[0]
        entry = {
            "family_id": row.get("family_id"),
            "response_payload": row.get("response_payload") or {},
            "expires_at": now + 86400,
        }
        with _payment_request_lock:
            _payment_request_cache[request_id] = entry
        if str(entry["family_id"]) != str(family_id):
            return None, True
        return entry["response_payload"], False
    except Exception:
        logging.warning("Could not read payment retry record.")
        return None, False


def _payment_request_store(request_id, family_id, month_year, response_payload):
    if not request_id:
        return response_payload
    entry = {
        "family_id": family_id,
        "response_payload": response_payload,
        "expires_at": time.time() + 86400,
    }
    with _payment_request_lock:
        _payment_request_cache[request_id] = entry
    if not _payment_request_table_available():
        return response_payload
    try:
        headers = {**get_headers(), "Prefer": "resolution=ignore-duplicates,return=minimal"}
        response = _sb_post(
            f"{SUPABASE_URL}/rest/v1/payment_requests",
            headers=headers,
            json={
                "request_id": request_id,
                "family_id": family_id,
                "month_year": month_year,
                "response_payload": response_payload,
            },
            timeout=8,
        )
        if not response.ok:
            logging.warning("Could not persist payment retry record (HTTP %s).", response.status_code)
            return response_payload
        _payment_request_table_state.update({"available": True, "checked_at": time.time()})
        original, _ = _payment_request_lookup(request_id, family_id)
        return original or response_payload
    except Exception:
        logging.warning("Could not persist payment retry record.")
        return response_payload


def phone_digits(phone):
    digits = re.sub(r"\D", "", str(phone or ""))
    if digits.startswith("0092"):
        digits = "0" + digits[4:]
    elif digits.startswith("92") and len(digits) == 12:
        digits = "0" + digits[2:]
    elif len(digits) == 10 and digits.startswith("3"):
        digits = "0" + digits
    return digits


def check_unique_guardian_phone(phone, exclude_family_id=None):
    if len(phone_digits(phone)) < 7:
        return jsonify({"error": "Enter a valid guardian phone number."}), 400
    response = _sb_get(
        f"{SUPABASE_URL}/rest/v1/families",
        headers=get_headers(),
        params={"select": "id,guardian_phone"},
    )
    if not response.ok:
        return jsonify({"error": "Could not verify phone number uniqueness."}), 502
    candidate = phone_digits(phone)
    duplicate = any(
        family.get("id") != exclude_family_id
        and phone_digits(family.get("guardian_phone")) == candidate
        for family in response.json()
    )
    if duplicate:
        return jsonify({"error": "This guardian phone number is already used by another family."}), 409
    return None


# Load admin token from env (used to protect admin API)
ADMIN_TOKEN = os.getenv('ADMIN_TOKEN')

def send_whatsapp(phone: str, password: str, family_id=None):
    """Send a WhatsApp message with login credentials.
    Uses Twilio API if WHATSAPP_* env vars are set; otherwise logs.
    """
    sid = os.getenv('WHATSAPP_SID')
    token = os.getenv('WHATSAPP_TOKEN')
    sender = os.getenv('WHATSAPP_FROM')
    if not (sid and token and sender):
        logging.info("WhatsApp not configured, message not sent (family_id=%s)", family_id or "unknown")
        return
    url = f"https://api.twilio.com/2010-04-01/Accounts/{sid}/Messages.json"
    data = {
        "From": sender,
        "To": f"whatsapp:{phone}",
        "Body": f"Your PE‑MS login password is {password}. Use it with your phone number to sign in."
    }
    resp = _sb_post(url, data=data, auth=(sid, token))
    resp.raise_for_status()
    logging.info("WhatsApp login message sent (family_id=%s)", family_id or "unknown")


# ----------------- PAGES & STAFF AUTH -----------------
@app.route("/login", methods=["GET", "POST"])
def staff_login():
    next_url = (request.values.get("next") or "").strip()
    role = (request.values.get("role") or "admin").strip().lower()
    if role not in ("admin", "teacher"):
        role = "admin"
    teacher_names = list(TEACHER_ACCOUNTS.keys())
    selected_teacher = (request.values.get("teacher_name") or (teacher_names[0] if teacher_names else "")).strip()
    teacher_phone_input = (request.values.get("phone") or "").strip()
    has_kv_teachers = any(t.get("is_active", True) for t in load_teachers())

    if request.method == "POST":
        if _check_login_rate_limit("staff"):
            return render_template(
                "login.html",
                error="Too many failed login attempts. Please wait a few minutes and try again.",
                next_url=next_url,
                role=role,
                teacher_names=teacher_names,
                selected_teacher=selected_teacher,
                teacher_phone=teacher_phone_input,
                has_kv_teachers=has_kv_teachers,
            ), 429
        provided = (request.form.get("password") or "").strip()
        if role == "admin":
            ok = bool(ADMIN_PASSWORD) and hmac.compare_digest(provided, ADMIN_PASSWORD)
            if ok:
                _clear_login_failures("staff")
                session.clear()
                session.permanent = True
                session["role"] = "admin"
                session["teacher_name"] = "Admin"
                session["sid"] = secrets.token_hex(16)
                session["last_seen_ts"] = int(time.time())
                target = next_url if (next_url.startswith("/") and not next_url.startswith("//")) else "/"
                return redirect(target)
        else:
            # 1. Try KV-managed teacher login by phone + hashed password if phone is provided
            norm_phone = _normalize_phone_digits(teacher_phone_input)
            if norm_phone:
                matched_teacher = None
                for t in load_teachers():
                    if _normalize_phone_digits(t.get("phone", "")) == norm_phone:
                        matched_teacher = t
                        break
                if matched_teacher:
                    if not matched_teacher.get("is_active", True):
                        return render_template(
                            "login.html",
                            error="This teacher account is currently deactivated. Please contact Admin.",
                            next_url=next_url,
                            role=role,
                            teacher_names=teacher_names,
                            selected_teacher=selected_teacher,
                            teacher_phone=teacher_phone_input,
                            has_kv_teachers=has_kv_teachers,
                        ), 403
                    if matched_teacher.get("password_hash") and check_password_hash(matched_teacher["password_hash"], provided):
                        _clear_login_failures("staff")
                        session.clear()
                        session.permanent = True
                        session["role"] = "teacher"
                        session["teacher_id"] = matched_teacher["id"]
                        session["teacher_name"] = matched_teacher.get("name") or "Teacher"
                        session["teacher_halls"] = matched_teacher.get("halls") or ["ALL"]
                        session["sid"] = secrets.token_hex(16)
                        session["last_seen_ts"] = int(time.time())
                        target = next_url if (next_url.startswith("/") and not next_url.startswith("//")) else "/teacher"
                        return redirect(target)
                    _record_login_failure("staff")
                    return render_template(
                        "login.html",
                        error="Incorrect phone number or password. Please try again.",
                        next_url=next_url,
                        role=role,
                        teacher_names=teacher_names,
                        selected_teacher=selected_teacher,
                        teacher_phone=teacher_phone_input,
                        has_kv_teachers=has_kv_teachers,
                    ), 401

            # 2. Existing legacy teacher login (TEACHER_ACCOUNTS or shared TEACHER_PASSWORD) — 100% password-only preserved
            if TEACHER_ACCOUNTS:
                expected = TEACHER_ACCOUNTS.get(selected_teacher, "")
                ok = bool(expected) and hmac.compare_digest(provided, expected)
            else:
                ok = bool(TEACHER_PASSWORD) and hmac.compare_digest(provided, TEACHER_PASSWORD)

            if ok:
                _clear_login_failures("staff")
                session.clear()
                session.permanent = True
                session["role"] = "teacher"
                session["teacher_name"] = selected_teacher or "Teacher"
                session["sid"] = secrets.token_hex(16)
                session["last_seen_ts"] = int(time.time())
                target = next_url if (next_url.startswith("/") and not next_url.startswith("//")) else "/teacher"
                return redirect(target)

            # 3. Password-only fallback for KV-managed teachers (so teachers never have to type phone!)
            if not norm_phone and provided:
                for t in load_teachers():
                    if t.get("is_active", True) and t.get("password_hash") and check_password_hash(t["password_hash"], provided):
                        _clear_login_failures("staff")
                        session.clear()
                        session.permanent = True
                        session["role"] = "teacher"
                        session["teacher_id"] = t["id"]
                        session["teacher_name"] = t.get("name") or "Teacher"
                        session["teacher_halls"] = t.get("halls") or ["ALL"]
                        session["sid"] = secrets.token_hex(16)
                        session["last_seen_ts"] = int(time.time())
                        target = next_url if (next_url.startswith("/") and not next_url.startswith("//")) else "/teacher"
                        return redirect(target)

        _record_login_failure("staff")
        return render_template(
            "login.html",
            error="Incorrect password. Please try again.",
            next_url=next_url,
            role=role,
            teacher_names=teacher_names,
            selected_teacher=selected_teacher,
            teacher_phone=teacher_phone_input,
            has_kv_teachers=has_kv_teachers,
        ), 401

    return render_template(
        "login.html",
        error=None,
        next_url=next_url,
        role=role,
        teacher_names=teacher_names,
        selected_teacher=selected_teacher,
        teacher_phone=teacher_phone_input,
        has_kv_teachers=has_kv_teachers,
    )


@app.route("/logout", methods=["GET", "POST"])
def staff_logout():
    _revoke_session_id(session.get("sid"))
    session.clear()
    return redirect(url_for("staff_login"))


@app.route("/")
def index():
    return render_template("index.html")

@app.route("/parent")
@app.route("/portal")
def parent_portal():
    return render_template(
        "parent_portal.html",
        vapid_public_key=VAPID_PUBLIC_KEY,
        push_enabled=bool(webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY),
    )

@app.route("/teacher")
def teacher_portal():
    return render_template(
        "teacher_portal.html",
        teacher_name=session.get("teacher_name") or "Admin",
        user_role=session.get("role") or "admin",
        vapid_public_key=VAPID_PUBLIC_KEY,
        push_enabled=bool(webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY),
    )

def _fetch_stat_families():
    rows, error = fetch_all("families", {"select": "id,is_active,custom_monthly_fee,custom_due_day"})
    if error:
        # Older databases without the deactivation columns: count every family as before.
        rows, error = fetch_all("families", {"select": "id,custom_monthly_fee,custom_due_day"})
    return rows, error


# ----------------- STATS OVERVIEW -----------------
@app.route("/api/stats")
def get_stats():
    headers = get_headers()
    today_str = pkt_today().isoformat()

    if app.config.get("TESTING"):
        students, students_error = fetch_all("students", {"select": "id,is_active"})
        families, families_error = _fetch_stat_families()
        attendance, attendance_error = fetch_all("attendance", {"attendance_date": f"eq.{today_str}", "select": "status,marked_by"})
        settings, set_ok = get_cached_academy_settings(headers)
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_std = pool.submit(fetch_all, "students", {"select": "id,is_active"})
            f_fam = pool.submit(_fetch_stat_families)
            f_att = pool.submit(fetch_all, "attendance", {"attendance_date": f"eq.{today_str}", "select": "status,marked_by"})
            f_set = pool.submit(get_cached_academy_settings, headers)
            students, students_error = f_std.result()
            families, families_error = f_fam.result()
            attendance, attendance_error = f_att.result()
            settings, set_ok = f_set.result()

    if students_error:
        return jsonify({"error": "Could not load student statistics."}), 502
    active_students = [s for s in students if s.get("is_active", True)]
    if families_error:
        return jsonify({"error": "Could not load family statistics."}), 502
    if attendance_error:
        return jsonify({"error": "Could not load attendance statistics."}), 502
    att_list = [normalize_attendance_row(a) for a in attendance]
    present_today = len([a for a in att_list if a.get("published_status") == "PRESENT"])
    absent_today = len([a for a in att_list if a.get("published_status") == "ABSENT"])
    if not set_ok:
        return jsonify({"error": "Could not load academy settings."}), 502

    return jsonify({
        "total_students": len(active_students),
        "total_families": len([f for f in families if f.get("is_active") is not False]),
        "present_today": present_today,
        "absent_today": absent_today,
        "defaulters_count": 0,
        "online_extra_fee": (settings or {}).get("online_extra_fee", 100),
        "today_date": today_str
    })

# ----------------- FAMILIES & SIBLINGS -----------------
@app.route("/api/families", methods=["GET", "POST"])
def handle_families():
    headers = get_headers()
    if request.method == "POST":
        data, json_err = require_json_object()
        if json_err:
            return json_err
        try:
            guardian_name = parse_text(data.get("guardian_name"), "Family name", required=True, max_len=120)
            guardian_phone = parse_text(data.get("guardian_phone"), "Guardian phone", required=True, max_len=60)
            address = parse_text(data.get("address", ""), "Address", required=False, max_len=300)
            parent_pin = parse_text(data.get("parent_pin", "1234"), "Parent PIN", required=False, max_len=12) or "1234"
            due_day = parse_bounded_int(data.get("custom_due_day", 10), "Due day", min_val=1, max_val=31, default=10)
            family_fee = parse_money(data.get("custom_monthly_fee", 0))
            custom_pw = parse_text(data.get("password", ""), "Parent password", required=False, max_len=64)
        except ValueError as err:
            return jsonify({"error": str(err)}), 400

        valid_classes = set(load_classes())
        # Support both multi-sibling students:[...] array and legacy single student_name
        students_to_create = []
        if isinstance(data.get("students"), list) and data.get("students"):
            if len(data["students"]) > 20:
                return jsonify({"error": "Cannot add more than 20 students at once."}), 400
            for st in data["students"]:
                if not isinstance(st, dict):
                    return jsonify({"error": "Each student entry must be an object."}), 400
                try:
                    sname = parse_text(st.get("name"), "Student name", required=False, max_len=120)
                    if not sname:
                        continue
                    sclass = parse_text(st.get("class_level") or "Class 9", "Student class", required=True, max_len=60)
                    school_name = parse_text(st.get("school_name", ""), "School name", required=False, max_len=150)
                    hall_name = parse_text(st.get("hall_name") or data.get("hall_name") or "Hall 1", "Hall name", required=True, max_len=50)
                    student_fee = parse_money(st.get("custom_monthly_fee", st.get("student_fee", 0)) or 0)
                except ValueError as err:
                    return jsonify({"error": str(err)}), 400
                if sclass not in valid_classes:
                    return jsonify({"error": f"Select a valid student class ({sclass})."}), 400
                smode = st.get("subjects_mode") or "ALL"
                if smode not in ("ALL", "SPECIFIC"):
                    return jsonify({"error": "Subjects mode must be ALL or SPECIFIC."}), 400
                sel_subs = st.get("selected_subjects") or []
                if not isinstance(sel_subs, list) or len(sel_subs) > 30:
                    return jsonify({"error": "Selected subjects must be a list of up to 30 items."}), 400
                students_to_create.append({
                    "name": sname,
                    "class_level": sclass,
                    "school_name": school_name,
                    "subjects_mode": smode,
                    "selected_subjects": [str(x).strip()[:60] for x in sel_subs if str(x).strip()],
                    "hall_name": hall_name,
                    "custom_monthly_fee": student_fee,
                })
        elif data.get("student_name") is not None and str(data.get("student_name") or "").strip():
            try:
                sname = parse_text(data.get("student_name"), "Student name", required=True, max_len=120)
                sclass = parse_text(data.get("class_level") or "Class 9", "Student class", required=True, max_len=60)
                school_name = parse_text(data.get("school_name", ""), "School name", required=False, max_len=150)
                hall_name = parse_text(data.get("hall_name") or "Hall 1", "Hall name", required=True, max_len=50)
                student_fee = parse_money(data.get("student_fee", 0) or 0)
            except ValueError as err:
                return jsonify({"error": str(err)}), 400
            if sclass not in valid_classes:
                return jsonify({"error": "Select a valid student class."}), 400
            smode = data.get("subjects_mode") or "ALL"
            if smode not in ("ALL", "SPECIFIC"):
                return jsonify({"error": "Subjects mode must be ALL or SPECIFIC."}), 400
            sel_subs = data.get("selected_subjects") or []
            if not isinstance(sel_subs, list) or len(sel_subs) > 30:
                return jsonify({"error": "Selected subjects must be a list of up to 30 items."}), 400
            students_to_create.append({
                "name": sname,
                "class_level": sclass,
                "school_name": school_name,
                "subjects_mode": smode,
                "selected_subjects": [str(x).strip()[:60] for x in sel_subs if str(x).strip()],
                "hall_name": hall_name,
                "custom_monthly_fee": student_fee,
            })

        enrollment_mode = data.get("enrollment_mode", "LEGACY")
        if enrollment_mode not in ("LEGACY", "SUBJECT", "TEST_ONLY"):
            return jsonify({"error": "Invalid enrollment pricing mode."}), 400
        if enrollment_mode != "LEGACY":
            if not students_to_create:
                return jsonify({"error": "Add at least one student."}), 400
            plan = load_fee_plan()
            for student in students_to_create:
                subjects = student["selected_subjects"]
                if enrollment_mode == "SUBJECT":
                    result = fee_plan.compute_monthly_fee(plan, student["class_level"], subjects)
                    if not result["ok"]:
                        return jsonify({"error": f"{student['name']}: {result['error']}"}), 400
                    subjects = [line["subject"] for line in result["lines"]]
                    student["custom_monthly_fee"] = result["fee"]
                else:
                    if subjects:
                        try:
                            subjects = _validate_test_subjects(student["class_level"], subjects, plan)
                        except ValueError as err:
                            return jsonify({"error": f"{student['name']}: {err}"}), 400
                    student["custom_monthly_fee"] = 0
                student.update(subjects_mode="SPECIFIC", selected_subjects=subjects)
            family_fee = round(sum(st["custom_monthly_fee"] for st in students_to_create), 2)

        if custom_pw and len(custom_pw) < 4:
            return jsonify({"error": "Parent password must be at least 4 characters."}), 400
        if custom_pw in WEAK_BANNED_PASSWORDS:
            return jsonify({"error": "Please choose a stronger password than 123456, or leave blank to auto-generate one."}), 400

        phone_error = check_unique_guardian_phone(guardian_phone)
        if phone_error:
            return phone_error

        password = custom_pw or generate_unique_family_password(headers=headers)

        # 1. Create family
        fam_payload = {
            "guardian_name": guardian_name,
            "guardian_phone": guardian_phone,
            "address": address,
            "custom_monthly_fee": family_fee,
            "custom_due_day": due_day,
            "parent_pin": parent_pin,
            "password": password,
        }
        secure_fields = _password_storage_payload(password, "families")
        if secure_fields:
            fam_payload.update(secure_fields)
        r = _sb_post(f"{SUPABASE_URL}/rest/v1/families", headers=headers, json=fam_payload)
        if not r.ok and secure_fields and _password_schema_missing(r):
            state = _password_schema_state["families"]
            state.update({"available": False, "checked_at": time.time()})
            fam_payload.update({"password": password})
            fam_payload.pop("password_hash", None)
            fam_payload.pop("password_encrypted", None)
            r = _sb_post(f"{SUPABASE_URL}/rest/v1/families", headers=headers, json=fam_payload)
        if not r.ok:
            return _supabase_error_response(r, "Could not create family.")
        new_fam = r.json()[0]
        created_students = []

        # 2. Add one or more students
        for st in students_to_create:
            std_payload = {
                "family_id": new_fam["id"],
                "name": st["name"],
                "class_level": st["class_level"],
                "school_name": st["school_name"],
                "subjects_mode": st["subjects_mode"],
                "selected_subjects": st["selected_subjects"],
                "hall_name": st["hall_name"],
                "custom_monthly_fee": st["custom_monthly_fee"],
                "password": password,
            }
            secure_student_fields = _password_storage_payload(password, "students")
            if secure_student_fields:
                std_payload.update(secure_student_fields)
            student_response = _sb_post(
                f"{SUPABASE_URL}/rest/v1/students", headers=headers, json=std_payload
            )
            if not student_response.ok and secure_student_fields and _password_schema_missing(student_response):
                state = _password_schema_state["students"]
                state.update({"available": False, "checked_at": time.time()})
                std_payload.update({"password": password})
                std_payload.pop("password_hash", None)
                std_payload.pop("password_encrypted", None)
                student_response = _sb_post(
                    f"{SUPABASE_URL}/rest/v1/students", headers=headers, json=std_payload
                )
            if not student_response.ok:
                return jsonify({"error": "Family was created, but a student could not be saved."}), 502
            if isinstance(student_response.json(), list) and student_response.json():
                created_students.append(_admin_password_view(student_response.json()[0]))

        if enrollment_mode != "LEGACY":
            with _fee_store_lock:
                pricing = load_student_pricing()
                for student in created_students:
                    pricing[student["id"]] = {
                        "type": "TEST_ONLY" if enrollment_mode == "TEST_ONLY" else "TUITION",
                        "fee_mode": "SUBJECT" if enrollment_mode == "SUBJECT" else "LEGACY",
                    }
                _fee_store_set("student_pricing", pricing)

        if created_students:
            new_fam["students"] = created_students
        new_fam["password"] = password
        _admin_password_view(new_fam)
        new_fam["password"] = password
        return jsonify(new_fam), 201
    
    # GET families with linked students + parent login/push status
    families, families_error = fetch_all("families", {"select": "*,students(*)"})
    if not families_error:
        subs = load_push_subscriptions()
        push_counts = {}
        for s in subs:
            fid = s.get("family_id")
            if fid:
                push_counts[fid] = push_counts.get(fid, 0) + 1
        activity = load_parent_activity()
        pending_migrations = []
        for fam in families:
            if _needs_password_migration(fam):
                pending_migrations.append(("families", {
                    "id": fam.get("id"),
                    "password": fam.get("password"),
                    "password_hash": fam.get("password_hash"),
                    "password_encrypted": fam.get("password_encrypted"),
                }))
            for student in fam.get("students", []):
                if _needs_password_migration(student):
                    pending_migrations.append(("students", {
                        "id": student.get("id"),
                        "password": student.get("password"),
                        "password_hash": student.get("password_hash"),
                        "password_encrypted": student.get("password_encrypted"),
                    }))
            _admin_password_view(fam)
            fid = fam.get("id")
            p_count = push_counts.get(fid, 0)
            act = activity.get(fid) or {}
            fam["push_devices"] = p_count
            fam["push_subscribed"] = p_count > 0
            fam["last_login_at"] = act.get("last_login_at")
            fam["login_count"] = int(act.get("login_count") or 0)
            fam["has_logged_in"] = bool(act.get("last_login_at"))
        if pending_migrations:
            _start_background_password_migration(pending_migrations)
        return jsonify(families)
    return jsonify({"error": "Could not load families."}), 502
# ----------------- ADMIN ENDPOINT -----------------
@app.route("/api/admin/create-family-student", methods=["POST"])
def admin_create_family_student():
    # Verify admin token using constant-time comparison
    supplied_token = request.headers.get("X-Admin-Token") or ""
    if not ADMIN_TOKEN or not hmac.compare_digest(supplied_token, ADMIN_TOKEN):
        return jsonify({"error": "Unauthorized"}), 401

    data, json_err = require_json_object()
    if json_err:
        return json_err

    try:
        guardian_name = parse_text(data.get("guardian_name"), "guardian_name", required=True, max_len=120)
        fee = parse_money(data.get("fee", 0))
        due_day = parse_bounded_int(data.get("custom_due_day", 10), "custom_due_day", min_val=1, max_val=31, default=10)
        supplied_phone = parse_text(data.get("guardian_phone", ""), "guardian_phone", required=False, max_len=60)
        parent_pin = parse_text(data.get("parent_pin", "1234"), "parent_pin", required=False, max_len=12) or "1234"
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    raw_students = data.get("students", [])
    if not isinstance(raw_students, list) or len(raw_students) > 20:
        return jsonify({"error": "students must be a list of up to 20 entries."}), 400

    valid_classes = set(load_classes())
    cleaned_students = []
    for stu in raw_students:
        if not isinstance(stu, dict):
            return jsonify({"error": "Each student entry must be an object."}), 400
        try:
            first_name = parse_text(stu.get("first_name") or stu.get("name"), "student name", required=True, max_len=120)
            class_level = parse_text(stu.get("class_level") or "Class 9", "class_level", required=True, max_len=60)
            hall_name = parse_text(stu.get("hall_name") or "Hall 1", "hall_name", required=True, max_len=50)
            stu_phone = parse_text(stu.get("phone", "0000000000"), "student phone", required=False, max_len=40) or "0000000000"
            stu_fee = parse_money(stu.get("fee", 0) or 0)
        except ValueError as err:
            return jsonify({"error": str(err)}), 400
        if class_level not in valid_classes:
            return jsonify({"error": f"Invalid class_level: {class_level}."}), 400
        cleaned_students.append({
            "name": first_name,
            "class_level": class_level,
            "hall_name": hall_name,
            "phone": stu_phone,
            "custom_monthly_fee": stu_fee,
        })

    # Generate password for family and its students
    password = generate_password()

    # Build family payload – use unique placeholder phone if none supplied
    # (guardian_phone has a UNIQUE constraint in Supabase)
    if not supplied_phone or supplied_phone == "0000000000":
        import hashlib
        h = int(hashlib.md5(guardian_name.encode()).hexdigest(), 16) % 10_000_000_000
        placeholder_phone = str(h).zfill(10)
    else:
        placeholder_phone = supplied_phone

    headers = get_headers()
    fam_payload = {
        "guardian_name": guardian_name,
        "guardian_phone": placeholder_phone,
        "custom_monthly_fee": fee,
        "custom_due_day": due_day,
        "password": password,
        "parent_pin": parent_pin,
    }
    secure_fam_fields = _password_storage_payload(password, "families")
    if secure_fam_fields:
        fam_payload.update(secure_fam_fields)
    fam_resp = _sb_post(f"{SUPABASE_URL}/rest/v1/families", headers=headers, json=fam_payload)
    if not fam_resp.ok and secure_fam_fields and _password_schema_missing(fam_resp):
        _password_schema_state["families"].update({"available": False, "checked_at": time.time()})
        fam_payload.update({"password": password})
        fam_payload.pop("password_hash", None)
        fam_payload.pop("password_encrypted", None)
        fam_resp = _sb_post(f"{SUPABASE_URL}/rest/v1/families", headers=headers, json=fam_payload)
    if not fam_resp.ok:
        return _supabase_error_response(fam_resp, "Could not create family.")
    family_id = fam_resp.json()[0]["id"]

    created_student_ids = []
    for stu in cleaned_students:
        student_payload = {
            "family_id": family_id,
            "name": stu["name"],
            "class_level": stu["class_level"],
            "hall_name": stu["hall_name"],
            "phone": stu["phone"],
            "password": password,
            "custom_monthly_fee": stu["custom_monthly_fee"],
            "is_active": True,
        }
        secure_stu_fields = _password_storage_payload(password, "students")
        if secure_stu_fields:
            student_payload.update(secure_stu_fields)
        std_resp = _sb_post(f"{SUPABASE_URL}/rest/v1/students", headers=headers, json=student_payload)
        if not std_resp.ok and secure_stu_fields and _password_schema_missing(std_resp):
            _password_schema_state["students"].update({"available": False, "checked_at": time.time()})
            student_payload.update({"password": password})
            student_payload.pop("password_hash", None)
            student_payload.pop("password_encrypted", None)
            std_resp = _sb_post(f"{SUPABASE_URL}/rest/v1/students", headers=headers, json=student_payload)
        if not std_resp.ok:
            continue
        created_student_ids.append(std_resp.json()[0]["id"])

        phone = stu["phone"]
        if phone and phone != "0000000000":
            send_whatsapp(phone, password, family_id=family_id)

    return jsonify({"family_id": family_id, "student_ids": created_student_ids, "generated_password": password}), 201
@app.route("/api/students", methods=["GET", "POST"])
def handle_students():
    headers = get_headers()
    if request.method == "POST":
        data, json_err = require_json_object()
        if json_err:
            return json_err
        try:
            family_id = parse_text(data.get("family_id"), "Family id", required=True, max_len=80)
            student_name = parse_text(data.get("name"), "Student name", required=True, max_len=120)
            class_level = parse_text(data.get("class_level", "Class 9"), "Student class", required=True, max_len=60)
            school_name = parse_text(data.get("school_name", ""), "School name", required=False, max_len=150)
            hall_name = parse_text(data.get("hall_name", "Hall 1"), "Hall name", required=True, max_len=50)
            fee = parse_money(data.get("custom_monthly_fee", 0) or 0)
        except ValueError as err:
            return jsonify({"error": str(err)}), 400
        if class_level not in set(load_classes()):
            return jsonify({"error": "Select a valid student class."}), 400
        subjects_mode = data.get("subjects_mode", "ALL")
        if subjects_mode not in ("ALL", "SPECIFIC"):
            return jsonify({"error": "Subjects mode must be ALL or SPECIFIC."}), 400
        selected_subjects = data.get("selected_subjects", [])
        if not isinstance(selected_subjects, list) or len(selected_subjects) > 30:
            return jsonify({"error": "Selected subjects must be a list of up to 30 items."}), 400
        family_response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/families?id=eq.{family_id}&select=id,password,password_hash,password_encrypted",
            headers=headers,
        )
        if not family_response.ok or not family_response.json():
            return jsonify({"error": "Family not found."}), 404
        family_record = family_response.json()[0]
        family_password = _password_from_record(family_record)
        has_existing_password = bool(
            family_record.get("password") or family_record.get("password_hash") or family_record.get("password_encrypted")
        )
        if has_existing_password and not family_password:
            return jsonify({"error": "The saved family password cannot be decrypted. Restore PASSWORD_ENC_KEY before adding a sibling."}), 503
        if not family_password or family_password in WEAK_BANNED_PASSWORDS:
            family_password = generate_unique_family_password(headers=headers)
            update_payload = _password_storage_payload(family_password, "families") or {"password": family_password}
            update_response = _sb_patch(
                f"{SUPABASE_URL}/rest/v1/families",
                headers=headers,
                params={"id": f"eq.{family_id}"},
                json=update_payload,
            )
            if not update_response.ok and _password_schema_missing(update_response):
                _password_schema_state["families"].update({"available": False, "checked_at": time.time()})
                update_payload = {"password": family_password}
                _sb_patch(
                    f"{SUPABASE_URL}/rest/v1/families",
                    headers=headers,
                    params={"id": f"eq.{family_id}"},
                    json=update_payload,
                )
        std_payload = {
            "family_id": family_id,
            "name": student_name,
            "class_level": class_level,
            "school_name": school_name,
            "subjects_mode": subjects_mode,
            "selected_subjects": [str(x).strip()[:60] for x in selected_subjects if str(x).strip()],
            "hall_name": hall_name,
            "custom_monthly_fee": fee,
            "password": family_password,
            "is_active": True,
        }
        secure_student_fields = _password_storage_payload(family_password, "students")
        if secure_student_fields:
            std_payload.update(secure_student_fields)
        r = _sb_post(f"{SUPABASE_URL}/rest/v1/students", headers=headers, json=std_payload)
        if not r.ok and secure_student_fields and _password_schema_missing(r):
            _password_schema_state["students"].update({"available": False, "checked_at": time.time()})
            std_payload.update({"password": family_password})
            std_payload.pop("password_hash", None)
            std_payload.pop("password_encrypted", None)
            r = _sb_post(f"{SUPABASE_URL}/rest/v1/students", headers=headers, json=std_payload)
        if r.ok:
            return jsonify(_admin_password_view(r.json()[0])), 201
        return jsonify({"error": r.text}), r.status_code

    # GET students with family info (Admin sees passwords; Teacher never receives family/student passwords)
    rows, students_error = fetch_all(
        "students",
        {"select": "*,families(guardian_name,guardian_phone,custom_monthly_fee,custom_due_day)", "order": "class_level.asc,name.asc"},
    )
    if not students_error:
        allowed_halls = _get_allowed_teacher_halls()
        if allowed_halls is not None:
            rows = [s for s in rows if (s.get("hall_name") or "Hall 1") in allowed_halls]
        if session.get("role") == "teacher":
            rows = [{k: v for k, v in s.items() if k not in ("password", "password_hash", "password_encrypted")} for s in rows]
        elif session.get("role") == "admin":
            rows = [_admin_password_view(student) for student in rows]
        return jsonify(rows)
    return jsonify({"error": "Could not load students."}), 502

# ----------------- SINGLE-SCREEN ATTENDANCE (2-HALL SUPPORT) -----------------
LEAVE_MARKER_PREFIX = "[LEAVE]"
DRAFT_MARKER_RE = re.compile(r"^\[DRAFT(?::(PRESENT|ABSENT|LEAVE))?\]\s*")


def normalize_attendance_row(row):
    """Parse [DRAFT[:PREV]] and fallback [LEAVE] tags for Staff (Teacher & Admin) views."""
    if not isinstance(row, dict):
        return row
    raw_marked_by = str(row.get("marked_by") or "")
    rest = raw_marked_by
    is_draft = False
    prev_published = None

    draft_match = DRAFT_MARKER_RE.match(rest)
    if draft_match:
        is_draft = True
        prev_published = draft_match.group(1)  # None or 'PRESENT'|'ABSENT'|'LEAVE'
        rest = rest[draft_match.end():]

    status = row.get("status")
    has_leave_prefix = rest.startswith(LEAVE_MARKER_PREFIX)
    if has_leave_prefix:
        status = "LEAVE"
        rest = rest[len(LEAVE_MARKER_PREFIX):]

    if is_draft or has_leave_prefix:
        cleaned_mb = rest.strip() or "Admin"
    else:
        cleaned_mb = row.get("marked_by")

    published_status = prev_published if is_draft else status
    return {
        **row,
        "status": status,
        "marked_by": cleaned_mb,
        "is_draft": is_draft,
        "published_status": published_status,
    }


def normalize_attendance_row_for_parent(row):
    """Return ONLY finalized (Saved) attendance for Parent/Student views; hide unpublished drafts."""
    if not isinstance(row, dict):
        return None
    norm = normalize_attendance_row(row)
    pub_status = norm.get("published_status")
    if pub_status not in ("PRESENT", "ABSENT", "LEAVE"):
        return None
    return {
        **norm,
        "status": pub_status,
        "is_draft": False,
        "published_status": pub_status,
    }


def _prune_absent_notif_history(family_id, student_name, day_iso):
    """Remove today's in-app absent history item if a student's saved attendance was corrected to Present/Leave."""
    if not family_id or not student_name or not day_iso:
        return
    sname_lower = student_name.strip().lower()
    with _notif_history_lock:
        items = load_notif_history()
        filtered = [
            item for item in items
            if not (
                item.get("family_id") == family_id
                and item.get("kind") == "absent"
                and (day_iso in str(item.get("body") or "") or str(item.get("created_at") or "")[:10] == day_iso)
                and sname_lower in (f"{item.get('title', '')} {item.get('body', '')}").lower()
            )
        ]
        if len(filtered) != len(items):
            supabase_kv_set("parent_notif_history", filtered)
            try:
                with open(NOTIF_HISTORY_FILE, "w", encoding="utf-8") as f:
                    json.dump(filtered, f, ensure_ascii=False, indent=2)
            except OSError:
                pass


def _get_cached_active_students_for_attendance(headers):
    """Fetch active students (with family contact info) using pooled HTTPS + 30s TTL cache."""
    cached = _cache_get("active_students_att")
    if cached is not None:
        return cached, True
    rows, error = fetch_all(
        "students",
        {
            "is_active": "eq.true",
            "select": "id,family_id,name,class_level,hall_name,families(guardian_name,guardian_phone)",
            "order": "hall_name.asc,class_level.asc,name.asc",
        },
    )
    if error:
        return None, False
    _cache_set("active_students_att", rows, ttl_seconds=30)
    return rows, True


_partial_att_timers = {}
_partial_att_timers_lock = threading.Lock()


def send_push_to_teacher(teacher_name, title, body, tag="teacher-save-nudge"):
    """Send a push notification specifically to one teacher's subscribed device(s)."""
    if not (webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY):
        return {"sent": 0, "failed": 0}
    target = (teacher_name or "").strip().lower()
    if not target:
        return {"sent": 0, "failed": 0}
    subs = load_teacher_push_subscriptions()
    matched = [s for s in subs if (s.get("teacher_name") or "").strip().lower() == target and s.get("subscription")]
    if not matched:
        return {"sent": 0, "failed": 0}
    sent = 0
    failed = 0
    dead_endpoints = set()
    payload = json.dumps({"title": title, "body": body, "url": "/teacher", "tag": tag})
    for entry in matched:
        outcome, ep, _ = _deliver_single_push(entry["subscription"], payload)
        if outcome == "sent":
            sent += 1
        elif outcome == "expired":
            failed += 1
            dead_endpoints.add(ep)
        else:
            failed += 1
    if dead_endpoints:
        cleaned = [s for s in subs if (s.get("subscription") or {}).get("endpoint") not in dead_endpoints]
        save_teacher_push_subscriptions(cleaned)
    return {"sent": sent, "failed": failed}


def check_and_ping_unsaved_attendance(day_iso, teacher_name):
    """If a teacher started marking roll call (draft or partial) and hasn't finalized Save 20 mins later, send a friendly nudge."""
    key = (day_iso, (teacher_name or "").strip().lower())
    with _partial_att_timers_lock:
        _partial_att_timers.pop(key, None)

    headers = get_headers()
    students, ok = _get_cached_active_students_for_attendance(headers)
    if not ok or not students:
        return {"sent": 0, "skipped": "no_students"}
    r_att = _sb_get(
        f"{SUPABASE_URL}/rest/v1/attendance?attendance_date=eq.{day_iso}&select=student_id,status,marked_by",
        headers=headers,
    )
    if not r_att.ok:
        return {"sent": 0, "skipped": "att_fetch_failed"}

    att_map = {a["student_id"]: normalize_attendance_row(a) for a in r_att.json()}
    target_lower = (teacher_name or "").strip().lower()
    by_hall = {}
    touched_halls = set()
    for s in students:
        h = s.get("hall_name") or "Hall 1"
        bucket = by_hall.setdefault(h, {"total": 0, "saved": 0, "draft": 0})
        bucket["total"] += 1
        rec = att_map.get(s["id"])
        if rec:
            if rec.get("is_draft"):
                bucket["draft"] += 1
            else:
                bucket["saved"] += 1
            mb = (rec.get("marked_by") or "").strip().lower()
            if mb == target_lower:
                touched_halls.add(h)

    partial_halls = [
        (h, by_hall[h]["saved"], by_hall[h]["total"], by_hall[h]["draft"])
        for h in sorted(touched_halls)
        if by_hall[h]["saved"] < by_hall[h]["total"] or by_hall[h]["draft"] > 0
    ]
    if not partial_halls:
        return {"sent": 0, "skipped": "all_saved"}

    summary = ", ".join(
        f"{h} ({dr} unsaved draft)" if dr > 0 and sv == 0 else f"{h} ({sv}/{tot})"
        for h, sv, tot, dr in partial_halls
    )
    res = send_push_to_teacher(
        teacher_name,
        "PEMS Academy — Friendly Reminder",
        f"Hi {teacher_name}! You started roll call in {summary}. Don't forget to tap 'Save Attendance' to update parents!",
        tag=f"teacher-save-nudge-{day_iso}",
    )
    return {**res, "partial_halls": [h for h, _, _, _ in partial_halls]}


def _schedule_or_clear_partial_attendance_ping(day_iso, teacher_name, record_count, is_draft=False):
    """Schedule a 20-min reminder when a teacher saves draft toggles; cancel it when attendance is finalized."""
    if app.config.get("TESTING") or day_iso != pkt_today().isoformat():
        return
    tname = (teacher_name or "").strip()
    if not tname or tname.lower() in ("admin", "teacher"):
        return
    key = (day_iso, tname.lower())
    with _partial_att_timers_lock:
        if not is_draft and record_count > 0:
            existing = _partial_att_timers.pop(key, None)
            if existing:
                existing.cancel()
            return
        if key in _partial_att_timers:
            return
        timer = threading.Timer(1200.0, check_and_ping_unsaved_attendance, args=(day_iso, tname))
        timer.daemon = True
        _partial_att_timers[key] = timer
        timer.start()


def _with_legacy_leave_marker(marked_by_str):
    """Insert [LEAVE] after any [DRAFT...] prefix so normalize_attendance_row parses both cleanly."""
    raw = str(marked_by_str or "")
    m = DRAFT_MARKER_RE.match(raw)
    if m:
        prefix = raw[:m.end()].strip()
        rest = raw[m.end():].strip()
        return f"{prefix} {LEAVE_MARKER_PREFIX} {rest}".strip()
    return f"{LEAVE_MARKER_PREFIX} {raw}".strip()


@app.route("/api/attendance", methods=["GET", "POST"])
def handle_attendance():
    headers = get_headers()
    att_date = request.args.get("date", pkt_today().isoformat())
    hall_filter = request.args.get("hall", "ALL")

    if request.method == "POST":
        body = request.json or {}
        records = body.get("records", []) # list of {student_id, status}
        is_draft = bool(body.get("draft", False))
        if session.get("role") == "teacher" and session.get("teacher_name"):
            marked_by = session["teacher_name"]
        else:
            marked_by = body.get("marked_by", "Teacher")
        if not records:
            return jsonify({"message": "No records provided"}), 400

        valid_statuses = {"PRESENT", "ABSENT", "LEAVE"}
        validated_records = []
        for r in records:
            st = (r.get("status") or "PRESENT").upper()
            if st not in valid_statuses:
                return jsonify({"error": f"Invalid attendance status: {st}"}), 400
            validated_records.append((r["student_id"], st))

        if session.get("role") == "teacher" and not teacher_can_access_students(
            None, [student_id for student_id, _ in validated_records]
        ):
            return jsonify({"error": "You can only update attendance for students in your assigned halls."}), 403

        # 1. DRAFT MODE: Persist in Teacher & Admin Portals ONLY; never notify parents or alter Parent Portal
        if is_draft:
            prev_pub_map = {}
            try:
                sids = [sid for sid, _ in validated_records if sid]
                if sids:
                    r_prev = _sb_get(
                        f"{SUPABASE_URL}/rest/v1/attendance",
                        headers=headers,
                        params={
                            "attendance_date": f"eq.{att_date}",
                            "student_id": f"in.({','.join(sids)})",
                            "select": "student_id,status,marked_by",
                        },
                    )
                    if r_prev.ok:
                        for raw_a in r_prev.json():
                            norm_a = normalize_attendance_row(raw_a)
                            if norm_a.get("student_id"):
                                prev_pub_map[norm_a["student_id"]] = norm_a.get("published_status")
            except Exception:
                prev_pub_map = {}

            payload = []
            for sid, st in validated_records:
                prev_pub = prev_pub_map.get(sid)
                if prev_pub and prev_pub == st:
                    # Tapped back to the exact status already published to parents -> clear draft state cleanly
                    row_mb = marked_by
                elif prev_pub in valid_statuses:
                    row_mb = f"[DRAFT:{prev_pub}] {marked_by}".strip()
                else:
                    row_mb = f"[DRAFT] {marked_by}".strip()
                payload.append({
                    "attendance_date": att_date,
                    "student_id": sid,
                    "status": st,
                    "marked_by": row_mb,
                })

            upsert_headers = {**headers, "Prefer": "resolution=merge-duplicates,return=representation"}
            resp = _sb_post(
                f"{SUPABASE_URL}/rest/v1/attendance",
                headers=upsert_headers,
                params={"on_conflict": "attendance_date,student_id"},
                json=payload,
            )
            if resp.ok:
                _schedule_or_clear_partial_attendance_ping(att_date, marked_by, len(records), is_draft=True)
                return jsonify({"success": True, "draft": True, "count": len(records), "marked_by": marked_by})
            if "attendance_status_check" in (resp.text or ""):
                compat_payload = [
                    {**row, "status": "ABSENT", "marked_by": _with_legacy_leave_marker(row["marked_by"])}
                    if row["status"] == "LEAVE" else row
                    for row in payload
                ]
                compat_resp = _sb_post(
                    f"{SUPABASE_URL}/rest/v1/attendance",
                    headers=upsert_headers,
                    params={"on_conflict": "attendance_date,student_id"},
                    json=compat_payload,
                )
                if compat_resp.ok:
                    _schedule_or_clear_partial_attendance_ping(att_date, marked_by, len(records), is_draft=True)
                    return jsonify({"success": True, "draft": True, "count": len(records), "marked_by": marked_by})
                return jsonify({"error": compat_resp.text}), compat_resp.status_code
            return jsonify({"error": resp.text}), resp.status_code

        # 2. FINAL SAVE / PUBLISH MODE: Update Parent Portal & ping parents ONLY for newly finalized ABSENT students
        payload = [
            {
                "attendance_date": att_date,
                "student_id": sid,
                "status": st,
                "marked_by": marked_by,
            }
            for sid, st in validated_records
        ]

        newly_absent_ids = []
        corrected_from_absent_ids = []
        should_check_push = (
            att_date == pkt_today().isoformat()
            and (not app.config.get("TESTING") or app.config.get("TEST_ATTENDANCE_PUSH"))
        )
        if should_check_push:
            try:
                all_sids = [row["student_id"] for row in payload if row.get("student_id")]
                if all_sids:
                    r_prev = _sb_get(
                        f"{SUPABASE_URL}/rest/v1/attendance",
                        headers=headers,
                        params={
                            "attendance_date": f"eq.{att_date}",
                            "student_id": f"in.({','.join(all_sids)})",
                            "select": "student_id,status,marked_by",
                        },
                    )
                    prev_pub_absent = {
                        normalize_attendance_row(a).get("student_id")
                        for a in (r_prev.json() if r_prev.ok else [])
                        if normalize_attendance_row(a).get("published_status") == "ABSENT"
                    }
                    newly_absent_ids = [
                        row["student_id"] for row in payload
                        if row["status"] == "ABSENT" and row["student_id"] not in prev_pub_absent
                    ]
                    corrected_from_absent_ids = [
                        row["student_id"] for row in payload
                        if row["status"] != "ABSENT" and row["student_id"] in prev_pub_absent
                    ]
            except Exception:
                newly_absent_ids = []
                corrected_from_absent_ids = []

        def _notify_newly_absent_and_prune_corrected(absent_ids, corrected_ids, day_iso):
            try:
                if corrected_ids:
                    r_corr = _sb_get(
                        f"{SUPABASE_URL}/rest/v1/students",
                        headers=get_headers(),
                        params={"id": f"in.({','.join(corrected_ids)})", "select": "id,family_id,name"},
                    )
                    if r_corr.ok:
                        for stu in r_corr.json():
                            _prune_absent_notif_history(stu.get("family_id"), stu.get("name"), day_iso)
            except Exception:
                logging.exception("Failed pruning corrected absent history")

            if not absent_ids or not (webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY):
                return
            try:
                r_st = _sb_get(
                    f"{SUPABASE_URL}/rest/v1/students",
                    headers=get_headers(),
                    params={"id": f"in.({','.join(absent_ids)})", "select": "id,family_id,name,class_level"},
                )
                if not r_st.ok:
                    return
                all_subs = load_push_subscriptions()
                for stu in r_st.json():
                    fid = stu.get("family_id")
                    if not fid:
                        continue
                    sname = stu.get("name") or "Student"
                    scls = stu.get("class_level") or ""
                    send_push_to_family(
                        fid,
                        f"PEMS Academy — {sname} Absent",
                        f"Assalam-o-Alaikum, {sname} ({scls}) was marked Absent today ({day_iso}).",
                        url="/parent",
                        tag=f"absent-{stu.get('id')}-{day_iso}",
                        preloaded_subs=all_subs,
                    )
            except Exception:
                logging.exception("Failed sending absent push alerts")

        def _dispatch_post_save_notifications():
            if not (newly_absent_ids or corrected_from_absent_ids):
                return
            if app.config.get("TESTING"):
                _notify_newly_absent_and_prune_corrected(newly_absent_ids, corrected_from_absent_ids, att_date)
            else:
                threading.Thread(
                    target=_notify_newly_absent_and_prune_corrected,
                    args=(newly_absent_ids, corrected_from_absent_ids, att_date),
                    daemon=True,
                ).start()

        upsert_headers = {**headers, "Prefer": "resolution=merge-duplicates,return=representation"}
        resp = _sb_post(
            f"{SUPABASE_URL}/rest/v1/attendance",
            headers=upsert_headers,
            params={"on_conflict": "attendance_date,student_id"},
            json=payload,
        )
        if resp.ok:
            _dispatch_post_save_notifications()
            _schedule_or_clear_partial_attendance_ping(att_date, marked_by, len(records), is_draft=False)
            return jsonify({"success": True, "draft": False, "count": len(records), "marked_by": marked_by})
        if "attendance_status_check" in (resp.text or ""):
            # Database still has legacy (PRESENT, ABSENT) check constraint: store LEAVE permanently via [LEAVE] tag
            compat_payload = [
                {**row, "status": "ABSENT", "marked_by": _with_legacy_leave_marker(row["marked_by"])}
                if row["status"] == "LEAVE" else row
                for row in payload
            ]
            compat_resp = _sb_post(
                f"{SUPABASE_URL}/rest/v1/attendance",
                headers=upsert_headers,
                params={"on_conflict": "attendance_date,student_id"},
                json=compat_payload,
            )
            if compat_resp.ok:
                _dispatch_post_save_notifications()
                _schedule_or_clear_partial_attendance_ping(att_date, marked_by, len(records), is_draft=False)
                return jsonify({"success": True, "draft": False, "count": len(records), "marked_by": marked_by})
            return jsonify({"error": compat_resp.text}), compat_resp.status_code
        return jsonify({"error": resp.text}), resp.status_code

    # GET: return all active students joined with attendance for given date (pooled & parallel)
    def _fetch_att_rows():
        return fetch_all("attendance", {
            "attendance_date": f"eq.{att_date}",
            "select": "student_id,status,marked_by",
        })

    if app.config.get("TESTING"):
        students, std_ok = _get_cached_active_students_for_attendance(headers)
        att_rows, att_error = _fetch_att_rows()
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_std = pool.submit(_get_cached_active_students_for_attendance, headers)
            f_att = pool.submit(_fetch_att_rows)
            students, std_ok = f_std.result()
            att_rows, att_error = f_att.result()

    if not std_ok or att_error:
        return jsonify({"error": "Could not load attendance records."}), 502

    att_map = {a["student_id"]: normalize_attendance_row(a) for a in att_rows}

    result = []

    try:
        attendance_date = date.fromisoformat(att_date)
    except ValueError:
            attendance_date = pkt_today()

    if attendance_date.weekday() == 6:
        try:
            sunday_overrides = load_sunday_schedule()
        except (OSError, ValueError):
            logging.exception("Could not read Sunday schedule")
            return jsonify({"error": "Sunday schedule data could not be read."}), 500
        sunday_override = next((r for r in sunday_overrides if r.get("date") == attendance_date.isoformat()), None)
        if sunday_override:
            open_classes = set(sunday_override.get("classes") or [])
            students = [s for s in students if s.get("class_level") in open_classes]
        else:
            students = []

    allowed_halls = _get_allowed_teacher_halls()
    for s in students:
        hall = s.get("hall_name") or "Hall 1"
        if allowed_halls is not None and hall not in allowed_halls:
            continue
        if hall_filter != "ALL" and hall != hall_filter:
            continue
        s_id = s["id"]
        att_record = att_map.get(s_id, {})
        status = att_record.get("status", "PRESENT") # default to PRESENT
        marked_by = att_record.get("marked_by", "")
        is_draft = bool(att_record and att_record.get("is_draft"))
        fam = s.get("families") or {}
        result.append({
            "student_id": s_id,
            "family_id": s.get("family_id") or "",
            "name": s["name"],
            "class_level": s["class_level"],
            "hall_name": hall,
            "guardian_name": fam.get("guardian_name", ""),
            "guardian_phone": fam.get("guardian_phone", ""),
            "status": status,
            "marked_by": marked_by,
            "saved": bool(att_record and not is_draft),
            "is_draft": is_draft,
            "published_status": att_record.get("published_status") if att_record else None,
        })

    return jsonify(result)


@app.route("/api/attendance/hall-status")
def attendance_hall_status():
    """Return per-hall attendance completion status (Done / Partial / Not Taken) for a given date."""
    headers = get_headers()
    att_date = request.args.get("date", pkt_today().isoformat())

    def _fetch_att_rows():
        return fetch_all("attendance", {
            "attendance_date": f"eq.{att_date}",
            "select": "student_id,status,marked_by",
        })

    if app.config.get("TESTING"):
        students, std_ok = _get_cached_active_students_for_attendance(headers)
        att_rows, att_error = _fetch_att_rows()
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_std = pool.submit(_get_cached_active_students_for_attendance, headers)
            f_att = pool.submit(_fetch_att_rows)
            students, std_ok = f_std.result()
            att_rows, att_error = f_att.result()

    if not std_ok or att_error:
        return jsonify({"error": "Could not load hall attendance status."}), 502
    try:
        d_obj = date.fromisoformat(att_date)
    except ValueError:
        d_obj = pkt_today()
    if d_obj.weekday() == 6:
        try:
            sun_rec = next((r for r in load_sunday_schedule() if r.get("date") == d_obj.isoformat()), None)
        except Exception:
            sun_rec = None
        if sun_rec:
            open_classes = set(sun_rec.get("classes") or [])
            students = [s for s in students if s.get("class_level") in open_classes]
        else:
            students = []

    att_map = {a["student_id"]: normalize_attendance_row(a) for a in att_rows}
    halls_order = load_halls()
    allowed_halls = _get_allowed_teacher_halls()
    if allowed_halls is not None:
        halls_order = [h for h in halls_order if h in allowed_halls]
        students = [s for s in students if (s.get("hall_name") or "Hall 1") in allowed_halls]
    by_hall = {h: {"hall_name": h, "total": 0, "saved": 0, "draft": 0, "present": 0, "leave": 0, "absent": 0, "marked_by": set()} for h in halls_order}
    for s in students:
        h = s.get("hall_name") or "Hall 1"
        if h not in by_hall:
            by_hall[h] = {"hall_name": h, "total": 0, "saved": 0, "draft": 0, "present": 0, "leave": 0, "absent": 0, "marked_by": set()}
        bucket = by_hall[h]
        bucket["total"] += 1
        rec = att_map.get(s["id"])
        if rec:
            if rec.get("is_draft"):
                bucket["draft"] += 1
            else:
                bucket["saved"] += 1
            st = rec.get("status")
            if st == "PRESENT":
                bucket["present"] += 1
            elif st == "LEAVE":
                bucket["leave"] += 1
            elif st == "ABSENT":
                bucket["absent"] += 1
            mb = (rec.get("marked_by") or "").strip()
            if mb:
                bucket["marked_by"].add(mb)

    out_halls = []
    for h_name, b in by_hall.items():
        if b["total"] == 0 and b["saved"] == 0 and b["draft"] == 0:
            status = "NO_CLASS"
        elif b["draft"] > 0:
            status = "DRAFT"
        elif b["saved"] == 0:
            status = "NOT_TAKEN"
        elif b["saved"] >= b["total"]:
            status = "DONE"
        else:
            status = "PARTIAL"
        out_halls.append({
            "hall_name": h_name,
            "total": b["total"],
            "saved": b["saved"],
            "draft": b["draft"],
            "present": b["present"],
            "leave": b["leave"],
            "absent": b["absent"],
            "status": status,
            "marked_by": sorted(b["marked_by"]),
        })
    return jsonify({"date": att_date, "halls": out_halls})


@app.route("/api/attendance/history")
def attendance_history():
    headers = get_headers()
    today = pkt_today()
    default_start = today.replace(day=1).isoformat()
    start_str = (request.args.get("start_date") or default_start).strip()
    end_str = (request.args.get("end_date") or today.isoformat()).strip()
    hall_filter = (request.args.get("hall") or "ALL").strip()

    try:
        start_dt = date.fromisoformat(start_str)
        end_dt = date.fromisoformat(end_str)
    except ValueError:
        return jsonify({"error": "Invalid start_date or end_date. Use YYYY-MM-DD."}), 400
    if start_dt > end_dt:
        return jsonify({"error": "start_date cannot be after end_date."}), 400

    if app.config.get("TESTING"):
        students, students_error = fetch_all("students", {
                "is_active": "eq.true",
                "select": "id,name,class_level,hall_name,families(guardian_name,guardian_phone)",
                "order": "name.asc",
            })
        attendance_rows, attendance_error = fetch_all("attendance", {
                "and": f"(attendance_date.gte.{start_dt.isoformat()},attendance_date.lte.{end_dt.isoformat()})",
                "select": "attendance_date,student_id,status,marked_by",
                "order": "attendance_date.asc",
            })
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_std = pool.submit(fetch_all, "students", {
                    "is_active": "eq.true",
                    "select": "id,name,class_level,hall_name,families(guardian_name,guardian_phone)",
                    "order": "name.asc",
                })
            f_att = pool.submit(fetch_all, "attendance", {
                    "and": f"(attendance_date.gte.{start_dt.isoformat()},attendance_date.lte.{end_dt.isoformat()})",
                    "select": "attendance_date,student_id,status,marked_by",
                    "order": "attendance_date.asc",
                })
            students, students_error = f_std.result()
            attendance_rows, attendance_error = f_att.result()
    if students_error or attendance_error:
        return jsonify({"error": "Could not load attendance history."}), 502

    allowed_halls = _get_allowed_teacher_halls()
    if allowed_halls is not None:
        students = [s for s in students if (s.get("hall_name") or "Hall 1") in allowed_halls]
    if hall_filter and hall_filter != "ALL":
        students = [s for s in students if (s.get("hall_name") or "Hall 1") == hall_filter]

    # Load configured custom Sundays within the requested range
    custom_sundays_by_date = {}
    try:
        for rec in load_sunday_schedule():
            rec_date = rec.get("date", "")
            if start_dt.isoformat() <= rec_date <= end_dt.isoformat():
                custom_sundays_by_date[rec_date] = {
                    "classes": set(rec.get("classes") or []),
                    "note": rec.get("note") or "",
                }
    except (OSError, ValueError):
        logging.exception("Could not read Sunday schedule for history")

    # Map attendance records: student_id -> { date_str: status }
    att_by_student = {}
    dates_by_student = {}
    for raw_row in attendance_rows:
        row = normalize_attendance_row(raw_row)
        sid = row.get("student_id")
        dstr = row.get("attendance_date")
        status = row.get("published_status")
        if not sid or not dstr or status not in ("PRESENT", "ABSENT", "LEAVE"):
            continue
        att_by_student.setdefault(sid, {})[dstr] = status
        dates_by_student.setdefault(sid, set()).add(dstr)

    # Group students by class_level
    students_by_class = {}
    for s in students:
        cls = s.get("class_level") or "Unassigned"
        students_by_class.setdefault(cls, []).append(s)

    class_order = {cls: idx for idx, cls in enumerate(load_classes())}
    ordered_classes = sorted(
        students_by_class.keys(),
        key=lambda c: (class_order.get(c, 999), c),
    )

    classes_payload = []
    grand_present = 0
    grand_absent = 0
    all_custom_sunday_dates = set()

    for cls in ordered_classes:
        cls_students = sorted(students_by_class[cls], key=lambda s: (s.get("name") or "").lower())
        cls_date_set = set()
        for s in cls_students:
            cls_date_set.update(dates_by_student.get(s["id"], set()))
        # Also include any custom Sundays configured for this class even if not marked yet
        for dstr, info in custom_sundays_by_date.items():
            if cls in info["classes"]:
                cls_date_set.add(dstr)

        sorted_dates = sorted(cls_date_set)
        date_meta = []
        for dstr in sorted_dates:
            try:
                is_sun = date.fromisoformat(dstr).weekday() == 6
            except ValueError:
                is_sun = False
            cs_info = custom_sundays_by_date.get(dstr)
            is_custom_sun = is_sun and (bool(cs_info and cls in cs_info["classes"]) or any(dstr in dates_by_student.get(s["id"], set()) for s in cls_students))
            if is_custom_sun:
                all_custom_sunday_dates.add(dstr)
            date_meta.append({
                "date": dstr,
                "is_sunday": is_sun,
                "is_custom_sunday": is_custom_sun,
                "sunday_note": (cs_info or {}).get("note", "") if is_custom_sun else "",
            })

        sunday_date_set = {d["date"] for d in date_meta if d["is_custom_sunday"]}
        cls_present = 0
        cls_absent = 0
        student_rows = []
        for s in cls_students:
            rec_map = att_by_student.get(s["id"], {})
            present_days = sum(1 for st in rec_map.values() if st == "PRESENT")
            absent_days = sum(1 for st in rec_map.values() if st == "ABSENT")
            leave_days = sum(1 for st in rec_map.values() if st == "LEAVE")
            total_marked = present_days + absent_days
            rate = round((present_days / total_marked) * 100) if total_marked else None
            sun_present = sum(1 for d, st in rec_map.items() if d in sunday_date_set and st == "PRESENT")
            sun_absent = sum(1 for d, st in rec_map.items() if d in sunday_date_set and st == "ABSENT")
            cls_present += present_days
            cls_absent += absent_days
            fam = s.get("families") or {}
            student_rows.append({
                "student_id": s["id"],
                "name": s.get("name", ""),
                "hall_name": s.get("hall_name") or "Hall 1",
                "guardian_name": fam.get("guardian_name", ""),
                "present_days": present_days,
                "absent_days": absent_days,
                "leave_days": leave_days,
                "total_marked": total_marked,
                "attendance_rate": rate,
                "sunday_present": sun_present,
                "sunday_absent": sun_absent,
                "records": rec_map,
            })

        cls_total = cls_present + cls_absent
        grand_present += cls_present
        grand_absent += cls_absent
        classes_payload.append({
            "class_level": cls,
            "student_count": len(student_rows),
            "dates": date_meta,
            "custom_sundays_count": len(sunday_date_set),
            "total_present": cls_present,
            "total_absent": cls_absent,
            "attendance_rate": round((cls_present / cls_total) * 100) if cls_total else None,
            "students": student_rows,
        })

    grand_total = grand_present + grand_absent
    return jsonify({
        "start_date": start_dt.isoformat(),
        "end_date": end_dt.isoformat(),
        "hall": hall_filter,
        "totals": {
            "total_classes": len(classes_payload),
            "total_students": len(students),
            "total_present": grand_present,
            "total_absent": grand_absent,
            "attendance_rate": round((grand_present / grand_total) * 100) if grand_total else None,
            "custom_sundays_count": len(all_custom_sunday_dates),
        },
        "classes": classes_payload,
    })

# ----------------- FEES & DEFAULTERS -----------------
def resolve_fee_month_name(raw_month):
    """Accept 'YYYY-MM' or 'Month YYYY'; default to current Pakistan month."""
    val = (raw_month or "").strip()
    if not val:
        return pkt_now().strftime("%B %Y")
    try:
        return datetime.strptime(val, "%Y-%m").strftime("%B %Y")
    except ValueError:
        pass
    try:
        return datetime.strptime(val, "%B %Y").strftime("%B %Y")
    except ValueError:
        return None


@app.route("/api/fees")
def get_fees():
    headers = get_headers()
    current_month_name = resolve_fee_month_name(request.args.get("month"))
    if not current_month_name:
        return jsonify({"error": "Invalid month format. Use YYYY-MM."}), 400
    if app.config.get("TESTING"):
        r_set = _sb_get(f"{SUPABASE_URL}/rest/v1/academy_settings?select=*", headers=headers)
        if not r_set.ok:
            return jsonify({"error": "Could not load fee settings."}), 502
        settings = r_set.json()[0] if r_set.json() else {"online_extra_fee": 100}
        families, families_error = fetch_all("families", {"select": "*,students(id,name,class_level,custom_monthly_fee,is_active)"})
        invoices, invoices_error = fetch_all("fee_invoices", {"month_year": f"eq.{current_month_name}", "select": "*"})
    else:
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_set = pool.submit(get_cached_academy_settings, headers)
            f_fam = pool.submit(fetch_all, "families", {"select": "*,students(id,name,class_level,custom_monthly_fee,is_active)"})
            f_inv = pool.submit(fetch_all, "fee_invoices", {"month_year": f"eq.{current_month_name}", "select": "*"})
            settings, set_ok = f_set.result()
            families, families_error = f_fam.result()
            invoices, invoices_error = f_inv.result()
        if not set_ok:
            return jsonify({"error": "Could not load fee settings."}), 502
        settings = settings or {"online_extra_fee": 100}
    surcharge = settings.get("online_extra_fee", 100)

    if families_error:
        return jsonify({"error": "Could not load fee families."}), 502

    if invoices_error:
        return jsonify({
            "error": "Could not load monthly invoices. Apply the student-payment invoice migration first."
        }), 502
    cached_schema_ready = _cache_get("student_invoice_schema_ready")
    if cached_schema_ready is True:
        student_invoice_schema_ready = True
    else:
        r_student_invoice_schema = _sb_get(
            f"{SUPABASE_URL}/rest/v1/fee_invoices?select=student_id&limit=1",
            headers=headers,
        )
        if not r_student_invoice_schema.ok and not (
            "student_id" in r_student_invoice_schema.text
            and "does not exist" in r_student_invoice_schema.text
        ):
            return jsonify({"error": "Could not verify individual fee payment support."}), 502
        student_invoice_schema_ready = r_student_invoice_schema.ok
        if student_invoice_schema_ready:
            _cache_set("student_invoice_schema_ready", True, ttl_seconds=3600)
    family_invoices = {}
    student_invoices = {}
    for invoice in invoices:
        if invoice.get("student_id"):
            student_invoices[invoice["student_id"]] = invoice
        else:
            family_invoices[invoice["family_id"]] = invoice

    defaulters = []
    all_fees = []

    enrollment_requests = _fee_store_get("parent_enrollment_requests", {})
    pricing = load_student_pricing()
    for f in families:
        f = _family_with_approved_tuition(f, current_month_name, enrollment_requests)
        f_id = f["id"]
        due_day = f.get("custom_due_day", 10)
        family_invoice = family_invoices.get(f_id)
        inactive_family = not _family_is_billable(f)
        if inactive_family and not (family_invoice and family_invoice.get("status") == "PAID"):
            # Deactivated families are not billed. A payment already received this month
            # stays listed (marked Inactive) so the month's totals still add up.
            continue
        student_invoices_for_family = {
            student["id"]: student_invoices[student["id"]]
            for student in f.get("students", [])
            if student.get("is_active", True) and student["id"] in student_invoices
        }
        summary = summarize_family_fee(f, family_invoice, student_invoices_for_family)
        base_fee = summary["base_fee"]
        online_fee = base_fee + surcharge

        # Sibling names
        kids = [
            s["name"] + f" ({s['class_level']})"
            for s in f.get("students", [])
            if s.get("is_active", True)
        ]

        # Paid child by child counts as paid too, so decide from the summary, not only the family invoice.
        is_overdue = (is_fee_overdue(f, family_invoice, month_name=current_month_name) and not inactive_family
                      and summary["status"] not in ("PAID", "VERIFICATION_PENDING"))
        days_overdue = (pkt_today().day - due_day) if is_overdue else 0

        active = [student for student in f.get("students", []) if student.get("is_active", True)]
        test_only_family = bool(active) and all(pricing.get(student["id"], {}).get("type") == "TEST_ONLY"
                                                for student in active)
        fee_item = {
            "family_id": f_id,
            "guardian_name": f["guardian_name"],
            "test_only_family": test_only_family,
            "inactive": inactive_family,
            "guardian_phone": f["guardian_phone"],
            "kids": kids,
            "base_fee": base_fee,
            "online_fee": online_fee,
            "amount_paid": summary["amount_paid"],
            "balance_due": summary["balance_due"],
            "billing_mode": summary["billing_mode"],
            "student_payments": summary["student_payments"],
            "due_day": due_day,
            "status": summary["status"],
            "payment_method": summary["payment_method"],
            "transaction_ref": (family_invoice or {}).get("transaction_ref"),
            "is_overdue": is_overdue,
            "days_overdue": days_overdue,
            "invoice_id": (family_invoice or {}).get("id")
        }
        all_fees.append(fee_item)
        if is_overdue:
            defaulters.append(fee_item)

    return jsonify({
        "month_year": current_month_name,
        "online_extra_fee": surcharge,
        "fees": all_fees,
        "defaulters": defaulters,
        "settings": settings,
        "student_invoice_schema_ready": student_invoice_schema_ready,
    })


@app.route("/api/fees/mark-paid", methods=["POST"])
def set_fee_paid():
    data, json_err = require_json_object()
    if json_err:
        return json_err
    family_id = data.get("family_id")
    student_id = data.get("student_id")
    is_paid = data.get("is_paid")
    payment_method = data.get("payment_method", "CASH")
    if not family_id:
        return jsonify({"error": "Family id is required."}), 400
    request_id, request_id_error = _parse_payment_request_id(data)
    if request_id_error:
        return jsonify({"error": request_id_error}), 400
    previous_result, belongs_to_other_family = _payment_request_lookup(request_id, family_id)
    if belongs_to_other_family:
        return jsonify({"error": "Payment request ID belongs to another family."}), 403
    if previous_result is not None:
        return jsonify(previous_result)
    if not isinstance(is_paid, bool):
        return jsonify({"error": "Paid status must be true or false."}), 400
    if payment_method not in ("CASH", "JAZZCASH", "EASYPAISA"):
        return jsonify({"error": "Select Cash, JazzCash, or EasyPaisa."}), 400

    family_response = _sb_get(
        f"{SUPABASE_URL}/rest/v1/families",
        headers=get_headers(),
        params={
            "id": f"eq.{family_id}",
            "select": "id,custom_monthly_fee,custom_due_day,students(id,name,class_level,custom_monthly_fee,is_active)",
        },
    )
    if not family_response.ok:
        return jsonify({"error": "Could not load the family fee details."}), 502
    if not family_response.json():
        return jsonify({"error": "Family not found."}), 404
    month_year = resolve_fee_month_name(data.get("month") or data.get("month_year"))
    if not month_year:
        return jsonify({"error": "Invalid month format."}), 400
    family = _family_with_approved_tuition(family_response.json()[0], month_year)
    students = [student for student in family.get("students", []) if student.get("is_active", True)]
    billing_mode = family_billing_mode(family)
    family_invoice, error, status_code = find_fee_invoice(family_id, month_year)
    if error:
        return jsonify({"error": error}), status_code

    if student_id:
        if billing_mode != "STUDENT":
            return jsonify({
                "error": "Individual fee marking is available after every active sibling has an individual fee totaling the family fee."
            }), 409
        if family_invoice and family_invoice.get("status") == "PAID":
            return jsonify({"error": "The family invoice is already paid. Unmark the family before changing individual payments."}), 409
        student = next((item for item in students if item["id"] == student_id), None)
        if not student:
            return jsonify({"error": "Active student not found in this family."}), 404
        invoice_student_id = student_id
        try:
            amount = parse_money(student.get("custom_monthly_fee") or 0)
        except ValueError as err:
            return jsonify({"error": f"Stored student fee is invalid: {err}"}), 502
    else:
        invoice_student_id = None
        try:
            amount = (
                sum(parse_money(student.get("custom_monthly_fee") or 0) for student in students)
                if billing_mode == "STUDENT"
                else parse_money(family.get("custom_monthly_fee") or 0)
            )
        except ValueError as err:
            return jsonify({"error": f"Stored family fee is invalid: {err}"}), 502

    surcharge = 0
    if is_paid and payment_method != "CASH":
        settings_response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/academy_settings?id=eq.1",
            headers=get_headers(),
        )
        if not settings_response.ok:
            return jsonify({"error": "Could not load the online payment surcharge."}), 502
        settings = settings_response.json()[0] if settings_response.json() else {}
        try:
            surcharge = parse_money(settings.get("online_extra_fee", 100))
        except ValueError as err:
            return jsonify({"error": f"Stored surcharge is invalid: {err}"}), 502

    invoice_payload = {
        "due_date": pkt_today().isoformat(),
        "base_fee": amount,
        "online_surcharge": surcharge,
        "status": "PAID" if is_paid else "PENDING",
        "payment_method": payment_method if is_paid else None,
        "paid_at": pkt_now().isoformat() if is_paid else None,
        "transaction_ref": None,
    }
    invoice, error, status_code = save_fee_invoice(
        family_id, month_year, invoice_student_id, invoice_payload
    )
    if error:
        return jsonify({"error": error}), status_code
    result = {"success": True, "invoice": invoice, "billing_mode": billing_mode}
    result = _payment_request_store(request_id, family_id, month_year, result)
    return jsonify(result)


@app.route("/api/fees/receive-cash", methods=["POST"])
def receive_cash():
    data, json_err = require_json_object()
    if json_err:
        return json_err
    family_id = (data.get("family_id") or "").strip()
    if not family_id:
        return jsonify({"error": "Family id is required."}), 400
    request_id, request_id_error = _parse_payment_request_id(data)
    if request_id_error:
        return jsonify({"error": request_id_error}), 400
    previous_result, belongs_to_other_family = _payment_request_lookup(request_id, family_id)
    if belongs_to_other_family:
        return jsonify({"error": "Payment request ID belongs to another family."}), 403
    if previous_result is not None:
        return jsonify(previous_result)
    try:
        amount = parse_money(data.get("amount"), allow_zero=False)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    current_month_name = pkt_now().strftime("%B %Y")
    today_str = pkt_today().isoformat()
    summary, existing_invoice, balance_error, balance_status = _family_fee_summary_for_month(family_id, current_month_name)
    if balance_error:
        return jsonify({"error": balance_error}), balance_status
    if summary["status"] == "PAID":
        result = {"success": True, "invoice": existing_invoice, "already_paid": True}
        result = _payment_request_store(request_id, family_id, current_month_name, result)
        return jsonify(result)
    if summary["billing_mode"] == "STUDENT" and summary["status"] == "PARTIALLY_PAID":
        return jsonify({"error": "Record the remaining student fees individually; a family cash amount cannot safely mark them all paid."}), 409
    balance_due = parse_money(summary["balance_due"])
    if amount > balance_due:
        return jsonify({"error": "Cash amount is greater than the remaining balance."}), 400
    if amount < balance_due:
        return jsonify({"error": "Cash amount is below the remaining balance. Use individual student payments for partial fees."}), 409

    invoice_payload = {
        "family_id": family_id,
        "month_year": current_month_name,
        "due_date": today_str,
        "base_fee": amount,
        "online_surcharge": 0,
        "status": "PAID",
        "payment_method": "CASH",
        "paid_at": pkt_now().isoformat()
    }
    invoice, error, status_code = save_fee_invoice(
        family_id, current_month_name, None, invoice_payload
    )
    if error:
        return jsonify({"error": error}), status_code
    result = {"success": True, "invoice": invoice}
    result = _payment_request_store(request_id, family_id, current_month_name, result)
    return jsonify(result)

@app.route("/api/fees/approve-online", methods=["POST"])
def approve_online():
    data, json_err = require_json_object()
    if json_err:
        return json_err
    family_id = (data.get("family_id") or "").strip()
    if not family_id:
        return jsonify({"error": "Family id is required."}), 400
    request_id, request_id_error = _parse_payment_request_id(data)
    if request_id_error:
        return jsonify({"error": request_id_error}), 400
    previous_result, belongs_to_other_family = _payment_request_lookup(request_id, family_id)
    if belongs_to_other_family:
        return jsonify({"error": "Payment request ID belongs to another family."}), 403
    if previous_result is not None:
        return jsonify(previous_result)
    try:
        amount = parse_money(data.get("amount"), allow_zero=False)
        surcharge = parse_money(data.get("online_surcharge", 100))
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    payment_method = data.get("payment_method", "JAZZCASH") # or EASYPAISA
    if payment_method not in ("JAZZCASH", "EASYPAISA"):
        return jsonify({"error": "Select JazzCash or EasyPaisa."}), 400
    tx_ref = str(data.get("transaction_ref", "TRANS123") or "").strip()
    if len(tx_ref) > 120:
        return jsonify({"error": "Transaction reference is too long."}), 400
    current_month_name = pkt_now().strftime("%B %Y")
    today_str = pkt_today().isoformat()
    summary, existing_invoice, balance_error, balance_status = _family_fee_summary_for_month(family_id, current_month_name)
    if balance_error:
        return jsonify({"error": balance_error}), balance_status
    if summary["status"] == "PAID":
        if existing_invoice and str(existing_invoice.get("transaction_ref") or "").strip().casefold() == tx_ref.casefold():
            result = {"success": True, "invoice": existing_invoice, "already_approved": True}
            result = _payment_request_store(request_id, family_id, current_month_name, result)
            return jsonify(result)
        return jsonify({"error": "This month's fee has already been approved."}), 409
    if summary["billing_mode"] == "STUDENT" and summary["status"] == "PARTIALLY_PAID":
        return jsonify({"error": "Approve the remaining student fees individually; a family payment cannot safely mark them all paid."}), 409
    balance_due = parse_money(summary["balance_due"])
    if amount > balance_due:
        return jsonify({"error": "Approved amount is greater than the remaining balance."}), 400
    if amount < balance_due:
        return jsonify({"error": "Approved amount is below the remaining balance."}), 409

    invoice_payload = {
        "family_id": family_id,
        "month_year": current_month_name,
        "due_date": today_str,
        "base_fee": amount,
        "online_surcharge": surcharge,
        "status": "PAID",
        "payment_method": payment_method,
        "transaction_ref": tx_ref,
        "paid_at": pkt_now().isoformat()
    }
    invoice, error, status_code = save_fee_invoice(
        family_id, current_month_name, None, invoice_payload
    )
    if error:
        return jsonify({"error": error}), status_code
    result = {"success": True, "invoice": invoice}
    result = _payment_request_store(request_id, family_id, current_month_name, result)
    return jsonify(result)

# ----------------- ANNOUNCEMENTS -----------------
@app.route("/api/announcements", methods=["GET", "POST"])
def handle_announcements():
    headers = get_headers()
    if request.method == "POST":
        data, json_err = require_json_object()
        if json_err:
            return json_err
        raw_classes = data.get("target_classes")
        if isinstance(raw_classes, list) and raw_classes:
            cleaned = [str(c).strip() for c in raw_classes if str(c).strip()]
            if "ALL" in cleaned:
                target_list = ["ALL"]
            else:
                valid_classes_list = load_classes()
                if any(c not in valid_classes_list for c in cleaned):
                    return jsonify({"error": "Select valid announcement classes."}), 400
                target_list = sorted(set(cleaned), key=lambda c: valid_classes_list.index(c))
        else:
            valid_classes_list = load_classes()
            try:
                single = parse_text(data.get("target_class") or "ALL", "Target class", required=True, max_len=60)
            except ValueError as err:
                return jsonify({"error": str(err)}), 400
            if single != "ALL" and single not in valid_classes_list:
                return jsonify({"error": "Select a valid announcement class."}), 400
            target_list = [single]

        target_str = "ALL" if target_list == ["ALL"] else ", ".join(target_list)
        try:
            title = parse_text(data.get("title"), "Headline", required=True, max_len=160)
            message = parse_text(data.get("message"), "Message", required=True, max_len=2000)
        except ValueError as err:
            return jsonify({"error": str(err)}), 400

        payload = {
            "title": title,
            "message": message,
            "target_class": target_str,
        }
        r = _sb_post(f"{SUPABASE_URL}/rest/v1/announcements", headers=headers, json=payload)
        if not r.ok:
            return jsonify({"error": r.text}), r.status_code

        created = r.json()[0] if r.json() else payload
        _cache_invalidate("announcements_top10", "announcements_top30")
        push_sent = 0
        if data.get("send_push", True) and webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY:
            subs = load_push_subscriptions()
            if subs:
                if target_str == "ALL":
                    target_family_ids = {s.get("family_id") for s in subs if s.get("family_id")}
                else:
                    student_rows, _ = fetch_all("students", {"is_active": "eq.true", "select": "family_id,class_level"})
                    target_set = set(target_list)
                    target_family_ids = {
                        row["family_id"]
                        for row in (student_rows or [])
                        if row.get("family_id") and row.get("class_level") in target_set
                    }
                for fid in target_family_ids:
                    res = send_push_to_family(
                        fid,
                        f"PEMS Academy — {title}",
                        message,
                        url="/parent",
                        tag=f"ann-{created.get('id', 'notice')}",
                        preloaded_subs=subs,
                    )
                    push_sent += res.get("sent", 0)

        created["push_sent"] = push_sent
        return jsonify(created), 201

    announcements, error = fetch_all(
        "announcements",
        {"target_class": f"neq.{SYS_STORE_CLASS}", "order": "created_at.desc"},
    )
    if error:
        return jsonify([]), getattr(error, "status_code", 502)
    return jsonify([a for a in announcements if a.get("target_class") != SYS_STORE_CLASS])


@app.route("/api/announcements/<ann_id>", methods=["DELETE"])
def delete_announcement(ann_id):
    r = _sb_delete(f"{SUPABASE_URL}/rest/v1/announcements", headers=get_headers(), params={"id": f"eq.{ann_id}"})
    if r.ok:
        _cache_invalidate("announcements_top10", "announcements_top30")
        return jsonify({"success": True, "deleted": ann_id})
    return jsonify({"error": r.text}), r.status_code


# ----------------- EDITABLE ANNOUNCEMENT TEMPLATES -----------------
ANN_TEMPLATES_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "announcement_templates.json")
DEFAULT_ANN_TEMPLATES = [
    {
        "id": "rain",
        "label": "🌧️ Rainy Day Off",
        "title": "Rainy Day — Academy Closed Today",
        "message": "Assalam-o-Alaikum, due to heavy rain, PEMS Academy is closed today. Stay safe at home!",
    },
    {
        "id": "off_today",
        "label": "🏠 Academy Off Today",
        "title": "Academy Closed Today",
        "message": "Assalam-o-Alaikum, PEMS Academy is off today. Classes will resume as per normal schedule tomorrow.",
    },
    {
        "id": "holiday",
        "label": "🏫 Academy Off Tomorrow",
        "title": "Holiday Notice — Academy Off Tomorrow",
        "message": "Assalam-o-Alaikum, PEMS Academy will remain closed tomorrow. Classes will resume as per normal schedule.",
    },
    {
        "id": "test",
        "label": "📝 Test Reminder",
        "title": "Class Test Reminder",
        "message": "Assalam-o-Alaikum, there is an important class test tomorrow. Please ensure your child comes prepared and on time.",
    },
    {
        "id": "timing",
        "label": "⏰ Timing Change",
        "title": "Academy Timing Update",
        "message": "Assalam-o-Alaikum, please note that academy timings have been updated. Kindly send and pick up your child according to the new schedule.",
    },
    {
        "id": "sunday",
        "label": "☀️ Sunday Class",
        "title": "Special Sunday Class",
        "message": "Assalam-o-Alaikum, a special class is scheduled for this Sunday at PEMS Academy. Attendance is mandatory.",
    },
]


def load_ann_templates():
    remote = supabase_kv_get("announcement_templates")
    if isinstance(remote, list) and remote:
        return remote
    if not os.path.exists(ANN_TEMPLATES_FILE):
        return [dict(t) for t in DEFAULT_ANN_TEMPLATES]
    try:
        with open(ANN_TEMPLATES_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list) and data:
            return data
    except (OSError, ValueError):
        pass
    return [dict(t) for t in DEFAULT_ANN_TEMPLATES]


def save_ann_templates(templates):
    supabase_kv_set("announcement_templates", templates)
    try:
        with open(ANN_TEMPLATES_FILE, "w", encoding="utf-8") as f:
            json.dump(templates, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


@app.route("/api/announcement-templates", methods=["GET", "POST"])
def handle_ann_templates():
    templates = load_ann_templates()
    if request.method == "GET":
        return jsonify({"templates": templates})

    data = request.json or {}
    label = (data.get("label") or "").strip()
    title = (data.get("title") or "").strip()
    message = (data.get("message") or "").strip()
    if not label or not title or not message:
        return jsonify({"error": "Label, headline, and message are required."}), 400
    new_tpl = {
        "id": f"tpl-{secrets.token_hex(4)}",
        "label": label[:40],
        "title": title,
        "message": message,
    }
    templates.append(new_tpl)
    save_ann_templates(templates)
    return jsonify({"template": new_tpl, "templates": templates}), 201


@app.route("/api/announcement-templates/<tpl_id>", methods=["PATCH", "DELETE"])
def modify_ann_template(tpl_id):
    templates = load_ann_templates()
    idx = next((i for i, t in enumerate(templates) if t.get("id") == tpl_id), None)
    if idx is None:
        return jsonify({"error": "Template not found."}), 404

    if request.method == "DELETE":
        templates.pop(idx)
        save_ann_templates(templates)
        return jsonify({"success": True, "templates": templates})

    data = request.json or {}
    label = (data.get("label") or templates[idx]["label"]).strip()
    title = (data.get("title") or templates[idx]["title"]).strip()
    message = (data.get("message") or templates[idx]["message"]).strip()
    if not label or not title or not message:
        return jsonify({"error": "Label, headline, and message are required."}), 400
    templates[idx] = {"id": tpl_id, "label": label[:40], "title": title, "message": message}
    save_ann_templates(templates)
    return jsonify({"template": templates[idx], "templates": templates})

# ----------------- QUIZZES & MARKS -----------------
@app.route("/api/quizzes", methods=["GET", "POST"])
def handle_quizzes():
    headers = get_headers()
    if request.method == "POST":
        data, json_err = require_json_object()
        if json_err:
            return json_err
        try:
            class_level = parse_text(data.get("class_level"), "Quiz class", required=True, max_len=60)
            title = parse_text(data.get("title"), "Quiz title", required=True, max_len=160)
            subject = parse_text(data.get("subject"), "Subject", required=True, max_len=80)
            total_marks = parse_bounded_float(
                data.get("total_marks", 20), "Total marks", min_val=0.5, max_val=10_000.0, allow_zero=False, default=20
            )
            quiz_date = parse_text(data.get("quiz_date") or pkt_today().isoformat(), "Quiz date", required=True, max_len=20)
            date.fromisoformat(quiz_date)
        except ValueError as err:
            return jsonify({"error": str(err)}), 400
        if class_level not in set(load_classes()):
            return jsonify({"error": "Select a valid quiz class."}), 400
        if session.get("role") == "teacher" and not teacher_can_manage_quiz_class(class_level):
            return jsonify({"error": "You can only manage quizzes for classes in your assigned halls and classes."}), 403
        payload = {
            "title": title,
            "class_level": class_level,
            "subject": subject,
            "total_marks": total_marks,
            "quiz_date": quiz_date,
        }
        r = _sb_post(f"{SUPABASE_URL}/rest/v1/quizzes", headers=headers, json=payload)
        if r.ok:
            return jsonify(r.json()[0]), 201
        return _supabase_error_response(r, "Could not create quiz.")

    quizzes, error = fetch_all("quizzes", {"select": "*,quiz_scores(*)", "order": "quiz_date.desc"})
    if not error:
        scope = teacher_quiz_class_scope()
        if scope is not None:
            quizzes = [quiz for quiz in quizzes if quiz.get("class_level") in scope]
        return jsonify(quizzes)
    return jsonify([]), getattr(error, "status_code", 502)

@app.route("/api/quizzes/<quiz_id>", methods=["PATCH", "DELETE"])
def modify_quiz(quiz_id):
    headers = get_headers()
    if session.get("role") == "teacher":
        quiz_response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/quizzes",
            headers=headers,
            params={"id": f"eq.{quiz_id}", "select": "id,class_level"},
        )
        if not quiz_response.ok:
            return jsonify({"error": "Could not verify quiz access."}), 502
        if not quiz_response.json():
            return jsonify({"error": "Quiz not found."}), 404
        if not teacher_can_manage_quiz_class(quiz_response.json()[0].get("class_level")):
            return jsonify({"error": "You can only manage quizzes for classes in your assigned halls and classes."}), 403
    if request.method == "DELETE":
        r = _sb_delete(f"{SUPABASE_URL}/rest/v1/quizzes", headers=headers, params={"id": f"eq.{quiz_id}"})
        if r.ok:
            return jsonify({"success": True, "deleted": quiz_id})
        return jsonify({"error": r.text}), r.status_code

    data, json_err = require_json_object()
    if json_err:
        return json_err
    payload = {}
    try:
        if "title" in data:
            payload["title"] = parse_text(data.get("title"), "Quiz title", required=True, max_len=160)
        if "subject" in data:
            payload["subject"] = parse_text(data.get("subject"), "Subject", required=True, max_len=80)
        if "class_level" in data:
            class_level = parse_text(data.get("class_level"), "Quiz class", required=True, max_len=60)
            if class_level not in set(load_classes()):
                return jsonify({"error": "Select a valid quiz class."}), 400
            if session.get("role") == "teacher" and not teacher_can_manage_quiz_class(class_level):
                return jsonify({"error": "You can only manage quizzes for classes in your assigned halls and classes."}), 403
            payload["class_level"] = class_level
        if "total_marks" in data:
            payload["total_marks"] = parse_bounded_float(
                data.get("total_marks"), "Total marks", min_val=0.5, max_val=10_000.0, allow_zero=False
            )
        if "quiz_date" in data:
            qdate = parse_text(data.get("quiz_date"), "Quiz date", required=True, max_len=20)
            date.fromisoformat(qdate)
            payload["quiz_date"] = qdate
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    if not payload:
        return jsonify({"error": "No valid fields to update."}), 400

    r = _sb_patch(f"{SUPABASE_URL}/rest/v1/quizzes", headers=headers, params={"id": f"eq.{quiz_id}"}, json=payload)
    if r.ok:
        rows = r.json()
        return jsonify(rows[0] if rows else payload)
    return jsonify({"error": r.text}), r.status_code


@app.route("/api/quizzes/<quiz_id>/scores", methods=["POST"])
def save_quiz_scores(quiz_id):
    headers = get_headers()
    data, json_err = require_json_object()
    if json_err:
        return json_err
    scores = data.get("scores")
    if not isinstance(scores, list) or not scores:
        return jsonify({"error": "Provide at least one student score."}), 400
    if len(scores) > 200:
        return jsonify({"error": "Too many student scores in one request."}), 400

    quiz_max_marks = None
    if session.get("role") == "teacher":
        quiz_response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/quizzes",
            headers=headers,
            params={"id": f"eq.{quiz_id}", "select": "id,class_level,total_marks"},
        )
        if not quiz_response.ok:
            return jsonify({"error": "Could not verify quiz access."}), 502
        if not quiz_response.json():
            return jsonify({"error": "Quiz not found."}), 404
        quiz_row = quiz_response.json()[0]
        quiz_class = quiz_row.get("class_level")
        if quiz_row.get("total_marks") is not None:
            try:
                quiz_max_marks = float(quiz_row["total_marks"])
            except (TypeError, ValueError):
                quiz_max_marks = None
        if not teacher_can_manage_quiz_class(quiz_class):
            return jsonify({"error": "You can only enter marks for classes in your assigned halls and classes."}), 403
        student_ids = [str(score.get("student_id") or "").strip() for score in scores if isinstance(score, dict)]
        if not student_ids or any(not sid for sid in student_ids):
            return jsonify({"error": "Each score must include a valid student_id."}), 400
        student_response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/students",
            headers=headers,
            params={
                "id": f"in.({','.join(sorted(set(student_ids)))})",
                "select": "id,hall_name,class_level",
            },
        )
        if not student_response.ok:
            return jsonify({"error": "Could not verify student access."}), 502
        student_rows = student_response.json()
        if (
            not teacher_can_access_students(None, student_ids, known_students=student_rows)
            or len({str(row.get("id")) for row in student_rows}) != len(set(student_ids))
            or any(row.get("class_level") != quiz_class for row in student_rows)
        ):
            return jsonify({"error": "You can only enter marks for students in this quiz class and your assigned halls."}), 403

    payload = []
    max_cap = quiz_max_marks if (quiz_max_marks and quiz_max_marks > 0) else 10_000.0
    for s in scores:
        if not isinstance(s, dict):
            return jsonify({"error": "Each score entry must be an object."}), 400
        try:
            sid = parse_text(s.get("student_id"), "student_id", required=True, max_len=80)
            marks = parse_bounded_float(
                s.get("marks_obtained"), "Marks obtained", min_val=0.0, max_val=max_cap, allow_zero=True
            )
            remark = parse_text(s.get("teacher_remark", ""), "Teacher remark", required=False, max_len=300)
        except ValueError as err:
            return jsonify({"error": str(err)}), 400
        payload.append({
            "quiz_id": quiz_id,
            "student_id": sid,
            "marks_obtained": marks,
            "teacher_remark": remark,
        })

    upsert_headers = {**headers, "Prefer": "resolution=merge-duplicates,return=representation"}
    r = _sb_post(
        f"{SUPABASE_URL}/rest/v1/quiz_scores",
        headers=upsert_headers,
        params={"on_conflict": "quiz_id,student_id"},
        json=payload,
    )
    if r.ok:
        # Runs even when phone push is unavailable: send_push_to_family records the
        # in-app inbox entry first, then skips the phone part if push is not configured.
        if not app.config.get("TESTING"):
            def _notify_quiz_scores(q_id, score_rows):
                try:
                    hdrs = get_headers()
                    r_q = _sb_get(f"{SUPABASE_URL}/rest/v1/quizzes", headers=hdrs, params={"id": f"eq.{q_id}", "select": "title,subject,total_marks"})
                    quiz = (r_q.json()[0] if (r_q.ok and r_q.json()) else {})
                    sids = [row["student_id"] for row in score_rows if row.get("student_id")]
                    if not sids:
                        return
                    r_st = _sb_get(f"{SUPABASE_URL}/rest/v1/students", headers=hdrs, params={"id": f"in.({','.join(sids)})", "select": "id,family_id,name"})
                    stu_map = {s["id"]: s for s in (r_st.json() if r_st.ok else [])}
                    all_subs = load_push_subscriptions()
                    q_title = quiz.get("title") or "Class Test"
                    q_subj = quiz.get("subject") or ""
                    q_total = quiz.get("total_marks") or 20
                    for row in score_rows:
                        stu = stu_map.get(row["student_id"])
                        if not stu or not stu.get("family_id"):
                            continue
                        marks = row["marks_obtained"]
                        marks_str = int(marks) if float(marks).is_integer() else marks
                        total_str = int(q_total) if float(q_total).is_integer() else q_total
                        send_push_to_family(
                            stu["family_id"],
                            f"PEMS Academy — Test Result ({stu.get('name', 'Student')})",
                            f"{stu.get('name', 'Student')} scored {marks_str}/{total_str} in {q_title}" + (f" ({q_subj})" if q_subj else "") + ".",
                            url="/parent",
                            tag=f"quiz-{q_id}-{stu['id']}",
                            preloaded_subs=all_subs,
                        )
                except Exception:
                    logging.exception("Failed sending quiz score push alerts")
            threading.Thread(target=_notify_quiz_scores, args=(quiz_id, payload), daemon=True).start()
        return jsonify({"success": True, "count": len(scores)})
    return jsonify({"error": r.text}), r.status_code


@app.route("/api/quizzes/<quiz_id>/scores/<student_id>", methods=["DELETE"])
def delete_quiz_score(quiz_id, student_id):
    headers = get_headers()
    if session.get("role") == "teacher":
        quiz_response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/quizzes",
            headers=headers,
            params={"id": f"eq.{quiz_id}", "select": "id,class_level"},
        )
        if not quiz_response.ok:
            return jsonify({"error": "Could not verify quiz access."}), 502
        if not quiz_response.json():
            return jsonify({"error": "Quiz not found."}), 404
        quiz_class = quiz_response.json()[0].get("class_level")
        if not teacher_can_manage_quiz_class(quiz_class):
            return jsonify({"error": "You can only remove marks for classes in your assigned halls and classes."}), 403
        if not teacher_can_access_student(None, student_id):
            return jsonify({"error": "You can only remove marks for students in your assigned halls."}), 403
        student_response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/students",
            headers=headers,
            params={"id": f"eq.{student_id}", "select": "id,class_level"},
        )
        if not student_response.ok or not student_response.json() or student_response.json()[0].get("class_level") != quiz_class:
            return jsonify({"error": "Student is not in this quiz class."}), 403
    r = _sb_delete(
        f"{SUPABASE_URL}/rest/v1/quiz_scores",
        headers=headers,
        params={"quiz_id": f"eq.{quiz_id}", "student_id": f"eq.{student_id}"},
    )
    if r.ok:
        return jsonify({"success": True})
    return jsonify({"error": r.text}), r.status_code

# ----------------- SETTINGS -----------------
@app.route("/api/settings", methods=["GET", "POST"])
def handle_settings():
    headers = get_headers()
    if request.method == "POST":
        data = request.json or {}
        # Optional KV-backed settings sections (can be saved independently or alongside legacy fields)
        if "teacher_permissions" in data and isinstance(data.get("teacher_permissions"), dict):
            save_teacher_permissions(data["teacher_permissions"])
        if "whatsapp_config" in data and isinstance(data.get("whatsapp_config"), dict):
            save_whatsapp_config(data["whatsapp_config"])
        saved_methods = None
        if "payment_methods" in data and isinstance(data.get("payment_methods"), list):
            saved_methods = save_payment_methods(data["payment_methods"])

        # Only patch academy_settings if legacy fields or payment_methods are provided
        has_legacy_fields = any(
            k in data for k in ("online_extra_fee", "jazzcash_title", "jazzcash_number", "easypaisa_title", "easypaisa_number")
        )
        if has_legacy_fields or saved_methods is not None:
            if has_legacy_fields:
                try:
                    online_extra_fee = float(data.get("online_extra_fee", 100))
                except (TypeError, ValueError):
                    return jsonify({"error": "Online payment extra fee must be a valid amount."}), 400
                if not math.isfinite(online_extra_fee) or online_extra_fee < 0:
                    return jsonify({"error": "Online payment extra fee must be zero or more."}), 400
                payload = {
                    "online_extra_fee": online_extra_fee,
                    "jazzcash_title": data.get("jazzcash_title", "PEMS ACADEMY"),
                    "jazzcash_number": data.get("jazzcash_number", "03001234567"),
                    "easypaisa_title": data.get("easypaisa_title", "PEMS ACADEMY"),
                    "easypaisa_number": data.get("easypaisa_number", "03451234567"),
                }
            else:
                # Sync primary online account from flexible payment_methods back to academy_settings
                online_methods = [m for m in saved_methods if m.get("code") != "CASH" and m.get("enabled")]
                jc = next((m for m in online_methods if m.get("code") == "JAZZCASH"), None) or (online_methods[0] if online_methods else None)
                ep = next((m for m in saved_methods if m.get("code") == "EASYPAISA"), None)
                payload = {
                    "online_extra_fee": float(jc.get("extra_fee", 0)) if jc else 0,
                    "jazzcash_title": (jc.get("account_title") or "PEMS ACADEMY") if jc else "PEMS ACADEMY",
                    "jazzcash_number": (jc.get("account_number") or "") if jc else "",
                    "easypaisa_title": (ep.get("account_title") or "PEMS ACADEMY") if ep else "PEMS ACADEMY",
                    "easypaisa_number": (ep.get("account_number") or "") if ep else "",
                }
            r = _sb_patch(f"{SUPABASE_URL}/rest/v1/academy_settings?id=eq.1", headers=headers, json=payload)
            if not r.ok:
                return _supabase_error_response(r, "Could not save academy settings.")
            _cache_invalidate("academy_settings")
            result = dict(r.json()[0] if r.json() else payload)
        else:
            result = {"success": True}

        result["payment_methods"] = saved_methods if saved_methods is not None else load_payment_methods(result)
        result["teacher_permissions"] = load_teacher_permissions()
        result["whatsapp_config"] = _public_whatsapp_config(load_whatsapp_config())
        return jsonify(result)

    r = _sb_get(f"{SUPABASE_URL}/rest/v1/academy_settings?id=eq.1", headers=headers)
    if r.ok and r.json():
        row = dict(r.json()[0])
        row["payment_methods"] = load_payment_methods(row)
        row["teacher_permissions"] = load_teacher_permissions()
        row["whatsapp_config"] = _public_whatsapp_config(load_whatsapp_config())
        return jsonify(row)
    return jsonify({"error": "Could not load academy settings."}), 502


@app.route("/api/settings/test-whatsapp", methods=["POST"])
def test_whatsapp_settings():
    data = request.json or {}
    to_phone = _normalize_phone_digits(data.get("phone") or "")
    if not to_phone or len(to_phone) < 10:
        return jsonify({"error": "Enter a valid recipient phone number (e.g. 03001234567)."}), 400
    cfg = load_whatsapp_config()
    if not cfg.get("phone_number_id") or not cfg.get("access_token"):
        return jsonify({"error": "Please save your Meta Phone Number ID and Access Token first."}), 400
    intl_phone = ("92" + to_phone[1:]) if to_phone.startswith("0") else to_phone
    url = f"https://graph.facebook.com/v21.0/{cfg['phone_number_id']}/messages"
    body = {
        "messaging_product": "whatsapp",
        "to": intl_phone,
        "type": "text",
        "text": {"body": "PEMS Academy test message: WhatsApp Cloud API is connected successfully."},
    }
    resp = _sb_post(
        url,
        headers={
            "Authorization": f"Bearer {cfg['access_token']}",
            "Content-Type": "application/json",
        },
        json=body,
        timeout=15,
    )
    if resp.ok:
        return jsonify({"success": True, "message": f"Test WhatsApp sent to {intl_phone}."})
    try:
        err_msg = (resp.json().get("error") or {}).get("message") or "Meta WhatsApp API rejected the request."
    except Exception:
        err_msg = "Meta WhatsApp API rejected the request."
    return jsonify({"error": err_msg}), 400


# ----------------- DYNAMIC CLASSES MANAGER -----------------
@app.route("/api/classes", methods=["GET", "POST", "PATCH", "DELETE"])
def handle_classes():
    classes = load_classes()
    if request.method == "GET":
        scope = teacher_quiz_class_scope()
        if scope is not None:
            classes = [class_level for class_level in classes if class_level in scope]
        return jsonify({"classes": classes})

    data = request.json or {}
    if request.method == "POST":
        name = (data.get("name") or "").strip()
        if not name or len(name) > 40:
            return jsonify({"error": "Enter a valid class name (1–40 characters)."}), 400
        if any(c.lower() == name.lower() for c in classes):
            return jsonify({"error": f"Class '{name}' already exists."}), 409
        classes.append(name)
        saved = save_classes(classes)
        return jsonify({"classes": saved, "added": name}), 201

    if request.method == "PATCH":
        old_name = (data.get("old_name") or "").strip()
        new_name = (data.get("new_name") or "").strip()
        if not old_name or not new_name or len(new_name) > 40:
            return jsonify({"error": "Both current and new class names are required."}), 400
        if old_name not in classes:
            return jsonify({"error": f"Class '{old_name}' not found."}), 404
        if old_name.lower() != new_name.lower() and any(c.lower() == new_name.lower() for c in classes):
            return jsonify({"error": f"Class '{new_name}' already exists."}), 409
        updated = [new_name if c == old_name else c for c in classes]
        saved = save_classes(updated)
        # Auto-update students in Supabase who belong to old_name
        if SUPABASE_URL and SUPABASE_KEY and old_name != new_name:
            try:
                _sb_patch(
                    f"{SUPABASE_URL}/rest/v1/students",
                    headers=get_headers(),
                    params={"class_level": f"eq.{old_name}"},
                    json={"class_level": new_name},
                )
                _cache_invalidate("active_students_att")
            except Exception:
                logging.exception("Failed updating students class_level on class rename")
        return jsonify({"classes": saved, "renamed_from": old_name, "renamed_to": new_name})

    # DELETE
    name = (data.get("name") or "").strip()
    if not name or name not in classes:
        return jsonify({"error": "Class not found."}), 404
    if len(classes) <= 1:
        return jsonify({"error": "At least one class must remain."}), 400
    remaining = [c for c in classes if c != name]
    saved = save_classes(remaining)
    return jsonify({"classes": saved, "deleted": name})


# ----------------- TEACHER PERMISSIONS & OPTIONAL TEACHER MANAGEMENT -----------------
@app.route("/api/teacher/permissions", methods=["GET"])
def get_teacher_permissions_api():
    return jsonify(load_teacher_permissions())


@app.route("/api/teachers", methods=["GET", "POST"])
def handle_teachers():
    teachers = load_teachers()
    if request.method == "GET":
        return jsonify([_public_teacher(t) for t in teachers])

    data = request.json or {}
    name = (data.get("name") or "").strip()
    phone = (data.get("phone") or "").strip()
    password = (data.get("password") or "").strip()
    if not name:
        return jsonify({"error": "Teacher name is required."}), 400
    norm_phone = _normalize_phone_digits(phone)
    if not norm_phone or len(norm_phone) < 10:
        return jsonify({"error": "Enter a valid teacher phone number."}), 400
    if any(_normalize_phone_digits(t.get("phone", "")) == norm_phone for t in teachers):
        return jsonify({"error": "A teacher with this phone number already exists."}), 409
    if not password:
        password = generate_password()
    elif len(password) < 4:
        return jsonify({"error": "Password must be at least 4 characters."}), 400

    raw_halls = data.get("halls") or ["ALL"]
    if isinstance(raw_halls, str):
        raw_halls = [raw_halls]
    halls = [str(h).strip() for h in raw_halls if str(h).strip()] or ["ALL"]
    if "ALL" in halls:
        halls = ["ALL"]

    raw_classes = data.get("classes", [])
    if not isinstance(raw_classes, list):
        return jsonify({"error": "Assigned classes must be a list."}), 400
    valid_classes = set(load_classes())
    if any(not isinstance(class_level, str) or class_level not in valid_classes for class_level in raw_classes):
        return jsonify({"error": "Select valid assigned classes."}), 400

    new_teacher = {
        "id": str(uuid.uuid4()),
        "name": name,
        "phone": phone,
        "password_hash": generate_password_hash(password),
        "halls": halls,
        "classes": sorted(set(raw_classes)),
        "subjects": _normalize_teacher_subjects(data.get("subjects")),
        "is_active": bool(data.get("is_active", True)),
        "created_at": pkt_now().isoformat(),
    }
    teachers.append(new_teacher)
    save_teachers(teachers)
    resp = _public_teacher(new_teacher)
    resp["plain_password"] = password
    return jsonify(resp), 201


@app.route("/api/teachers/<teacher_id>", methods=["PATCH", "DELETE"])
def handle_teacher_item(teacher_id):
    teachers = load_teachers()
    idx = next((i for i, t in enumerate(teachers) if str(t.get("id")) == str(teacher_id)), None)
    if idx is None:
        return jsonify({"error": "Teacher not found."}), 404

    if request.method == "DELETE":
        teachers.pop(idx)
        save_teachers(teachers)
        return jsonify({"success": True})

    data = request.json or {}
    t = dict(teachers[idx])
    if "name" in data:
        new_name = (data.get("name") or "").strip()
        if not new_name:
            return jsonify({"error": "Teacher name cannot be empty."}), 400
        t["name"] = new_name
    if "phone" in data:
        new_phone = (data.get("phone") or "").strip()
        norm_phone = _normalize_phone_digits(new_phone)
        if not norm_phone or len(norm_phone) < 10:
            return jsonify({"error": "Enter a valid teacher phone number."}), 400
        if any(
            i != idx and _normalize_phone_digits(other.get("phone", "")) == norm_phone
            for i, other in enumerate(teachers)
        ):
            return jsonify({"error": "Another teacher already uses this phone number."}), 409
        t["phone"] = new_phone
    if "halls" in data:
        raw_halls = data.get("halls") or ["ALL"]
        if isinstance(raw_halls, str):
            raw_halls = [raw_halls]
        halls = [str(h).strip() for h in raw_halls if str(h).strip()] or ["ALL"]
        t["halls"] = ["ALL"] if "ALL" in halls else halls
    if "classes" in data:
        raw_classes = data.get("classes")
        if not isinstance(raw_classes, list):
            return jsonify({"error": "Assigned classes must be a list."}), 400
        valid_classes = set(load_classes())
        if any(not isinstance(class_level, str) or class_level not in valid_classes for class_level in raw_classes):
            return jsonify({"error": "Select valid assigned classes."}), 400
        t["classes"] = sorted(set(raw_classes))
    if "subjects" in data:
        t["subjects"] = _normalize_teacher_subjects(data.get("subjects"))
    if "is_active" in data:
        t["is_active"] = bool(data.get("is_active"))
    new_pw = (data.get("password") or "").strip()
    if new_pw:
        if len(new_pw) < 4:
            return jsonify({"error": "Password must be at least 4 characters."}), 400
        t["password_hash"] = generate_password_hash(new_pw)

    teachers[idx] = t
    save_teachers(teachers)
    resp = _public_teacher(t)
    if new_pw:
        resp["plain_password"] = new_pw
    return jsonify(resp)

# ----------------- MOBILE PARENT & STUDENT APIS -----------------
def _parent_auth_enforced():
    if app.config.get("TESTING") and not app.config.get("ENFORCE_AUTH_IN_TESTS"):
        return False
    return True


def _sanitize_family_for_parent(family):
    """Strip sensitive secrets (passwords) before returning family/student data to browsers."""
    if not isinstance(family, dict):
        return family
    clean = {k: v for k, v in family.items() if k not in ("password", "password_hash", "password_encrypted")}
    if isinstance(clean.get("students"), list):
        clean["students"] = [
            {k: v for k, v in st.items() if k not in ("password", "password_hash", "password_encrypted")}
            for st in clean["students"]
            if isinstance(st, dict)
        ]
    return clean


def _sanitize_student_for_parent(student):
    if not isinstance(student, dict):
        return student
    clean = {k: v for k, v in student.items() if k not in ("password", "password_hash", "password_encrypted")}
    if isinstance(clean.get("families"), dict):
        clean["families"] = {k: v for k, v in clean["families"].items() if k not in ("password", "password_hash", "password_encrypted")}
    return clean


def _require_parent_family_id(requested_family_id=None, allow_staff=False):
    """Return (family_id, error_response) enforcing that parents can only access their own family."""
    if allow_staff and session.get("role") in ("admin", "teacher"):
        if _is_session_revoked(session.get("sid")):
            session.clear()
            return None, (jsonify({"error": "Session has been signed out. Please sign in again."}), 401)
        fid = (requested_family_id or session.get("parent_family_id") or "").strip()
        return fid, None
    session_fid = (session.get("parent_family_id") or "").strip()
    if session_fid and _is_session_revoked(session.get("parent_sid")):
        session.pop("parent_family_id", None)
        session.pop("parent_sid", None)
        return None, (jsonify({"error": "Parent login required. Please sign in again."}), 401)
    if _parent_auth_enforced():
        if not session_fid:
            return None, (jsonify({"error": "Parent login required. Please sign in again."}), 401)
        if requested_family_id and str(requested_family_id).strip() != session_fid:
            return None, (jsonify({"error": "Access denied for this family account."}), 403)
        return session_fid, None
    # Test mode without ENFORCE_AUTH_IN_TESTS
    fid = session_fid or (str(requested_family_id).strip() if requested_family_id else "")
    return fid, None


def _build_parent_portal_payload(family, headers):
    """Assemble the parent dashboard JSON payload (sanitized, without passwords) using parallel queries."""
    family = dict(family)
    family["students"] = [
        student for student in family.get("students", [])
        if student.get("is_active", True)
    ]
    f_id = family["id"]
    current_month_name = pkt_now().strftime("%B %Y")
    due_day = family.get("custom_due_day", 10)

    def _fetch_settings():
        try:
            settings, ok = get_cached_academy_settings(headers, timeout=4)
            return settings if ok and isinstance(settings, dict) else {}
        except requests.RequestException:
            return {}

    def _fetch_invoices():
        try:
            return _sb_get(
                f"{SUPABASE_URL}/rest/v1/fee_invoices?family_id=eq.{f_id}&month_year=eq.{current_month_name}&select=*",
                headers=headers, timeout=4,
            )
        except requests.RequestException:
            return None

    def _fetch_announcements():
        cached_ann = _cache_get("announcements_top30")
        if cached_ann is not None:
            return cached_ann
        try:
            r_ann = _sb_get(f"{SUPABASE_URL}/rest/v1/announcements?target_class=neq.{SYS_STORE_CLASS}&order=created_at.desc&limit=30", headers=headers, timeout=4)
        except requests.RequestException:
            return None
        anns = [a for a in (r_ann.json() if r_ann.ok else []) if a.get("target_class") != SYS_STORE_CLASS]
        if r_ann.ok:
            _cache_set("announcements_top30", anns, ttl_seconds=30)
        return anns if r_ann.ok else None

    if app.config.get("TESTING"):
        settings = _fetch_settings()
        r_inv = _fetch_invoices()
        raw_announcements = _fetch_announcements()
    else:
        with ThreadPoolExecutor(max_workers=4) as pool:
            f_set = pool.submit(_fetch_settings)
            f_inv = pool.submit(_fetch_invoices)
            f_ann = pool.submit(_fetch_announcements)
            # Fee plan, pricing, packages and requests: one read instead of one each.
            f_kv = pool.submit(supabase_kv_prefetch, PARENT_PORTAL_KV_KEYS)
            settings = f_set.result()
            r_inv = f_inv.result()
            raw_announcements = f_ann.result()
            f_kv.result()

    family_classes = {
        (student.get("class_level") or "").strip()
        for student in family["students"]
        if (student.get("class_level") or "").strip()
    }
    announcements = [
        a for a in (raw_announcements or [])
        if (a.get("target_class") or "ALL").strip() == "ALL"
        or any(c.strip() in family_classes for c in str(a.get("target_class") or "").split(","))
    ][:10]

    surcharge = settings.get("online_extra_fee", 100)
    billing_available = r_inv is not None and r_inv.ok
    inv_rows = r_inv.json() if billing_available else []
    billing_available = billing_available and isinstance(inv_rows, list)
    if not billing_available:
        inv_rows = []
    family_invoice = next((invoice for invoice in inv_rows if not invoice.get("student_id")), None)
    student_invoices = {
        invoice["student_id"]: invoice
        for invoice in inv_rows
        if invoice.get("student_id")
    }
    enrollment_requests = _fee_store_get("parent_enrollment_requests", {})
    billed_family = _family_with_approved_tuition(family, current_month_name, enrollment_requests)
    summary = summarize_family_fee(billed_family, family_invoice, student_invoices)
    student_payment_map = {
        payment["student_id"]: payment for payment in summary["student_payments"]
    }
    for student in family["students"]:
        payment = student_payment_map.get(student["id"], {})
        student["fee_payment_status"] = payment.get("status", "PENDING") if billing_available else "UNAVAILABLE"
        student["fee_payment_method"] = payment.get("payment_method")

    base_fee = summary["base_fee"]
    online_fee = base_fee + surcharge
    is_overdue = (is_fee_overdue(family, family_invoice, month_name=current_month_name)
                  and summary["status"] not in ("PAID", "VERIFICATION_PENDING"))
    days_overdue = (pkt_today().day - due_day) if is_overdue else 0

    pricing = load_student_pricing()
    test_only_ids = {student["id"] for student in family["students"]
                     if pricing.get(student["id"], {}).get("type") == "TEST_ONLY"}
    test_only_portal = bool(family["students"]) and len(test_only_ids) == len(family["students"])
    options = _parent_enrollment_options()
    next_month = fee_plan.next_month_key(pkt_today())
    next_plan = load_fee_plan(next_month)
    statement_month = fee_plan.month_key(pkt_today())
    test_fees = _parent_test_fees(f_id)
    package_session_classes = {}
    for row in load_test_sessions():
        if _session_open_to_parents(row, options):
            for grade in row.get("classes", []):
                package_session_classes.setdefault(grade, []).append(row["title"])
    available_test_classes = set(package_session_classes)
    clean_family = _sanitize_family_for_parent(family)
    for student in clean_family["students"]:
        student["test_only"] = student["id"] in test_only_ids
        if student.get("class_level") in PACKAGE_CLASSES:
            student["test_applications_available"] = student.get("class_level") in available_test_classes
            student["test_session_titles"] = package_session_classes.get(student.get("class_level"), [])
            student["package_requests"] = _student_package_requests(student["id"], enrollment_requests)
        if student.get("class_level") in ("Class 9", "Class 10"):
            approved = {k: v for k, v in _approved_subject_changes(enrollment_requests, f_id, next_month).items()
                        if not v.get("removal")}.get(student["id"])
            student_request = enrollment_requests.get(f'{student["id"]}:{next_month}')
            # The "Next month's subjects" card is part of the subject-change feature: only
            # send it when the admin has switched subject changes on, or this child already
            # has a request or an approved change.
            if not (options["subject_changes"] or approved or student_request):
                continue
            if approved:
                student["next_month_subjects"] = approved["subjects"]
            elif student.get("subjects_mode") == "SPECIFIC" and isinstance(student.get("selected_subjects"), list):
                student["next_month_subjects"] = student["selected_subjects"]
            else:
                # Subjects not set for this child: never guess (the full class list has both Computer and Biology).
                student["next_month_subjects"] = []
            student["next_month_approved_fee"] = approved["monthly_fee"] if approved and "family_monthly_fee" not in approved else None
            student["next_month_family_fee"] = approved.get("family_monthly_fee") if approved else None
            student["subject_change_payment_ready"] = (billing_available and not student["test_only"]
                                                      and _student_tuition_paid(summary, student["id"]))
            student["enrollment_request"] = enrollment_requests.get(f'{student["id"]}:{next_month}')

    enriched_settings = dict(settings or {})
    # Never render sample destinations or a payment action when billing could not be verified.
    # Keep the cash option; online methods need an actual configured destination.
    combined = (_combined_payment_quote(summary, test_fees, test_only_portal, enriched_settings.get("online_extra_fee", 100))
                if billing_available else None)
    combined_pending = _pending_combined_payment(f_id) if test_fees else None
    methods = load_payment_methods(enriched_settings, lookup_timeout=3) if billing_available and (not test_only_portal or combined) else []
    enriched_settings["payment_methods"] = [
        m for m in methods if m.get("code") == "CASH" or (
            str(m.get("account_number") or "").strip()
            and not (m.get("id") == "jazzcash" and m.get("account_number") == "03001234567"
                     and not settings.get("jazzcash_number"))
        )
    ]
    return {
        "family": clean_family,
        "students": clean_family.get("students", []),
        "fee_info": {
            "month_year": current_month_name,
            "base_fee": base_fee,
            "online_fee": online_fee,
            "online_surcharge": surcharge,
            "due_day": due_day,
            "status": summary["status"] if billing_available else "UNAVAILABLE",
            "billing_mode": summary["billing_mode"],
            "amount_paid": summary["amount_paid"],
            "balance_due": summary["balance_due"],
            "is_overdue": is_overdue,
            "days_overdue": days_overdue,
            "payment_method": summary["payment_method"],
            "transaction_ref": (family_invoice or {}).get("transaction_ref")
        },
        "settings": enriched_settings,
        "announcements": announcements,
        "announcements_available": raw_announcements is not None,
        "test_fees": test_fees,
        "combined_payment": combined,
        "combined_payment_pending": bool(combined_pending),
        "statement_month": statement_month,
        "next_subject_month": next_month,
        "enrollment_options": options,
        "test_schedule": _parent_test_schedule(family, pricing),
        "test_only_portal": test_only_portal,
    }, None


_login_attempts = {}
_login_attempts_lock = threading.Lock()


def _login_rate_limit_key(scope):
    ip = request.remote_addr or "unknown"
    if scope == "parent":
        body = request.get_json(silent=True) or {}
        identity = phone_digits(body.get("phone") or "")
    else:
        role = (request.values.get("role") or "admin").strip().lower()
        if role == "admin":
            identity = "admin"
        else:
            identity = _normalize_phone_digits(request.values.get("phone") or "")
            if not identity:
                identity = (request.values.get("teacher_name") or "teacher").strip().casefold()
    identity = str(identity or "unknown")[:120]
    return f"{scope}:{ip}:{identity}"


def _prune_login_attempts(now, window_seconds):
    for key, timestamps in list(_login_attempts.items()):
        recent = [timestamp for timestamp in timestamps if now - timestamp < window_seconds]
        if recent:
            _login_attempts[key] = recent
        else:
            _login_attempts.pop(key, None)


def _check_login_rate_limit(scope: str, limit: int = 15, window_seconds: int = 300):
    """Gentle per-IP-and-account failed-login limit using the trusted proxy address."""
    if app.config.get("TESTING") and not app.config.get("ENFORCE_RATE_LIMIT_IN_TESTS"):
        return False
    key = _login_rate_limit_key(scope)
    now = time.time()
    with _login_attempts_lock:
        _prune_login_attempts(now, window_seconds)
        recent = [ts for ts in _login_attempts.get(key, []) if now - ts < window_seconds]
        _login_attempts[key] = recent
        return len(recent) >= limit


def _record_login_failure(scope: str, window_seconds: int = 300):
    if app.config.get("TESTING") and not app.config.get("ENFORCE_RATE_LIMIT_IN_TESTS"):
        return
    key = _login_rate_limit_key(scope)
    now = time.time()
    with _login_attempts_lock:
        _prune_login_attempts(now, window_seconds)
        recent = [ts for ts in _login_attempts.get(key, []) if now - ts < window_seconds]
        recent.append(now)
        _login_attempts[key] = recent


def _clear_login_failures(scope: str):
    with _login_attempts_lock:
        _login_attempts.pop(_login_rate_limit_key(scope), None)


@app.route("/api/parent/login", methods=["POST"])
def parent_login():
    if _check_login_rate_limit("parent"):
        return jsonify({"error": "Too many failed login attempts. Please wait a few minutes and try again."}), 429
    headers = get_headers()
    body = request.json or {}
    phone = (body.get("phone") or "").strip()
    provided_password = (body.get("password") or "").strip()

    normalized_input = phone_digits(phone)
    if len(normalized_input) < 7:
        return jsonify({"error": "Baraye meharbani durust mobile number darj karein (Enter a valid phone number)."}), 400
    if not provided_password:
        return jsonify({"error": "Password zaroori hai (Password is required)."}), 401

    search_tail = normalized_input[-10:]
    # Look up family by phone tail (digits-only, safe), then verify normalized match
    try:
        r = _sb_get(
            f"{SUPABASE_URL}/rest/v1/families?guardian_phone=ilike.%25{search_tail}%25&select=*,students(*)",
            headers=headers, timeout=5,
        )
    except requests.RequestException:
        return jsonify({"error": "The portal could not connect. Please try again."}), 503
    if not r.ok:
        return jsonify({"error": "The portal could not connect. Please try again."}), 503
    generic_auth_err = "Phone number ya password durust nahi hai (Incorrect phone number or password)."
    if not r.json():
        _record_login_failure("parent")
        return jsonify({"error": generic_auth_err}), 401

    candidates = r.json()
    family = None
    for cand in candidates:
        raw_phones = re.split(r"[,;/]+", str(cand.get("guardian_phone") or ""))
        if any(phone_digits(p) == normalized_input or phone_digits(p)[-10:] == search_tail for p in raw_phones if p.strip()):
            family = cand
            break
    if not family:
        _record_login_failure("parent")
        return jsonify({"error": generic_auth_err}), 401

    if not _parent_password_matches(family, provided_password):
        _record_login_failure("parent")
        return jsonify({"error": generic_auth_err}), 401

    if family.get("is_active") is False:
        return jsonify({"error": "This account is inactive. Please contact the academy office."}), 403

    _clear_login_failures("parent")

    payload, err_resp = _build_parent_portal_payload(family, headers)
    if err_resp:
        return err_resp

    migration_items = [("families", family)] + [
        ("students", student) for student in family.get("students", [])
    ]
    if app.config.get("TESTING"):
        for table, record in migration_items:
            _migrate_password_record(table, record)
    else:
        _start_background_password_migration([
            (table, dict(record)) for table, record in migration_items if _needs_password_migration(record)
        ])

    # Establish secure HttpOnly parent session cookie (persists 180 days)
    session.permanent = True
    session["parent_family_id"] = family["id"]
    session["parent_sid"] = secrets.token_hex(16)

    # Record parent login activity in background so login responds immediately
    if app.config.get("TESTING"):
        try:
            record_parent_login(family["id"])
        except Exception:
            pass
    else:
        threading.Thread(target=record_parent_login, args=(family["id"],), daemon=True).start()

    return jsonify(payload)


@app.route("/api/parent/session", methods=["GET"])
def parent_session():
    """Return fresh parent dashboard data using the secure HttpOnly session cookie."""
    family_id, err_resp = _require_parent_family_id()
    if request.args.get("check") == "1":
        # A device whose sign-out reply was delayed/lost can confirm the
        # server-side session state without fetching any family data.
        signed_in = bool(family_id) and err_resp is None
        return jsonify({"signed_in": signed_in}), 200 if signed_in else 401
    if err_resp:
        return err_resp
    if not family_id:
        return jsonify({"error": "Not signed in."}), 401

    headers = get_headers()
    try:
        r = _sb_get(
            f"{SUPABASE_URL}/rest/v1/families",
            headers=headers, timeout=5,
            params={"id": f"eq.{family_id}", "select": "*,students(*)"},
        )
    except requests.RequestException:
        return jsonify({"error": "Could not load family account."}), 502
    if not r.ok:
        return jsonify({"error": "Could not load family account."}), 502
    rows = r.json()
    if not rows:
        session.pop("parent_family_id", None)
        return jsonify({"error": "Family account not found."}), 404
    if rows[0].get("is_active") is False:
        session.pop("parent_family_id", None)
        return jsonify({"error": "This account is inactive. Please contact the academy office."}), 403

    payload, err_resp = _build_parent_portal_payload(rows[0], headers)
    if err_resp:
        return err_resp
    return jsonify(payload)


@app.route("/api/parent/logout", methods=["POST"])
def parent_logout():
    _revoke_session_id(session.get("parent_sid"))
    session.pop("parent_family_id", None)
    session.pop("parent_sid", None)
    return jsonify({"success": True})


@app.route("/api/parent/submit-payment", methods=["POST"])
def parent_submit_payment():
    headers = get_headers()
    data, json_err = require_json_object()
    if json_err:
        return json_err
    family_id, err_resp = _require_parent_family_id(data.get("family_id"))
    if err_resp:
        return err_resp
    if not family_id:
        return jsonify({"error": "Family id is required."}), 400
    if _pending_combined_payment(family_id):
        return jsonify({"error": "A combined payment is already awaiting verification."}), 409
    request_id, request_id_error = _parse_payment_request_id(data)
    if request_id_error:
        return jsonify({"error": request_id_error}), 400
    previous_result, belongs_to_other_family = _payment_request_lookup(request_id, family_id)
    if belongs_to_other_family:
        return jsonify({"error": "Payment request ID belongs to another family."}), 403
    if previous_result is not None:
        return jsonify(previous_result)
    method = str(data.get("payment_method", "JAZZCASH") or "JAZZCASH").strip().upper()
    raw_tx_ref = data.get("transaction_ref", "")
    if not isinstance(raw_tx_ref, str):
        return jsonify({"error": "Transaction reference must be text."}), 400
    tx_ref = raw_tx_ref.strip()
    if len(tx_ref) > 120:
        return jsonify({"error": "Transaction reference is too long."}), 400
    if method not in ("JAZZCASH", "EASYPAISA"):
        return jsonify({"error": "Select JazzCash or EasyPaisa."}), 400
    current_month_name = pkt_now().strftime("%B %Y")
    today_str = pkt_today().isoformat()

    # Load the same fee breakdown used by the parent dashboard so partial student
    # payments only request the remaining balance.
    r_fam = _sb_get(
        f"{SUPABASE_URL}/rest/v1/families?id=eq.{family_id}&select=*,students(id,name,class_level,custom_monthly_fee,is_active)",
        headers=headers,
    )
    if not r_fam.ok or not r_fam.json():
        return jsonify({"error": "Family not found"}), 404
    fam = r_fam.json()[0]
    active_students = [student for student in fam.get("students", []) if student.get("is_active", True)]
    pricing = load_student_pricing()
    if active_students and all(pricing.get(student["id"], {}).get("type") == "TEST_ONLY"
                               for student in active_students):
        return jsonify({"error": "This family is enrolled for tests only."}), 409


    r_set = _sb_get(f"{SUPABASE_URL}/rest/v1/academy_settings?id=eq.1", headers=headers)
    settings = r_set.json()[0] if r_set.ok and r_set.json() else {}
    try:
        surcharge = parse_money(settings.get("online_extra_fee", 100))
    except ValueError as err:
        return jsonify({"error": f"Stored surcharge is invalid: {err}"}), 502
    method_id = (data.get("payment_method_id") or "").strip()
    method_label = ""
    if method_id:
        for pm in load_payment_methods(settings):
            if pm.get("id") == method_id or pm.get("code") == str(method).upper():
                try:
                    surcharge = parse_money(pm.get("extra_fee", surcharge) or 0)
                except ValueError as err:
                    return jsonify({"error": f"Stored payment surcharge is invalid: {err}"}), 502
                method_label = pm.get("label") or ""
                method = pm.get("code") or method
                break

    # Keep DB CHECK constraint (CASH / JAZZCASH / EASYPAISA) 100% satisfied without SQL migration
    db_method = str(method or "JAZZCASH").strip().upper()
    if db_method not in ("CASH", "JAZZCASH", "EASYPAISA"):
        label_prefix = f"[{method_label or db_method}] "
        if not tx_ref.startswith(label_prefix):
            tx_ref = f"{label_prefix}{tx_ref}".strip()
        db_method = "JAZZCASH"
    method = db_method

    r_inv = _sb_get(
        f"{SUPABASE_URL}/rest/v1/fee_invoices?family_id=eq.{family_id}&month_year=eq.{current_month_name}&select=*",
        headers=headers,
    )
    if not r_inv.ok:
        return jsonify({"error": "Could not load monthly billing."}), 502
    invoices = r_inv.json()
    family_invoice = next((invoice for invoice in invoices if not invoice.get("student_id")), None)
    student_invoices = {
        invoice["student_id"]: invoice
        for invoice in invoices
        if invoice.get("student_id")
    }
    billed_family = _family_with_approved_tuition(fam, current_month_name)
    summary = summarize_family_fee(billed_family, family_invoice, student_invoices)
    if summary["status"] == "PAID":
        return jsonify({"error": "This month's fee is already marked paid."}), 409
    base_fee = (
        summary["balance_due"]
        if summary["status"] == "PARTIALLY_PAID"
        else summary["base_fee"]
    )

    payload = {
        "family_id": family_id,
        "month_year": current_month_name,
        "due_date": today_str,
        "base_fee": base_fee,
        "online_surcharge": surcharge,
        "status": "VERIFICATION_PENDING",
        "payment_method": method,
        "transaction_ref": tx_ref
    }
    existing, error, status_code = find_fee_invoice(family_id, current_month_name)
    if error:
        return jsonify({"error": error}), status_code
    if existing and existing.get("status") == "PAID":
        return jsonify({"error": "This month's family fee is already marked paid."}), 409
    if tx_ref and existing and existing.get("status") == "VERIFICATION_PENDING":
        previous_ref = str(existing.get("transaction_ref") or "").strip().casefold()
        if previous_ref and previous_ref == tx_ref.casefold():
            return jsonify({"error": "This transaction reference was already submitted for this invoice."}), 409
    invoice, error, status_code = save_fee_invoice(
        family_id, current_month_name, None, payload, allow_create=True
    )
    if error:
        return jsonify({"error": error}), status_code
    result = {"success": True, "message": "Payment proof submitted! Admin will verify.", "invoice": invoice}
    result = _payment_request_store(request_id, family_id, current_month_name, result)
    _notify_admins_async(family_id, "Payment waiting for your check",
                         f"Rs. {int(float(base_fee or 0) + float(surcharge or 0)):,} for {current_month_name} by {method}"
                         + (f", reference {tx_ref}" if tx_ref else "") + ".", tag=f"admin-pay-{family_id}-{tx_ref or current_month_name}")
    return jsonify(result)

@app.route("/api/student/<student_id>/details")
def student_details(student_id):
    headers = get_headers()
    is_staff = session.get("role") in ("admin", "teacher")
    parent_fid = None
    if not is_staff:
        parent_fid, err_resp = _require_parent_family_id()
        if err_resp:
            return err_resp

    # Student record
    try:
        r_std = _sb_get(f"{SUPABASE_URL}/rest/v1/students?id=eq.{student_id}&select=*,families(*)", headers=headers)
    except requests.RequestException:
        return jsonify({"error": "Student records could not be refreshed."}), 502
    if not r_std.ok:
        return jsonify({"error": "Student records could not be refreshed."}), 502
    if not r_std.json():
        return jsonify({"error": "Student not found"}), 404
    student = r_std.json()[0]

    if session.get("role") == "teacher" and not teacher_can_access_student(None, student_id, student):
        return jsonify({"error": "You can only view students in your assigned halls."}), 403

    # Enforce that parents can ONLY view their own family's children
    if not is_staff and _parent_auth_enforced():
        if str(student.get("family_id") or "") != str(parent_fid or ""):
            return jsonify({"error": "Access denied for this student."}), 403

    def _fetch_att():
        try:
            r_att = _sb_get(f"{SUPABASE_URL}/rest/v1/attendance?student_id=eq.{student_id}&order=attendance_date.desc&limit=366", headers=headers, timeout=5)
            rows = r_att.json() if r_att.ok else None
        except requests.RequestException:
            rows = None
        if not isinstance(rows, list):
            return [] if is_staff else None
        if is_staff:
            return [normalize_attendance_row(row) for row in rows]
        parent_rows = [normalize_attendance_row_for_parent(row) for row in rows]
        return [row for row in parent_rows if row is not None]

    def _fetch_scores():
        try:
            rows, error = fetch_all("quiz_scores", {
                "student_id": f"eq.{student_id}", "select": "*,quizzes(*)", "order": "created_at.desc",
            })
        except requests.RequestException:
            rows, error = None, True
        return rows if not error else ([] if is_staff else None)

    def _fetch_anns():
        cached_ann = _cache_get("announcements_top30")
        if cached_ann is not None:
            return cached_ann
        r_ann = _sb_get(f"{SUPABASE_URL}/rest/v1/announcements?target_class=neq.{SYS_STORE_CLASS}&order=created_at.desc&limit=30", headers=headers)
        raw = [a for a in (r_ann.json() if r_ann.ok else []) if a.get("target_class") != SYS_STORE_CLASS]
        if r_ann.ok:
            _cache_set("announcements_top30", raw, ttl_seconds=30)
        return raw

    if app.config.get("TESTING"):
        attendance = _fetch_att()
        scores = _fetch_scores()
        raw_ann = _fetch_anns()
    else:
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_att = pool.submit(_fetch_att)
            f_sc = pool.submit(_fetch_scores)
            f_ann = pool.submit(_fetch_anns)
            attendance = f_att.result()
            scores = f_sc.result()
            raw_ann = f_ann.result()

    if not is_staff and (attendance is None or scores is None):
        return jsonify({"error": "Student records could not be refreshed."}), 502

    stu_cls = (student.get("class_level") or "").strip()
    announcements = [
        a for a in raw_ann
        if (a.get("target_class") or "ALL").strip() == "ALL"
        or stu_cls in [c.strip() for c in str(a.get("target_class") or "").split(",")]
    ][:10]

    return jsonify({
        "student": _sanitize_student_for_parent(student) if not is_staff else student,
        "attendance": attendance,
        "scores": scores,
        "announcements": announcements
    })

@app.route("/api/families/<family_id>", methods=["PATCH", "DELETE"])
def update_family(family_id):
    if request.method == "DELETE":
        r = _sb_delete(f"{SUPABASE_URL}/rest/v1/families", headers=get_headers(), params={"id": f"eq.{family_id}"})
        if r.ok:
            return jsonify({"success": True, "deleted": family_id})
        return jsonify({"error": r.text}), r.status_code

    data, json_err = require_json_object()
    if json_err:
        return json_err
    payload = {}
    try:
        if "guardian_name" in data:
            payload["guardian_name"] = parse_text(data["guardian_name"], "Family name", required=True, max_len=120)
        if "guardian_phone" in data:
            gphone = parse_text(data["guardian_phone"], "Guardian phone", required=True, max_len=60)
            phone_error = check_unique_guardian_phone(gphone, family_id)
            if phone_error:
                return phone_error
            payload["guardian_phone"] = gphone
        if "address" in data:
            payload["address"] = parse_text(data["address"], "Address", required=False, max_len=300)
        if "custom_monthly_fee" in data:
            payload["custom_monthly_fee"] = parse_money(data["custom_monthly_fee"] or 0)
        if "custom_due_day" in data:
            payload["custom_due_day"] = parse_bounded_int(data["custom_due_day"], "Due day", min_val=1, max_val=31, default=10)
        if "password" in data:
            new_fam_pw = parse_text(data["password"], "Parent password", required=True, min_len=4, max_len=64)
            if new_fam_pw in WEAK_BANNED_PASSWORDS:
                return jsonify({"error": "Please choose a stronger password than 123456."}), 400
            payload["password"] = new_fam_pw
        if "parent_pin" in data:
            payload["parent_pin"] = parse_text(data["parent_pin"], "Parent PIN", required=False, max_len=12) or "1234"
        if "is_active" in data:
            if not isinstance(data["is_active"], bool):
                return jsonify({"error": "Active status must be true or false."}), 400
            payload["is_active"] = data["is_active"]
            if not data["is_active"]:
                payload["deactivated_at"] = pkt_now().isoformat()
                payload["deactivation_reason"] = parse_text(data.get("reason", ""), "Reason", required=False, max_len=200)
            else:
                payload["deactivated_at"] = None
                payload["deactivation_reason"] = None
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    if not payload:
        return jsonify({"error": "No family fields provided"}), 400

    password_value = payload.get("password")
    if password_value:
        secure_fields = _password_storage_payload(password_value, "families")
        if secure_fields:
            payload.update(secure_fields)
    r = _sb_patch(
        f"{SUPABASE_URL}/rest/v1/families?id=eq.{family_id}",
        headers=get_headers(),
        json=payload,
    )
    if not r.ok and password_value and "password_hash" in payload and _password_schema_missing(r):
        _password_schema_state["families"].update({"available": False, "checked_at": time.time()})
        payload.update({"password": password_value})
        payload.pop("password_hash", None)
        payload.pop("password_encrypted", None)
        r = _sb_patch(
            f"{SUPABASE_URL}/rest/v1/families?id=eq.{family_id}",
            headers=get_headers(),
            json=payload,
        )
    if not r.ok and "is_active" in payload and any(c in (r.text or "") for c in ("is_active", "deactivated_at", "deactivation_reason")):
        return jsonify({"error": "Run migrations/deactivation.sql in Supabase first to enable family deactivation."}), 409
    if r.ok and "is_active" in payload:
        # Cascade: deactivating a family archives all its students; reactivating restores them.
        _sb_patch(
            f"{SUPABASE_URL}/rest/v1/students?family_id=eq.{family_id}",
            headers=get_headers(),
            json={"is_active": payload["is_active"]},
        )
    if r.ok:
        if password_value:
            student_payload = _password_storage_payload(password_value, "students") or {"password": password_value}
            student_response = _sb_patch(
                f"{SUPABASE_URL}/rest/v1/students?family_id=eq.{family_id}",
                headers=get_headers(),
                json=student_payload,
            )
            if not student_response.ok and _password_schema_missing(student_response):
                _password_schema_state["students"].update({"available": False, "checked_at": time.time()})
                student_response = _sb_patch(
                    f"{SUPABASE_URL}/rest/v1/students?family_id=eq.{family_id}",
                    headers=get_headers(),
                    json={"password": password_value},
                )
            if not student_response.ok:
                return jsonify({"error": "Family saved, but linked student passwords could not be synchronized."}), 502
        response_payload = {key: value for key, value in payload.items() if key not in ("password_hash", "password_encrypted")}
        if password_value:
            response_payload["password"] = password_value
        return jsonify(response_payload)
    if r.status_code == 409:
        return jsonify({"error": "This guardian phone number is already used by another family."}), 409
    return jsonify({"error": r.text}), r.status_code

@app.route("/api/students/<student_id>", methods=["PATCH", "DELETE"])
def update_student(student_id):
    if request.method == "DELETE":
        r = _sb_delete(f"{SUPABASE_URL}/rest/v1/students", headers=get_headers(), params={"id": f"eq.{student_id}"})
        if r.ok:
            return jsonify({"success": True, "deleted": student_id})
        return jsonify({"error": r.text}), r.status_code

    data, json_err = require_json_object()
    if json_err:
        return json_err
    payload = {}
    allowed_fields = {
        "name": "name",
        "class_level": "class_level",
        "school_name": "school_name",
        "subjects_mode": "subjects_mode",
        "selected_subjects": "selected_subjects",
        "hall_name": "hall_name",
        "is_active": "is_active",
        "custom_monthly_fee": "custom_monthly_fee",
    }
    try:
        for input_key, db_key in allowed_fields.items():
            if input_key in data:
                if input_key == "custom_monthly_fee":
                    payload[db_key] = parse_money(data[input_key] or 0)
                elif input_key == "class_level":
                    cls_val = parse_text(data[input_key], "Class", required=True, max_len=60)
                    if cls_val not in set(load_classes()):
                        return jsonify({"error": "Select a valid class."}), 400
                    payload[db_key] = cls_val
                elif input_key == "subjects_mode":
                    if data[input_key] not in ("ALL", "SPECIFIC"):
                        return jsonify({"error": "Subjects mode must be ALL or SPECIFIC."}), 400
                    payload[db_key] = data[input_key]
                elif input_key == "selected_subjects":
                    if not isinstance(data[input_key], list) or len(data[input_key]) > 30:
                        return jsonify({"error": "Selected subjects must be a list of up to 30 items."}), 400
                    payload[db_key] = [str(x).strip()[:60] for x in data[input_key] if str(x).strip()]
                elif input_key == "is_active":
                    if not isinstance(data[input_key], bool):
                        return jsonify({"error": "Active status must be true or false."}), 400
                    payload[db_key] = data[input_key]
                elif input_key == "name":
                    payload[db_key] = parse_text(data[input_key], "Student name", required=True, max_len=120)
                elif input_key == "school_name":
                    payload[db_key] = parse_text(data[input_key], "School name", required=False, max_len=150)
                elif input_key == "hall_name":
                    payload[db_key] = parse_text(data[input_key], "Hall name", required=True, max_len=50)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    if not payload:
        return jsonify({"error": "No student fields provided"}), 400

    r = _sb_patch(
        f"{SUPABASE_URL}/rest/v1/students?id=eq.{student_id}",
        headers=get_headers(),
        json=payload,
    )
    if r.ok:
        return jsonify(payload)
    return jsonify({"error": r.text}), r.status_code

# ----------------- SUNDAY SCHEDULE -----------------
SUNDAY_SCHEDULE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sunday_schedule.json")


def _validate_sunday_records(data):
    if not isinstance(data, list) or any(
        not isinstance(record, dict)
        or not isinstance(record.get("date"), str)
        or not isinstance(record.get("id"), str)
        or not isinstance(record.get("classes"), list)
        for record in data
    ):
        raise ValueError("Sunday schedule data must be a list.")
    return data


def load_sunday_schedule():
    remote = supabase_kv_get("sunday_schedule")
    if isinstance(remote, list):
        return _validate_sunday_records(remote)
    if not os.path.exists(SUNDAY_SCHEDULE_FILE):
        return []
    with open(SUNDAY_SCHEDULE_FILE, "r", encoding="utf-8") as file:
        data = json.load(file)
    return _validate_sunday_records(data)


def save_sunday_schedule(records):
    supabase_kv_set("sunday_schedule", records)
    try:
        with open(SUNDAY_SCHEDULE_FILE, "w", encoding="utf-8") as file:
            json.dump(records, file, ensure_ascii=False, indent=2)
    except OSError:
        pass


@app.route("/api/sunday-schedule", methods=["GET", "POST", "DELETE"])
def sunday_schedule():
    try:
        records = load_sunday_schedule()
    except (OSError, ValueError):
        logging.exception("Could not read Sunday schedule")
        return jsonify({"error": "Sunday schedule data could not be read."}), 500

    if request.method == "GET":
        selected_date = (request.args.get("date") or "").strip()
        if selected_date:
            records = [r for r in records if r.get("date") == selected_date]
        return jsonify(records)

    # Enforce Admin -> Teacher permission toggle for modifying Sunday schedule
    if session.get("role") == "teacher":
        perms = load_teacher_permissions()
        if not perms.get("allow_teacher_sunday_schedule", True):
            return jsonify({"error": "Admin has disabled teacher permission to manage Custom Sunday Classes."}), 403

    if request.method == "DELETE":
        schedule_id = (request.json or {}).get("id")
        if not schedule_id:
            return jsonify({"error": "Schedule id is required."}), 400
        if not any(r.get("id") == schedule_id for r in records):
            return jsonify({"error": "Sunday schedule not found."}), 404
        records = [r for r in records if r.get("id") != schedule_id]
        try:
            save_sunday_schedule(records)
        except OSError:
            logging.exception("Could not save Sunday schedule")
            return jsonify({"error": "Sunday schedule could not be saved."}), 500
        return jsonify({"success": True})

    data = request.json or {}
    schedule_date = (data.get("date") or "").strip()
    classes = data.get("classes") or []
    note = (data.get("note") or "").strip()
    notify_parents = bool(data.get("notify_parents", False))

    if not schedule_date:
        return jsonify({"error": "Sunday date is required"}), 400

    try:
        parsed_date = date.fromisoformat(schedule_date)
    except ValueError:
        return jsonify({"error": "Invalid date"}), 400

    if parsed_date.weekday() != 6:
        return jsonify({"error": "The selected date must be a Sunday"}), 400

    if not isinstance(classes, list) or not classes:
        return jsonify({"error": "Select at least one class."}), 400
    valid_classes = set(load_classes())
    invalid_classes = sorted(set(str(item) for item in classes) - valid_classes)
    if invalid_classes:
        return jsonify({"error": "Schedule contains an invalid class."}), 400

    record = {
        "id": schedule_date,
        "date": schedule_date,
        "classes": sorted(set(classes)),
        "note": note,
    }
    records = [r for r in records if r.get("id") != schedule_date]
    records.append(record)
    records.sort(key=lambda r: r.get("date", ""))
    try:
        save_sunday_schedule(records)
    except OSError:
        logging.exception("Could not save Sunday schedule")
        return jsonify({"error": "Sunday schedule could not be saved."}), 500

    notified_families = 0
    if notify_parents and SUPABASE_URL and SUPABASE_KEY and not app.config.get("TESTING"):
        try:
            r_std = _sb_get(
                f"{SUPABASE_URL}/rest/v1/students?is_active=eq.true&select=family_id,class_level",
                headers=get_headers(),
            )
            if r_std.ok:
                target_set = set(record["classes"])
                fam_ids = sorted({
                    s.get("family_id")
                    for s in r_std.json()
                    if s.get("family_id") and s.get("class_level") in target_set
                })
                nice_date = parsed_date.strftime("%A, %d %b %Y")
                note_part = f" ({note})" if note else ""
                title = f"Sunday Class Scheduled — {nice_date}"
                body = f"PEMS Academy: Special Sunday class is scheduled on {nice_date}{note_part}."
                for fid in fam_ids:
                    append_notif_history(fid, title, body, kind="announcement")
                    # History is already recorded above as an announcement; without
                    # record_history=False the inbox showed this notice twice.
                    send_push_to_family(fid, title, body, tag=f"sunday-{schedule_date}", record_history=False)
                notified_families = len(fam_ids)
        except Exception:
            logging.exception("Failed sending Sunday schedule notifications")

    if notify_parents:
        return jsonify({**record, "notified_families": notified_families}), 201
    return jsonify(record), 201


# ----------------- HALLS MANAGEMENT & DISTRIBUTION -----------------
HALLS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "halls.json")
DEFAULT_HALLS = ["Hall 1", "Hall 2"]


def load_halls():
    remote = supabase_kv_get("halls")
    if isinstance(remote, list) and all(isinstance(h, str) and h.strip() for h in remote):
        data = remote
    else:
        if not os.path.exists(HALLS_FILE):
            return list(DEFAULT_HALLS)
        with open(HALLS_FILE, "r", encoding="utf-8") as file:
            data = json.load(file)
        if not isinstance(data, list) or not all(isinstance(h, str) and h.strip() for h in data):
            raise ValueError("Halls data must be a list of non-empty strings.")
    cleaned = []
    seen = set()
    for h in data:
        name = h.strip()
        if name.lower() not in seen:
            seen.add(name.lower())
            cleaned.append(name)
    return cleaned or list(DEFAULT_HALLS)


def save_halls(halls):
    supabase_kv_set("halls", halls)
    try:
        with open(HALLS_FILE, "w", encoding="utf-8") as file:
            json.dump(halls, file, ensure_ascii=False, indent=2)
    except OSError:
        pass


@app.route("/api/halls", methods=["GET", "POST", "PATCH", "DELETE"])
def manage_halls():
    try:
        halls = load_halls()
    except (OSError, ValueError):
        logging.exception("Could not read halls")
        return jsonify({"error": "Halls configuration could not be read."}), 500

    if request.method == "GET":
        # Also merge any hall_name currently in use by active students so nothing gets hidden
        try:
            rows, error = fetch_all("students", {"is_active": "eq.true", "select": "hall_name"})
            if not error:
                existing_lower = {h.lower() for h in halls}
                for row in rows:
                    hn = (row.get("hall_name") or "").strip()
                    if hn and hn.lower() not in existing_lower:
                        halls.append(hn)
                        existing_lower.add(hn.lower())
        except Exception:
            pass
        allowed_halls = _get_allowed_teacher_halls()
        if allowed_halls is not None:
            halls = [h for h in halls if h in allowed_halls]
        return jsonify({"halls": halls})

    data = request.json or {}

    if request.method == "POST":
        name = (data.get("name") or "").strip()
        if not name or len(name) > 50:
            return jsonify({"error": "Hall name is required (max 50 characters)."}), 400
        if any(h.lower() == name.lower() for h in halls):
            return jsonify({"error": f"Hall '{name}' already exists."}), 409
        halls.append(name)
        try:
            save_halls(halls)
        except OSError:
            logging.exception("Could not save halls")
            return jsonify({"error": "Could not save halls."}), 500
        return jsonify({"halls": halls, "added": name}), 201

    if request.method == "PATCH":
        old_name = (data.get("old_name") or "").strip()
        new_name = (data.get("new_name") or "").strip()
        if not old_name or not new_name or len(new_name) > 50:
            return jsonify({"error": "Both old_name and new_name are required (max 50 characters)."}), 400
        if old_name not in halls:
            return jsonify({"error": f"Hall '{old_name}' not found."}), 404
        if old_name.lower() != new_name.lower() and any(h.lower() == new_name.lower() for h in halls):
            return jsonify({"error": f"Hall '{new_name}' already exists."}), 409

        r = _sb_patch(
            f"{SUPABASE_URL}/rest/v1/students",
            headers=get_headers(),
            params={"hall_name": f"eq.{old_name}"},
            json={"hall_name": new_name},
        )
        if not r.ok:
            return jsonify({"error": f"Could not update students in '{old_name}': {r.text}"}), r.status_code

        halls = [new_name if h == old_name else h for h in halls]
        try:
            save_halls(halls)
        except OSError:
            logging.exception("Could not save halls")
            return jsonify({"error": "Could not save halls."}), 500
        return jsonify({"halls": halls, "old_name": old_name, "new_name": new_name})

    if request.method == "DELETE":
        name = (data.get("name") or "").strip()
        if not name or name not in halls:
            return jsonify({"error": "Hall not found."}), 404
        if len(halls) <= 1:
            return jsonify({"error": "Cannot delete the last remaining hall."}), 400
        remaining = [h for h in halls if h != name]
        reassign_to = (data.get("reassign_to") or "").strip() or remaining[0]
        if reassign_to not in remaining:
            return jsonify({"error": f"Reassign target '{reassign_to}' is not a valid remaining hall."}), 400

        r = _sb_patch(
            f"{SUPABASE_URL}/rest/v1/students",
            headers=get_headers(),
            params={"hall_name": f"eq.{name}"},
            json={"hall_name": reassign_to},
        )
        if not r.ok:
            return jsonify({"error": f"Could not reassign students from '{name}': {r.text}"}), r.status_code

        try:
            save_halls(remaining)
        except OSError:
            logging.exception("Could not save halls")
            return jsonify({"error": "Could not save halls."}), 500
        return jsonify({"halls": remaining, "deleted": name, "reassigned_to": reassign_to})


@app.route("/api/halls/assign", methods=["POST"])
def assign_students_to_hall():
    data = request.json or {}
    student_ids = data.get("student_ids") or []
    hall_name = (data.get("hall_name") or "").strip()

    if not hall_name or len(hall_name) > 50:
        return jsonify({"error": "Valid hall_name is required."}), 400
    if not isinstance(student_ids, list) or not student_ids:
        return jsonify({"error": "Select at least one student to move."}), 400

    cleaned_ids = [str(sid).strip() for sid in student_ids if str(sid).strip()]
    if not cleaned_ids:
        return jsonify({"error": "Select at least one valid student."}), 400

    # Ensure hall exists in halls.json as well
    try:
        halls = load_halls()
        if not any(h.lower() == hall_name.lower() for h in halls):
            halls.append(hall_name)
            save_halls(halls)
    except (OSError, ValueError):
        pass

    id_filter = ",".join(cleaned_ids)
    r = _sb_patch(
        f"{SUPABASE_URL}/rest/v1/students",
        headers=get_headers(),
        params={"id": f"in.({id_filter})"},
        json={"hall_name": hall_name},
    )
    if not r.ok:
        return jsonify({"error": r.text}), r.status_code
    return jsonify({"updated": len(cleaned_ids), "hall_name": hall_name})

@app.route("/sw.js")
def service_worker():
    resp = send_from_directory(os.path.join(app.root_path, "static"), "sw.js", mimetype="application/javascript")
    resp.headers["Service-Worker-Allowed"] = "/"
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


# ----------------- WEB PUSH NOTIFICATIONS (100% FREE VAPID) -----------------
PUSH_SUBS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "push_subscriptions.json")
NOTIF_HISTORY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "notifications_history.json")
SYS_STORE_CLASS = "__SYS_STORE__"


def _supabase_kv_enabled():
    if app.config.get("TESTING"):
        return False
    return bool(SUPABASE_URL and SUPABASE_KEY and "example.supabase.co" not in SUPABASE_URL)


_KV_MISSING_SENTINEL = ("__KV_MISSING__",)


def supabase_kv_get(key, *, timeout=8):
    """Read a persistent JSON blob from Supabase (cached in-memory + pooled HTTP keep-alive)."""
    if not _supabase_kv_enabled():
        return None
    cached = _cache_get(f"kv:{key}")
    if cached is not None:
        return None if cached == _KV_MISSING_SENTINEL else cached
    try:
        r = _sb_get(
            f"{SUPABASE_URL}/rest/v1/announcements",
            headers=get_headers(),
            params={"target_class": f"eq.{SYS_STORE_CLASS}", "title": f"eq.{key}", "select": "id,message", "order": "created_at.asc", "limit": "1"},
            timeout=timeout,
        )
        if r.ok:
            rows = r.json()
            if rows:
                row_id = rows[0].get("id")
                if row_id:
                    _cache_set(f"kv_id:{key}", row_id, ttl_seconds=3600)
                val = json.loads(rows[0].get("message") or "null")
                _cache_set(f"kv:{key}", _KV_MISSING_SENTINEL if val is None else val, ttl_seconds=60)
                return val
            _cache_set(f"kv:{key}", _KV_MISSING_SENTINEL, ttl_seconds=60)
        else:
            _note_kv_read_failure(key)
    except Exception:
        _note_kv_read_failure(key)
    return None


def supabase_kv_prefetch(keys, *, timeout=4):
    """Load several saved-data keys in ONE Supabase read and fill the 60 s cache.

    Keys already cached are skipped. A key with no stored row is cached as missing,
    exactly as supabase_kv_get would do. If the read fails nothing is cached, so each
    key falls back to its own read (and its own failure guard) later."""
    if not _supabase_kv_enabled():
        return
    wanted = [key for key in dict.fromkeys(keys) if _cache_get(f"kv:{key}") is None]
    if len(wanted) < 2:
        return
    titles = ",".join(f'"{key}"' for key in wanted)
    try:
        r = _sb_get(
            f"{SUPABASE_URL}/rest/v1/announcements",
            headers=get_headers(),
            params={"target_class": f"eq.{SYS_STORE_CLASS}", "title": f"in.({titles})",
                    "select": "id,title,message", "order": "created_at.asc"},
            timeout=timeout,
        )
        if not r.ok:
            return
        rows = r.json()
        if not isinstance(rows, list):
            return
        found = {}
        for row in rows:
            # Same rule as supabase_kv_get: the oldest row for a key wins.
            if row.get("title") in wanted and row.get("title") not in found:
                found[row["title"]] = row
        parsed = {}
        for key, row in found.items():
            parsed[key] = (row.get("id"), json.loads(row.get("message") or "null"))
    except Exception:
        return
    for key in wanted:
        if key in parsed:
            row_id, val = parsed[key]
            if row_id:
                _cache_set(f"kv_id:{key}", row_id, ttl_seconds=3600)
            _cache_set(f"kv:{key}", _KV_MISSING_SENTINEL if val is None else val, ttl_seconds=60)
        else:
            _cache_set(f"kv:{key}", _KV_MISSING_SENTINEL, ttl_seconds=60)


PARENT_PORTAL_KV_KEYS = (
    "parent_enrollment_requests", "student_pricing", "parent_enrollment_options",
    "fee_plan_versions", "fee_plan", "test_fees", "test_sessions", "combined_online_payments", "test_fee_changes",
)


def _note_kv_read_failure(key):
    """Remember, for this request only, that reading `key` from Supabase failed.
    A save of the same key in this request is then refused instead of overwriting
    the stored data with an empty default."""
    if has_request_context():
        failed = getattr(g, "kv_read_failures", None)
        if failed is None:
            failed = g.kv_read_failures = set()
        failed.add(key)


def supabase_kv_set(key, value):
    """Persist a JSON blob in Supabase (pooled HTTP + instant in-memory cache update)."""
    if not _supabase_kv_enabled():
        return False
    try:
        headers = get_headers()
        raw = json.dumps(value, ensure_ascii=False)
        cached_row_id = _cache_get(f"kv_id:{key}")
        if cached_row_id:
            pr = _sb_patch(
                f"{SUPABASE_URL}/rest/v1/announcements",
                headers=headers,
                params={"id": f"eq.{cached_row_id}"},
                json={"message": raw},
                timeout=8,
            )
            if pr.ok and pr.json():
                _cache_set(f"kv:{key}", _KV_MISSING_SENTINEL if value is None else value, ttl_seconds=60)
                return True
        r = _sb_get(
            f"{SUPABASE_URL}/rest/v1/announcements",
            headers=headers,
            params={"target_class": f"eq.{SYS_STORE_CLASS}", "title": f"eq.{key}", "select": "id", "order": "created_at.asc", "limit": "1"},
            timeout=8,
        )
        if r.ok and r.json():
            row_id = r.json()[0]["id"]
            _cache_set(f"kv_id:{key}", row_id, ttl_seconds=3600)
            pr = _sb_patch(
                f"{SUPABASE_URL}/rest/v1/announcements",
                headers=headers,
                params={"id": f"eq.{row_id}"},
                json={"message": raw},
                timeout=8,
            )
            if pr.ok:
                _cache_set(f"kv:{key}", _KV_MISSING_SENTINEL if value is None else value, ttl_seconds=60)
            return pr.ok
        pr = _sb_post(
            f"{SUPABASE_URL}/rest/v1/announcements",
            headers=headers,
            json={"title": key, "message": raw, "target_class": SYS_STORE_CLASS},
            timeout=8,
        )
        if pr.ok:
            created = pr.json()
            if isinstance(created, list) and created and created[0].get("id"):
                _cache_set(f"kv_id:{key}", created[0]["id"], ttl_seconds=3600)
            _cache_set(f"kv:{key}", _KV_MISSING_SENTINEL if value is None else value, ttl_seconds=60)
        return pr.ok
    except Exception:
        return False


def load_notif_history():
    remote = supabase_kv_get("parent_notif_history")
    if isinstance(remote, list):
        return remote
    if not os.path.exists(NOTIF_HISTORY_FILE):
        return []
    try:
        with open(NOTIF_HISTORY_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


_notif_history_lock = threading.Lock()


def append_notif_history(family_id, title, body, kind="fee"):
    if not family_id:
        return
    now_iso = datetime.now(timezone.utc).isoformat()
    day_prefix = now_iso[:10]
    with _notif_history_lock:
        items = load_notif_history()
        for existing in items:
            if (
                existing.get("family_id") == family_id
                and existing.get("kind") == kind
                and existing.get("title") == title
                and existing.get("body") == body
                and str(existing.get("created_at") or "")[:10] == day_prefix
            ):
                return
        items.insert(0, {
            "id": secrets.token_hex(8),
            "family_id": family_id,
            "kind": kind,
            "title": title,
            "body": body,
            "created_at": now_iso,
        })
        trimmed = items[:250]
        # Persist to Supabase so in-app parent fee reminders survive Render sleeps/restarts
        supabase_kv_set("parent_notif_history", trimmed)
        try:
            with open(NOTIF_HISTORY_FILE, "w", encoding="utf-8") as f:
                json.dump(trimmed, f, ensure_ascii=False, indent=2)
        except OSError:
            logging.exception("Could not save notification history")


_push_subs_lock = threading.Lock()
_push_table_state = {"available": None, "checked_at": 0.0}


def _push_table_available():
    """Detect whether the dedicated Supabase push_subscriptions table has been created."""
    if not _supabase_kv_enabled() or app.config.get("TESTING"):
        return False
    now = time.time()
    if _push_table_state["available"] is True:
        return True
    if _push_table_state["available"] is False and (now - _push_table_state["checked_at"]) < 60:
        return False
    try:
        r = _sb_get(
            f"{SUPABASE_URL}/rest/v1/push_subscriptions",
            headers=get_headers(),
            params={"select": "endpoint", "limit": "1"},
            timeout=5,
        )
        ok = r.ok
        _push_table_state["available"] = ok
        _push_table_state["checked_at"] = now
        return ok
    except Exception:
        _push_table_state["available"] = False
        _push_table_state["checked_at"] = now
        return False


def _row_to_push_entry(row):
    sub = row.get("subscription")
    if not isinstance(sub, dict):
        sub = {
            "endpoint": row.get("endpoint"),
            "keys": {"p256dh": row.get("p256dh"), "auth": row.get("auth")},
        }
    return {
        "family_id": row.get("family_id"),
        "subscription": sub,
        "updated_at": row.get("updated_at") or "",
    }


def normalize_push_subscription(subscription):
    if not isinstance(subscription, dict):
        return None, "Valid push subscription data is required."
    endpoint = subscription.get("endpoint")
    if not isinstance(endpoint, str) or not endpoint.startswith("https://") or len(endpoint) > 2048:
        return None, "Push endpoint must be a valid HTTPS URL."
    try:
        parsed = urlparse(endpoint)
        hostname = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
    except ValueError:
        return None, "Push endpoint URL is invalid."
    if parsed.scheme != "https" or not hostname or port not in (None, 443) or parsed.username or parsed.password:
        return None, "Push endpoint must be a public HTTPS URL."
    if hostname in ("localhost", "localhost.localdomain") or hostname.endswith((".local", ".internal")) or "." not in hostname:
        return None, "Push endpoint must use a public host name."
    try:
        if not ipaddress.ip_address(hostname).is_global:
            return None, "Push endpoint must use a public host name."
    except ValueError:
        pass

    keys = subscription.get("keys")
    if not isinstance(keys, dict):
        return None, "Push subscription keys are missing."
    normalized_keys = {}
    for key_name, expected_bytes in (("p256dh", 65), ("auth", 16)):
        key_value = keys.get(key_name)
        if not isinstance(key_value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", key_value):
            return None, "Push subscription keys are invalid."
        try:
            padded = key_value + ("=" * ((4 - len(key_value) % 4) % 4))
            decoded = base64.urlsafe_b64decode(padded.encode("ascii"))
        except (ValueError, UnicodeEncodeError):
            return None, "Push subscription keys are invalid."
        if len(decoded) != expected_bytes:
            return None, "Push subscription keys are invalid."
        normalized_keys[key_name] = key_value

    return {"endpoint": endpoint, "keys": normalized_keys}, None


def _push_endpoint_ref(endpoint):
    return hashlib.sha256(str(endpoint or "").encode("utf-8")).hexdigest()[:12]


def _teacher_subscription_owned(entry):
    if session.get("role") == "admin":
        return True
    if session.get("role") != "teacher":
        return False
    current_teacher_id = str(session.get("teacher_id") or "")
    stored_teacher_id = str(entry.get("teacher_id") or "")
    if current_teacher_id and stored_teacher_id:
        return current_teacher_id == stored_teacher_id
    current_name = (session.get("teacher_name") or "").strip().casefold()
    stored_name = (entry.get("teacher_name") or "").strip().casefold()
    if stored_name:
        return bool(current_name and current_name == stored_name)
    return not current_teacher_id


def _load_legacy_push_subscriptions():
    remote = supabase_kv_get("push_subscriptions")
    if isinstance(remote, list):
        return remote
    if not os.path.exists(PUSH_SUBS_FILE):
        return []
    try:
        with open(PUSH_SUBS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def is_push_endpoint_registered(endpoint: str, family_id=None) -> bool:
    """Fast O(1) indexed check for a single device push endpoint without downloading all subscriptions."""
    if not endpoint:
        return False
    if _push_table_available():
        try:
            params = {"endpoint": f"eq.{endpoint}", "select": "endpoint", "limit": "1"}
            if family_id:
                params["family_id"] = f"eq.{family_id}"
            r = _sb_get(
                f"{SUPABASE_URL}/rest/v1/push_subscriptions",
                headers=get_headers(),
                params=params,
                timeout=5,
            )
            if r.ok and r.json():
                return True
        except Exception:
            pass
    legacy = _load_legacy_push_subscriptions()
    return any(
        (s.get("subscription") or {}).get("endpoint") == endpoint
        and (not family_id or s.get("family_id") == family_id)
        for s in legacy
    )


def load_push_subscriptions():
    if _push_table_available():
        try:
            rows, error = fetch_all("push_subscriptions", {"select": "family_id,endpoint,p256dh,auth,subscription,updated_at"})
            if not error:
                table_subs = [_row_to_push_entry(row) for row in rows if row.get("endpoint")]
                # Merge any legacy subscriptions not yet migrated so zero parents lose alerts
                legacy = _load_legacy_push_subscriptions()
                seen_ep = {(s.get("subscription") or {}).get("endpoint") for s in table_subs}
                for item in legacy:
                    ep = (item.get("subscription") or {}).get("endpoint")
                    if ep and ep not in seen_ep:
                        table_subs.append(item)
                        seen_ep.add(ep)
                return table_subs
        except Exception:
            logging.exception("Failed reading push_subscriptions table, falling back to legacy store")
    return _load_legacy_push_subscriptions()


def save_push_subscriptions(subs):
    with _push_subs_lock:
        supabase_kv_set("push_subscriptions", subs)
        try:
            with open(PUSH_SUBS_FILE, "w", encoding="utf-8") as f:
                json.dump(subs, f, ensure_ascii=False, indent=2)
        except OSError:
            pass


def upsert_push_subscription(family_id, subscription):
    """Save or update a single device push subscription (atomic in push_subscriptions table when available)."""
    endpoint = subscription["endpoint"]
    keys = subscription.get("keys") or {}
    now_iso = datetime.now(timezone.utc).isoformat()
    if _push_table_available():
        upsert_headers = {**get_headers(), "Prefer": "resolution=merge-duplicates,return=minimal"}
        payload = {
            "family_id": family_id,
            "endpoint": endpoint,
            "p256dh": keys.get("p256dh", ""),
            "auth": keys.get("auth", ""),
            "subscription": subscription,
            "updated_at": now_iso,
        }
        for attempt in range(2):
            try:
                r = _sb_post(
                    f"{SUPABASE_URL}/rest/v1/push_subscriptions",
                    headers=upsert_headers,
                    params={"on_conflict": "endpoint"},
                    json=payload,
                    timeout=8,
                )
                if r.ok:
                    return True
                logging.warning("push_subscriptions upsert attempt %d failed (HTTP %s).", attempt + 1, r.status_code)
            except Exception:
                logging.exception("Failed upserting into push_subscriptions table (attempt %d)", attempt + 1)
        return False

    with _push_subs_lock:
        subs = _load_legacy_push_subscriptions()
        subs = [s for s in subs if (s.get("subscription") or {}).get("endpoint") != endpoint]
        subs.append({
            "family_id": family_id,
            "subscription": subscription,
            "updated_at": now_iso,
        })
        kv_enabled = _supabase_kv_enabled()
        kv_ok = supabase_kv_set("push_subscriptions", subs) if kv_enabled else False
        file_ok = False
        try:
            with open(PUSH_SUBS_FILE, "w", encoding="utf-8") as f:
                json.dump(subs, f, ensure_ascii=False, indent=2)
            file_ok = True
        except OSError:
            logging.exception("Could not write push_subscriptions.json")
        # In cloud/Supabase mode, require durable Supabase persistence; in local/test mode, local file suffices
        return bool(kv_ok if kv_enabled else file_ok)


def delete_push_endpoints(endpoints, family_id=None):
    """Remove expired or unsubscribed endpoints from push_subscriptions table and legacy store."""
    ep_set = {e for e in (endpoints or []) if e}
    if not ep_set:
        return 0
    removed = 0
    if _push_table_available():
        for ep in ep_set:
            try:
                params = {"endpoint": f"eq.{ep}"}
                if family_id:
                    params["family_id"] = f"eq.{family_id}"
                r = _sb_delete(
                    f"{SUPABASE_URL}/rest/v1/push_subscriptions",
                    headers=get_headers(),
                    params=params,
                    timeout=8,
                )
                if r.ok:
                    rows = r.json() if r.text.strip().startswith("[") else []
                    removed += len(rows) if isinstance(rows, list) else (0 if family_id else 1)
            except Exception:
                pass
    with _push_subs_lock:
        subs = _load_legacy_push_subscriptions()
        before = len(subs)
        subs = [
            s for s in subs
            if not (
                (s.get("subscription") or {}).get("endpoint") in ep_set
                and (not family_id or s.get("family_id") == family_id)
            )
        ]
        diff = before - len(subs)
        if diff > 0:
            removed += diff
            supabase_kv_set("push_subscriptions", subs)
            try:
                with open(PUSH_SUBS_FILE, "w", encoding="utf-8") as f:
                    json.dump(subs, f, ensure_ascii=False, indent=2)
            except OSError:
                pass
    return removed


def _deliver_single_push(sub_info, payload, retry_transient=False):
    """Send web push; acceptance by the push service is not a device receipt."""
    endpoint = sub_info.get("endpoint")
    for attempt in range(2 if retry_transient else 1):
        try:
            webpush(
                subscription_info=sub_info,
                data=payload,
                vapid_private_key=VAPID_PRIVATE_KEY,
                vapid_claims={"sub": VAPID_EMAIL},
                ttl=86400,
                headers={"Urgency": "high"},
                timeout=10,
            )
            return "sent", endpoint, None
        except WebPushException as exc:
            response = getattr(exc, "response", None)
            status = getattr(response, "status_code", None)
            if status in (404, 410):
                return "expired", endpoint, f"Expired device (HTTP {status})"
            # Only retry an explicit transient rejection. Do not retry an ambiguous
            # timeout (could have been accepted), an expired device or bad keys.
            if retry_transient and attempt == 0 and status in (429, 500, 502, 503, 504):
                retry_after = (getattr(response, "headers", None) or {}).get("Retry-After")
                if retry_after is None or (str(retry_after).isdigit() and int(retry_after) <= 2):
                    time.sleep(max(0.5, float(retry_after or 0)))
                    continue
            detail = f"HTTP {status}" if status else "Push service request failed."
            logging.warning("Web push rejected (%s), device %s", detail, _push_endpoint_ref(endpoint))
            return "failed", endpoint, detail
        except Exception:
            logging.warning("Web push could not be sent to device %s", _push_endpoint_ref(endpoint))
            return "failed", endpoint, "Push service request failed."


def send_push_to_family(family_id, title, body, url="/parent", tag="pems-fee", preloaded_subs=None, *, record_history=True):
    tag_str = str(tag or "")
    if tag_str.startswith("ann-"):
        kind = "announcement"
    elif tag_str.startswith("absent-"):
        kind = "absent"
    elif tag_str.startswith("quiz-"):
        kind = "quiz"
    else:
        kind = "fee"
    # Announcements are already read directly from Supabase's announcements table in /api/parent/notifications,
    # so skip writing N duplicate copies into parent_notif_history during large announcement blasts.
    if record_history and kind != "announcement":
        append_notif_history(family_id, title, body, kind=kind)
    if not (webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY):
        return {"sent": 0, "failed": 0, "no_subscription": 1, "errors": ["VAPID keys not configured on server."]}
    subs = preloaded_subs if preloaded_subs is not None else load_push_subscriptions()
    family_subs = [s for s in subs if str(s.get("family_id") or "") == str(family_id or "")]
    if not family_subs:
        return {"sent": 0, "failed": 0, "no_subscription": 1, "errors": [], "results": []}

    sent = 0
    failed = 0
    expired_endpoints = set()
    errors = []
    results = []
    payload = json.dumps({"title": title, "body": body, "url": url, "tag": tag})

    deliverable = [item for item in family_subs if isinstance(item.get("subscription"), dict)]
    for item in family_subs:
        if item not in deliverable:
            failed += 1
            results.append({"endpoint_ref": "unknown", "status": "invalid", "error": "Subscription data is missing."})

    if len(deliverable) == 1:
        outcomes = [_deliver_single_push(deliverable[0]["subscription"], payload, retry_transient=True)]
    elif deliverable:
        with ThreadPoolExecutor(max_workers=min(6, len(deliverable))) as pool:
            futures = [pool.submit(_deliver_single_push, item["subscription"], payload, retry_transient=True) for item in deliverable]
            outcomes = [future.result() for future in futures]
    else:
        outcomes = []

    for outcome, endpoint, error in outcomes:
        results.append({"endpoint_ref": _push_endpoint_ref(endpoint), "status": outcome, "error": error})
        if outcome == "sent":
            sent += 1
        elif outcome == "expired":
            expired_endpoints.add(endpoint)
            failed += 1
            if error:
                errors.append(error)
        else:
            failed += 1
            if error:
                errors.append(error)

    if expired_endpoints:
        delete_push_endpoints(expired_endpoints)

    return {"sent": sent, "failed": failed, "no_subscription": 0, "errors": errors[:5], "results": results}


@app.route("/api/parent/push/public-key")
def push_public_key():
    return jsonify({
        "public_key": VAPID_PUBLIC_KEY,
        "enabled": bool(webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY),
    })


@app.route("/api/parent/push/status", methods=["POST"])
def push_status():
    """Verify whether this exact device endpoint is saved in Supabase for the logged-in family."""
    family_id, err_resp = _require_parent_family_id()
    if err_resp:
        return err_resp
    data = request.json or {}
    endpoint = (data.get("endpoint") or "").strip()
    enabled = bool(webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY)
    if not family_id or not endpoint:
        return jsonify({"subscribed": False, "enabled": enabled, "public_key": VAPID_PUBLIC_KEY})

    is_saved = is_push_endpoint_registered(endpoint, family_id=family_id)
    return jsonify({
        "subscribed": is_saved,
        "enabled": enabled,
        "public_key": VAPID_PUBLIC_KEY,
    })


@app.route("/api/parent/push/subscribe", methods=["POST"])
def push_subscribe():
    data = request.json or {}
    family_id, err_resp = _require_parent_family_id(data.get("family_id"))
    if err_resp:
        return err_resp
    subscription, subscription_error = normalize_push_subscription(data.get("subscription"))
    if not family_id or subscription_error:
        return jsonify({"error": "family_id and valid push subscription are required."}), 400

    if not upsert_push_subscription(family_id, subscription):
        return jsonify({"error": "Could not save push subscription. Please try again."}), 502
    return jsonify({"success": True}), 201


@app.route("/api/parent/push/unsubscribe", methods=["POST"])
def push_unsubscribe():
    role = session.get("role")
    parent_fid = (session.get("parent_family_id") or "").strip()
    if role == "teacher":
        return jsonify({"error": "Use the teacher subscription endpoint for teacher devices."}), 403
    if _parent_auth_enforced() and not (parent_fid or role == "admin"):
        return jsonify({"error": "Authentication required."}), 401
    data = request.json or {}
    endpoint = (data.get("endpoint") or "").strip()
    if not endpoint:
        return jsonify({"error": "endpoint is required."}), 400

    if role != "admin" and not is_push_endpoint_registered(endpoint, family_id=parent_fid):
        if is_push_endpoint_registered(endpoint):
            return jsonify({"error": "This device belongs to another family account."}), 403
        return jsonify({"success": True, "removed": 0})
    scoped_fid = None if role == "admin" else parent_fid
    removed = delete_push_endpoints([endpoint], family_id=scoped_fid)
    return jsonify({"success": True, "removed": removed})


@app.route("/api/parent/push/test-self", methods=["POST"])
def push_test_self():
    """Allow staff diagnostics only. Parent clients never send welcome/test pushes."""
    role = session.get("role")
    is_staff = role in ("admin", "teacher")
    parent_fid = (session.get("parent_family_id") or "").strip()
    if _parent_auth_enforced() and not (parent_fid or is_staff):
        return jsonify({"error": "Authentication required."}), 401
    data = request.json or {}
    sub_info = data.get("subscription")
    portal_url = data.get("url") or "/parent"
    if not isinstance(sub_info, dict) or not sub_info.get("endpoint"):
        return jsonify({"error": "No push subscription found on this device."}), 400
    sub_info, subscription_error = normalize_push_subscription(sub_info)
    if subscription_error:
        return jsonify({"error": subscription_error}), 400
    endpoint = sub_info["endpoint"]
    # Verify the endpoint is registered to this authenticated caller (prevents SSRF / arbitrary push relay)
    if _parent_auth_enforced():
        if role == "admin":
            teacher_eps = {(s.get("subscription") or {}).get("endpoint") for s in load_teacher_push_subscriptions()}
            if endpoint not in teacher_eps:
                return jsonify({"error": "Device subscription is not registered yet."}), 403
        elif role == "teacher":
            entries = [
                entry for entry in load_teacher_push_subscriptions()
                if (entry.get("subscription") or {}).get("endpoint") == endpoint
            ]
            if not any(_teacher_subscription_owned(entry) for entry in entries):
                return jsonify({"error": "Device subscription does not belong to this teacher."}), 403
        else:
            if not is_push_endpoint_registered(endpoint, family_id=parent_fid):
                return jsonify({"error": "Device subscription does not belong to this family account."}), 403
    # Older open tabs may still call this after enabling alerts. Never send
    # a diagnostic push to parents; academy alerts use the normal sender.
    if not is_staff or portal_url != "/teacher":
        return jsonify({"success": False, "sent": 0}), 410
    if not (webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY):
        return jsonify({"error": "Push notifications are not configured on the server."}), 500
    payload = json.dumps({
        "title": "PEMS Academy — Test Alert",
        "body": "If you see this in your phone notifications, alerts are working on this device.",
        "url": portal_url,
        "tag": f"pems-test-{int(time.time())}",
    })
    try:
        webpush(
            subscription_info=sub_info,
            data=payload,
            vapid_private_key=VAPID_PRIVATE_KEY,
            vapid_claims={"sub": VAPID_EMAIL},
            ttl=86400,
            headers={"Urgency": "high"},
            timeout=10,
        )
        return jsonify({"success": True, "sent": 1})
    except Exception as exc:
        return jsonify({"error": f"Push delivery failed: {str(exc)[:160]}"}), 502


@app.route("/api/parent/notifications")
def parent_notifications():
    family_id, err_resp = _require_parent_family_id(request.args.get("family_id"), allow_staff=True)
    if err_resp:
        return err_resp
    if not family_id:
        return jsonify({"error": "family_id is required."}), 400

    headers = get_headers()
    results = []
    seen_keys = set()

    # 1. Direct family notifications (fee reminders, quiz results & absent alerts)
    seen_absent_sigs = set()
    for item in load_notif_history():
        if item.get("family_id") == family_id:
            day_prefix = str(item.get("created_at", ""))[:10]
            key = (item.get("kind"), item.get("title"), item.get("body"), day_prefix)
            if key not in seen_keys:
                seen_keys.add(key)
                results.append(item)
                if item.get("kind") == "absent":
                    seen_absent_sigs.add((day_prefix, str(item.get("title") or "").lower(), str(item.get("body") or "").lower()))

    # 2 & 3. Fetch active students in this family + cached/parallel announcements
    def _fetch_family_kids():
        return _sb_get(
            f"{SUPABASE_URL}/rest/v1/students",
            headers=headers,
            params={"family_id": f"eq.{family_id}", "is_active": "eq.true", "select": "id,name,class_level"},
        )

    def _fetch_top_anns():
        cached_ann = _cache_get("announcements_top30")
        if cached_ann is not None:
            return cached_ann, True
        r_a = _sb_get(f"{SUPABASE_URL}/rest/v1/announcements?target_class=neq.{SYS_STORE_CLASS}&order=created_at.desc&limit=30", headers=headers)
        if not r_a.ok:
            return [], False
        rows_a = [a for a in r_a.json() if a.get("target_class") != SYS_STORE_CLASS]
        _cache_set("announcements_top30", rows_a, ttl_seconds=30)
        return rows_a, True

    if app.config.get("TESTING"):
        r_st = _fetch_family_kids()
        ann_rows, ann_ok = _fetch_top_anns()
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_st = pool.submit(_fetch_family_kids)
            f_an = pool.submit(_fetch_top_anns)
            r_st = f_st.result()
            ann_rows, ann_ok = f_an.result()

    kids = r_st.json() if r_st.ok else []
    kid_classes = {k.get("class_level") for k in kids if k.get("class_level")}
    kid_map = {k["id"]: k for k in kids if k.get("id")}

    if ann_ok:
        for a in ann_rows[:25]:
            if a.get("target_class") == SYS_STORE_CLASS:
                continue
            t_raw = (a.get("target_class") or "ALL").strip()
            t_list = [c.strip() for c in t_raw.split(",")]
            if t_raw == "ALL" or any(c in kid_classes for c in t_list):
                title = f"PEMS Academy — {a.get('title', 'Announcement')}"
                body = a.get("message", "")
                created_at = a.get("created_at") or ""
                key = ("announcement", title, body, str(created_at)[:10])
                if key not in seen_keys:
                    seen_keys.add(key)
                    results.append({
                        "id": f"ann-{a.get('id')}",
                        "family_id": family_id,
                        "kind": "announcement",
                        "title": a.get("title", "Announcement"),
                        "body": body,
                        "created_at": created_at,
                    })

    # 4. Recent Absent alerts for the family's children (last 14 days)
    if kid_map:
        since_date = (pkt_today() - timedelta(days=14)).isoformat()
        id_filter = ",".join(kid_map.keys())
        absent_rows, absent_error = fetch_all("attendance", {
                "student_id": f"in.({id_filter})",
                "attendance_date": f"gte.{since_date}",
                "select": "id,student_id,attendance_date,status,created_at,marked_by",
                "order": "attendance_date.desc",
            })
        if not absent_error:
            for raw_row in absent_rows:
                row = normalize_attendance_row_for_parent(raw_row)
                if not row or row.get("status") != "ABSENT":
                    continue
                stu = kid_map.get(row.get("student_id"), {})
                stu_name = stu.get("name", "Student")
                att_day = str(row.get("attendance_date") or "")
                # Skip if already present from push history for this child & date
                already_recorded = any(
                    (att_day in body_txt or day_p == att_day) and stu_name.lower() in (title_txt + " " + body_txt)
                    for (day_p, title_txt, body_txt) in seen_absent_sigs
                )
                if already_recorded:
                    continue
                results.append({
                    "id": f"abs-{row.get('id')}",
                    "family_id": family_id,
                    "kind": "absent",
                    "title": f"{stu_name} Marked Absent",
                    "body": f"{stu_name} ({stu.get('class_level', '')}) was marked Absent on {att_day}.",
                    "created_at": row.get("created_at") or f"{att_day}T00:00:00+00:00",
                })

    results.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return jsonify({"notifications": results[:30]})


@app.post("/api/admin/parent-push/test")
def admin_test_parent_push():
    if session.get("role") != "admin":
        return jsonify({"error": "Admin access required."}), 403
    data = request.get_json(silent=True)
    family_id = data.get("family_id") if isinstance(data, dict) else None
    if not isinstance(family_id, str) or not family_id.strip():
        return jsonify({"error": "Select one family."}), 400
    if not (webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY):
        return jsonify({"error": "Phone push is unavailable on the server."}), 503
    result = send_push_to_family(
        family_id.strip(),
        "PEMS Academy — Test Alert",
        "This is a test of your PEMS phone notifications.",
        tag=f"parent-test-{secrets.token_hex(8)}",
        record_history=False,
    )
    return jsonify({key: result[key] for key in ("sent", "failed", "no_subscription", "errors")})


def _paid_this_month(invoice_rows, family_rows):
    """Who has already paid this month, for fee reminders.

    A family counts as paid when it has a PAID family invoice, or when every active
    child has a PAID invoice of their own (families billed child by child)."""
    paid_student_ids = {
        inv["student_id"] for inv in invoice_rows
        if inv.get("student_id") and inv.get("status") == "PAID"
    }
    paid_family_ids = {
        inv["family_id"] for inv in invoice_rows
        if not inv.get("student_id") and inv.get("status") == "PAID"
    }
    for family in family_rows:
        active = [st for st in (family.get("students") or []) if st.get("is_active", True)]
        if active and all(st.get("id") in paid_student_ids for st in active):
            paid_family_ids.add(family.get("id"))
    return paid_family_ids, paid_student_ids


def _awaiting_tuition_check(invoice_rows, month_name):
    """Families whose tuition payment for this month is waiting for the academy to check it.

    Covers ordinary online payments (VERIFICATION_PENDING invoices) and combined
    JazzCash/Easypaisa payments that include tuition. Fee reminders skip these families."""
    waiting = {inv.get("family_id") for inv in invoice_rows
               if inv.get("status") == "VERIFICATION_PENDING" and inv.get("family_id")}
    for row in _combined_payments().values():
        if (row.get("status") == "PENDING" and row.get("month") == month_name
                and parse_money(row.get("tuition") or 0) > 0):
            waiting.add(row.get("family_id"))
    return waiting


def _fee_reminder_text(month_name, amount, due_day, today, manual=False):
    """(title, body) for a tuition reminder: a gentle one before the due day, an overdue one after it."""
    amount = int(float(amount or 0))
    if today.day > due_day:
        return ("PEMS Academy — Fee Overdue",
                f"Assalam-o-Alaikum, your {month_name} tuition fee (Rs. {amount:,}) is overdue. It was due on the "
                f"{format_ordinal_day(due_day)}. Please pay it as soon as possible.")
    tail = "Please submit it on time." if manual else "Please submit it."
    return ("PEMS Academy — Fee Reminder",
            f"Assalam-o-Alaikum, your {month_name} tuition fee (Rs. {amount:,}) is due on the {format_ordinal_day(due_day)}. {tail}")


def _unpaid_extra_fees_by_family(today, exclude_family_ids=()):
    """Unpaid test fees and one-off fees that are visible to parents, grouped by family.

    Fees inside a combined payment that is waiting for approval are left out."""
    month = fee_plan.month_key(today)
    in_review = {charge["id"] for payment in _combined_payments().values() if payment.get("status") == "PENDING"
                 for charge in payment.get("charges", [])}
    # A fee the parent has just asked to change, or a package request waiting for the academy, is about to
    # change: reminding the old amount would be wrong, so wait for the review.
    in_review |= {fid for fid, change in _test_fee_changes().items() if change.get("status") == "PENDING"}
    waiting = {(key.split(":test:")[0], row.get("session_id")) for key, row in _fee_store_get("parent_enrollment_requests", {}).items()
               if ":test:" in key and (row.get("status") or "PENDING") == "PENDING"}
    grouped = {}
    for fee in load_test_fees():
        if (fee.get("student_id"), fee.get("session_id")) in waiting:
            continue
        if (fee.get("status") != "PENDING" or fee.get("id") in in_review
                or str(fee.get("billing_month") or "") > month
                or fee.get("family_id") in exclude_family_ids or not fee.get("family_id")):
            continue
        grouped.setdefault(fee["family_id"], []).append(fee)
    return grouped


def _extra_fee_reminder_text(fees, today):
    """(title, body, overdue) for a family's unpaid test and one-off fees."""
    total = int(sum(parse_money(fee.get("amount") or 0) for fee in fees))
    dated = sorted(fee.get("due_date") or "9999-12-31" for fee in fees)
    overdue = dated[0] < today.isoformat()
    if len(fees) == 1:
        fee = fees[0]
        what = f"{fee.get('title') or 'Test fee'} for {fee.get('student_name') or 'your child'} (Rs. {total:,})"
        when = fee.get("due_date")
    else:
        what = f"{len(fees)} test or other fees (Rs. {total:,} in total)"
        when = dated[0] if dated[0] != "9999-12-31" else None
    try:
        nice = date.fromisoformat(when).strftime("%d %b %Y") if when else None
    except ValueError:
        nice = when
    if overdue:
        return ("PEMS Academy — Fee Overdue",
                f"Assalam-o-Alaikum, {what} is overdue" + (f". It was due on {nice}." if nice else ".") + " Please pay it as soon as possible.",
                True)
    return ("PEMS Academy — Fee Reminder",
            f"Assalam-o-Alaikum, {what} is due" + (f" on {nice}." if nice else ".") + " Please submit it on time.", False)


@app.route("/api/fees/send-reminder", methods=["POST"])
def send_fee_push_reminder():
    data = request.json or {}
    family_id = (data.get("family_id") or "").strip()
    send_all = bool(data.get("send_all"))
    # Preview only: who would get it, and who was already reminded today. Nothing is sent.
    dry_run = bool(data.get("dry_run"))
    # Sending to everyone skips families already reminded today unless the admin chose to include them.
    include_notified = bool(data.get("include_notified_today"))
    # One family already reminded today needs the admin's explicit "send again".
    resend_confirmed = bool(data.get("resend_confirmed"))
    if not family_id and not send_all:
        return jsonify({"error": "Provide family_id or send_all=true."}), 400

    headers = get_headers()
    current_month = pkt_now().strftime("%B %Y")
    r_fam = _sb_get(
        f"{SUPABASE_URL}/rest/v1/families",
        headers=headers,
        params={"select": "id,guardian_name,custom_monthly_fee,custom_due_day,students(id,custom_monthly_fee,is_active)"},
    )
    r_inv = _sb_get(
        f"{SUPABASE_URL}/rest/v1/fee_invoices",
        headers=headers,
        params={"month_year": f"eq.{current_month}", "select": "family_id,student_id,status"},
    )
    if not r_inv.ok and "student_id" in r_inv.text and "does not exist" in r_inv.text:
        r_inv = _sb_get(
            f"{SUPABASE_URL}/rest/v1/fee_invoices",
            headers=headers,
            params={"month_year": f"eq.{current_month}", "select": "family_id,status"},
        )
    if not r_fam.ok or not r_inv.ok:
        return jsonify({"error": "Could not load fee status for reminders."}), 502

    paid_family_ids, paid_student_ids = _paid_this_month(r_inv.json(), r_fam.json())
    awaiting_check = _awaiting_tuition_check(r_inv.json(), current_month)
    enrollment_requests = _fee_store_get("parent_enrollment_requests", {})
    targets = [_family_with_approved_tuition(row, current_month, enrollment_requests) for row in r_fam.json()]
    today = pkt_today()
    extra_fees = _unpaid_extra_fees_by_family(today)
    owes_tuition = lambda f: float(f.get("custom_monthly_fee") or 0) > 0 and f["id"] not in paid_family_ids
    if family_id:
        targets = [f for f in targets if f["id"] == family_id]
        if targets and not _family_is_billable(targets[0]):
            return jsonify({"error": "This family is deactivated, so no fee reminder was sent."}), 409
        if targets and family_id in awaiting_check:
            return jsonify({"error": "This family's payment is waiting for your approval. Check it before sending a reminder."}), 409
        if targets and not owes_tuition(targets[0]) and not extra_fees.get(family_id):
            return jsonify({"error": "This family has nothing unpaid, so no reminder was sent."}), 409
    else:
        targets = [
            f for f in targets
            if (owes_tuition(f) or extra_fees.get(f["id"]))
            and f["id"] not in awaiting_check and _family_is_billable(f)
        ]

    notified_today = fee_notified_on(today)
    already = [f for f in targets if f["id"] in notified_today]
    already_rows = [{"family_id": f["id"], "guardian_name": f.get("guardian_name") or "",
                     "entries": notified_today[f["id"]]} for f in already]
    if dry_run:
        return jsonify({"targets": len(targets), "already_notified_today": already_rows,
                        "not_yet_notified": len(targets) - len(already)})
    skipped_notified = 0
    if family_id and already and not resend_confirmed:
        last = notified_today[family_id][-1]
        return jsonify({
            "error": "This family was already sent a fee reminder today. Confirm to send another one.",
            "already_notified_today": True,
            "entries": notified_today[family_id],
            "last": last,
        }), 409
    if send_all and not include_notified:
        skipped_notified = len(already)
        targets = [f for f in targets if f["id"] not in notified_today]

    all_subs = load_push_subscriptions() if targets else []
    total_sent = 0
    total_failed = 0
    total_no_sub = 0
    all_errors = []
    notify_entries = []
    for fam in targets:
        fee_amt = int(float(fam.get("custom_monthly_fee") or 0))
        due_day = int(fam.get("custom_due_day") or 10)
        if owes_tuition(fam):
            title, body = _fee_reminder_text(current_month, fee_amt, due_day, today, manual=True)
            what = "tuition"
        else:
            title, body, _ = _extra_fee_reminder_text(extra_fees[fam["id"]], today)
            what = "extra"
        res = send_push_to_family(fam["id"], title, body, url="/parent", tag=f"fee-{current_month}", preloaded_subs=all_subs)
        notify_entries.append(_fee_notify_entry(fam, "manual", what, title, res))
        total_sent += res["sent"]
        total_failed += res["failed"]
        total_no_sub += res["no_subscription"]
        if res.get("errors"):
            all_errors.extend(res["errors"])

    record_fee_notifications(notify_entries, today)
    return jsonify({
        "targets": len(targets),
        "sent": total_sent,
        "failed": total_failed,
        "no_subscription": total_no_sub,
        "skipped_notified_today": skipped_notified,
        "families_phone": sum(1 for e in notify_entries if e["phone"] == "sent"),
        "families_no_device": sum(1 for e in notify_entries if e["phone"] == "no_device"),
        "families_failed": sum(1 for e in notify_entries if e["phone"] == "failed"),
        "errors": all_errors[:5],
    })


# ----------------- AUTOMATIC DAILY DUE-DATE FEE REMINDERS -----------------
FEE_REMINDER_LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fee_reminder_log.json")
PARENT_ACTIVITY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "parent_activity.json")


_parent_activity_write_lock = threading.Lock()
_parent_activity_memory_lock = threading.Lock()
_parent_activity_recent = {}


def load_parent_activity():
    """Merge login history rather than letting an older storage copy mask a recent sign-in."""
    combined = {}

    def merge(entries):
        if not isinstance(entries, dict):
            return
        for fid, entry in entries.items():
            if not isinstance(entry, dict) or not entry.get("last_login_at"):
                continue
            previous = combined.get(fid, {})
            if str(entry["last_login_at"]) >= str(previous.get("last_login_at") or ""):
                combined[fid] = dict(entry)

    merge(supabase_kv_get("parent_activity"))
    try:
        with open(PARENT_ACTIVITY_FILE, "r", encoding="utf-8") as f:
            merge(json.load(f))
    except (OSError, ValueError):
        pass
    with _parent_activity_memory_lock:
        merge(_parent_activity_recent)
    return combined


def record_parent_login(family_id):
    if not family_id:
        return
    with _parent_activity_write_lock:
        data = load_parent_activity()
        entry = dict(data.get(family_id) or {})
        entry["last_login_at"] = datetime.now(timezone.utc).isoformat()
        entry["login_count"] = int(entry.get("login_count") or 0) + 1
        data[family_id] = entry
        # Visible to Admin even if durable storage is temporarily unavailable;
        # the caller still records login in a background thread.
        if not app.config.get("TESTING"):
            with _parent_activity_memory_lock:
                _parent_activity_recent[family_id] = entry
        try:
            pending_path = PARENT_ACTIVITY_FILE + ".pending"
            with open(pending_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2)
            os.replace(pending_path, PARENT_ACTIVITY_FILE)
        except OSError:
            logging.warning("Could not cache parent sign-in history on disk.")
        if not supabase_kv_set("parent_activity", data) and _supabase_kv_enabled():
            logging.warning("Could not persist parent sign-in history to shared storage.")


def load_reminder_log():
    remote = supabase_kv_get("fee_reminder_log")
    if isinstance(remote, dict):
        return remote
    if not os.path.exists(FEE_REMINDER_LOG_FILE):
        return {}
    try:
        with open(FEE_REMINDER_LOG_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_reminder_log(log_data):
    supabase_kv_set("fee_reminder_log", log_data)
    try:
        with open(FEE_REMINDER_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump(log_data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


# ----- "notified today": which families got a fee reminder today, when, and how -----
FEE_NOTIFY_LOG_KEY = "fee_notify_log"
FEE_NOTIFY_LOG_DAYS = 7


def _fee_notify_entry(family, source, what, title, result):
    """One line of the admin's "reminded today" list. `result` is send_push_to_family's answer."""
    result = result or {}
    if result.get("sent"):
        phone = "sent"
    elif result.get("no_subscription"):
        phone = "no_device"
    else:
        phone = "failed"
    return {
        "family_id": family.get("id"),
        "guardian_name": family.get("guardian_name") or "",
        "at": pkt_now().isoformat(timespec="seconds"),
        "source": source,            # "auto" or "manual"
        "what": what,                # "tuition" or "extra" (test and one-off fees)
        "kind": "overdue" if "Overdue" in (title or "") else "reminder",
        "phone": phone,              # "sent" (accepted by the push service), "no_device" or "failed"
        "devices": int(result.get("sent") or 0),
    }


def load_fee_notify_log():
    data = _fee_store_get(FEE_NOTIFY_LOG_KEY, {})
    return data if isinstance(data, dict) else {}


def fee_notified_on(day=None):
    """{family_id: [entries, oldest first]} for one day (PKT)."""
    day_log = load_fee_notify_log().get((day or pkt_today()).isoformat())
    return day_log if isinstance(day_log, dict) else {}


def record_fee_notifications(entries, day=None):
    """Add reminder entries to today's log in one save and keep only the last week.
    Never raises: a reminder that went out must not look failed because the log could not be saved."""
    if not entries:
        return
    day_key = (day or pkt_today()).isoformat()
    try:
        with _fee_store_lock:
            log_data = load_fee_notify_log()
            day_log = log_data.get(day_key) if isinstance(log_data.get(day_key), dict) else {}
            for entry in entries:
                day_log.setdefault(entry["family_id"], []).append(entry)
            log_data[day_key] = day_log
            keep = sorted(log_data)[-FEE_NOTIFY_LOG_DAYS:]
            _fee_store_set(FEE_NOTIFY_LOG_KEY, {key: log_data[key] for key in keep})
    except Exception:
        logging.exception("Could not save the fee reminder log")


@app.route("/api/fees/notified-today")
def fees_notified_today():
    denied = _admin_only()
    if denied:
        return denied
    today = pkt_today()
    families = fee_notified_on(today)
    entries = [entry for rows in families.values() for entry in rows]
    return jsonify({
        "date": today.isoformat(),
        "families": families,
        "summary": {
            "families": len(families),
            "reminders": len(entries),
            "auto": sum(1 for e in entries if e.get("source") == "auto"),        # reminders, not families
            "manual": sum(1 for e in entries if e.get("source") == "manual"),
            "phone": len({e["family_id"] for e in entries if e.get("phone") == "sent"}),
            "in_app_only": len([fid for fid, rows in families.items() if not any(e.get("phone") == "sent" for e in rows)]),
        },
    })


def run_due_date_auto_reminders(today=None):
    """Send automatic fee push reminders every alternate day starting 5 days before due date until paid."""
    today = today or pkt_today()
    today_iso = today.isoformat()
    current_month = today.strftime("%B %Y")

    if not (webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY and SUPABASE_URL and SUPABASE_KEY):
        logging.warning(
            "Auto fee reminders skipped: missing config (webpush=%s, vapid_pub=%s, vapid_priv=%s, supabase=%s)",
            bool(webpush), bool(VAPID_PUBLIC_KEY), bool(VAPID_PRIVATE_KEY), bool(SUPABASE_URL and SUPABASE_KEY),
        )
        return {"checked": 0, "sent": 0, "skipped_already_sent": 0}

    headers = get_headers()
    r_fam = _sb_get(
        f"{SUPABASE_URL}/rest/v1/families",
        headers=headers,
        params={"select": "id,guardian_name,custom_monthly_fee,custom_due_day,students(id,custom_monthly_fee,is_active)"},
        timeout=15,
    )
    r_inv = _sb_get(
        f"{SUPABASE_URL}/rest/v1/fee_invoices",
        headers=headers,
        params={"month_year": f"eq.{current_month}", "select": "family_id,student_id,status"},
        timeout=15,
    )
    if not r_inv.ok and "student_id" in r_inv.text and "does not exist" in r_inv.text:
        r_inv = _sb_get(
            f"{SUPABASE_URL}/rest/v1/fee_invoices",
            headers=headers,
            params={"month_year": f"eq.{current_month}", "select": "family_id,status"},
            timeout=15,
        )
    if not r_fam.ok or not r_inv.ok:
        logging.warning(
            "Auto fee reminders could not load fee status (families=%s, invoices=%s)",
            getattr(r_fam, "status_code", None), getattr(r_inv, "status_code", None),
        )
        return {"error": "Could not load fee status."}

    paid_family_ids, paid_student_ids = _paid_this_month(r_inv.json(), r_fam.json())
    awaiting_check = _awaiting_tuition_check(r_inv.json(), current_month)

    log_data = load_reminder_log()
    all_subs = load_push_subscriptions()
    sent_today = 0
    in_app_only = 0
    failed_today = 0
    skipped = 0
    checked = 0
    log_dirty = False
    # A family the admin already reminded by hand today is not pushed again by the automatic run.
    reminded_by_hand = {fid for fid, rows in fee_notified_on(today).items()
                        if any(row.get("source") == "manual" for row in rows)}
    skipped_manual_today = 0
    notify_entries = []

    enrollment_requests = _fee_store_get("parent_enrollment_requests", {})
    for family in r_fam.json():
        fam = _family_with_approved_tuition(family, current_month, enrollment_requests)
        fid = fam.get("id")
        fee_amt = float(fam.get("custom_monthly_fee") or 0)
        if fee_amt <= 0:
            # Billed child by child: remind only for the children who have not paid yet.
            fee_amt = sum(
                float(st.get("custom_monthly_fee") or 0)
                for st in (fam.get("students") or [])
                if st.get("is_active", True) and st.get("id") not in paid_student_ids
            )
        due_day = int(fam.get("custom_due_day") or 5)
        if fee_amt <= 0 or fid in paid_family_ids or fid in awaiting_check or not _family_is_billable(fam):
            continue
        # Start reminding 5 days before due date (e.g. 15th -> 10th; 10th -> 5th; 5th -> 1st)
        reminder_start_day = max(1, due_day - 5)
        if today.day < reminder_start_day:
            continue
        checked += 1
        if fid in reminded_by_hand:
            skipped_manual_today += 1
            continue
        last_sent_iso = log_data.get(fid)
        if last_sent_iso:
            try:
                last_sent_date = date.fromisoformat(last_sent_iso)
                # Alternate days (1 day skip): require at least 2 days since last reminder
                if (today - last_sent_date).days < 2:
                    skipped += 1
                    continue
            except ValueError:
                if last_sent_iso == today_iso:
                    skipped += 1
                    continue

        title, body = _fee_reminder_text(current_month, fee_amt, due_day, today)
        res = send_push_to_family(fid, title, body, url="/parent", tag=f"fee-auto-{today_iso}", preloaded_subs=all_subs)
        notify_entries.append(_fee_notify_entry(fam, "auto", "tuition", title, res))
        if res["sent"] > 0 or res.get("no_subscription"):
            log_data[fid] = today_iso
            log_dirty = True
        if res["sent"] > 0:
            sent_today += 1
        elif res.get("no_subscription"):
            in_app_only += 1
        else:
            failed_today += 1

    # Unpaid test fees and one-off fees: same every-second-day rhythm, starting 3 days before the
    # earliest due date, for every active family, including families whose tuition is Rs. 0 or already paid.
    extra_sent = 0
    family_rows = {f.get("id"): f for f in r_fam.json()}
    for fid, fees in _unpaid_extra_fees_by_family(today).items():
        family = family_rows.get(fid)
        if family is None or fid in awaiting_check or not _family_is_billable(family):
            continue
        if fid in reminded_by_hand:
            continue
        earliest = min(fee.get("due_date") or today_iso for fee in fees)
        try:
            start = date.fromisoformat(earliest) - timedelta(days=3)
        except ValueError:
            continue
        if today < start:
            continue
        log_key = f"extra:{fid}"
        last = log_data.get(log_key)
        try:
            if last and (today - date.fromisoformat(last)).days < 2:
                continue
        except ValueError:
            if last == today_iso:
                continue
        title, body, _ = _extra_fee_reminder_text(fees, today)
        res = send_push_to_family(fid, title, body, url="/parent", tag=f"fee-extra-{today_iso}", preloaded_subs=all_subs)
        notify_entries.append(_fee_notify_entry(family, "auto", "extra", title, res))
        if res["sent"] > 0 or res.get("no_subscription"):
            log_data[log_key] = today_iso
            log_dirty = True
            extra_sent += 1

    if log_dirty:
        save_reminder_log(log_data)
    record_fee_notifications(notify_entries, today)

    logging.info(
        "Auto fee reminders (%s): checked=%d sent=%d in_app_only=%d failed=%d skipped=%d",
        today_iso, checked, sent_today, in_app_only, failed_today, skipped,
    )
    return {
        "date": today_iso,
        "checked": checked,
        "sent": sent_today,
        "in_app_only": in_app_only,
        "failed": failed_today,
        "skipped_already_sent": skipped,
        "skipped_reminded_by_hand_today": skipped_manual_today,
        "extra_fee_reminders": extra_sent,
    }


@app.route("/api/fees/run-auto-reminders", methods=["POST"])
def trigger_auto_reminders():
    result = run_due_date_auto_reminders()
    if "error" in result:
        return jsonify(result), 502
    return jsonify(result)


# ----------------- DAILY TEACHER ATTENDANCE PUSH REMINDER (PKT UTC+5) -----------------
PKT_TZ = timezone(timedelta(hours=5))
TEACHER_PUSH_SUBS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "teacher_push_subscriptions.json")
TEACHER_REMINDER_SETTINGS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "teacher_reminder_settings.json")
TEACHER_REMINDER_LOG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "teacher_reminder_log.json")


# ----- admin alerts: a phone/desktop push plus an in-app list for every parent request -----

ADMIN_PUSH_SUBS_KEY = "admin_push_subscriptions"
ADMIN_ALERTS_KEY = "admin_notifications"


def _admin_only():
    if _auth_enabled() and session.get("role") != "admin":
        return jsonify({"error": "Admin sign-in required."}), 401
    return None


def load_admin_push_subscriptions():
    data = _fee_store_get(ADMIN_PUSH_SUBS_KEY, [])
    return data if isinstance(data, list) else []


@app.route("/api/admin/push/status", methods=["POST"])
def admin_push_status():
    denied = _admin_only()
    if denied:
        return denied
    endpoint = ((request.json or {}).get("endpoint") or "").strip()
    enabled = bool(webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY)
    saved = bool(endpoint) and any((s.get("subscription") or {}).get("endpoint") == endpoint
                                   for s in load_admin_push_subscriptions())
    return jsonify({"subscribed": saved, "enabled": enabled, "devices": len(load_admin_push_subscriptions())})


@app.route("/api/admin/push/subscribe", methods=["POST"])
def admin_push_subscribe():
    denied = _admin_only()
    if denied:
        return denied
    subscription, problem = normalize_push_subscription((request.json or {}).get("subscription"))
    if problem:
        return jsonify({"error": problem}), 400
    endpoint = subscription["endpoint"]
    with _fee_store_lock:
        subs = [s for s in load_admin_push_subscriptions() if (s.get("subscription") or {}).get("endpoint") != endpoint]
        subs.append({"subscription": subscription, "updated_at": datetime.now(timezone.utc).isoformat()})
        _fee_store_set(ADMIN_PUSH_SUBS_KEY, subs)
    return jsonify({"success": True, "devices": len(subs)}), 201


@app.route("/api/admin/push/unsubscribe", methods=["POST"])
def admin_push_unsubscribe():
    denied = _admin_only()
    if denied:
        return denied
    endpoint = ((request.json or {}).get("endpoint") or "").strip()
    if not endpoint:
        return jsonify({"error": "endpoint is required."}), 400
    with _fee_store_lock:
        subs = load_admin_push_subscriptions()
        kept = [s for s in subs if (s.get("subscription") or {}).get("endpoint") != endpoint]
        if len(kept) != len(subs):
            _fee_store_set(ADMIN_PUSH_SUBS_KEY, kept)
    return jsonify({"success": True})


@app.route("/api/admin/notifications", methods=["GET"])
def admin_notifications():
    denied = _admin_only()
    if denied:
        return denied
    rows = _fee_store_get(ADMIN_ALERTS_KEY, [])
    return jsonify(rows if isinstance(rows, list) else [])


def send_push_to_admins(title, body, tag="admin-request", url="/?go=fees"):
    """Save the alert in the admin's in-app list, then push it to every subscribed admin device.
    Parents and teachers are never touched: admin devices live in their own list."""
    with _fee_store_lock:
        history = _fee_store_get(ADMIN_ALERTS_KEY, [])
        history = history if isinstance(history, list) else []
        history.insert(0, {"id": uuid.uuid4().hex[:12], "title": title, "body": body, "tag": tag,
                           "created_at": pkt_now().isoformat()})
        _fee_store_set(ADMIN_ALERTS_KEY, history[:50])
    if not (webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY):
        return {"sent": 0, "failed": 0}
    subs = load_admin_push_subscriptions()
    payload = json.dumps({"title": title, "body": body, "url": url, "tag": tag})
    sent = failed = 0
    dead = set()
    for entry in subs:
        if not entry.get("subscription"):
            continue
        outcome, endpoint, _ = _deliver_single_push(entry["subscription"], payload)
        if outcome == "sent":
            sent += 1
        else:
            failed += 1
            if outcome == "expired":
                dead.add(endpoint)
    if dead:
        with _fee_store_lock:
            _fee_store_set(ADMIN_PUSH_SUBS_KEY, [s for s in load_admin_push_subscriptions()
                                                 if (s.get("subscription") or {}).get("endpoint") not in dead])
    return {"sent": sent, "failed": failed}


def _notify_admins_async(family_id, title, text, tag):
    """One alert for a parent request: '<family>: <what they asked for>'. Runs off the request thread."""
    def _send():
        try:
            families, err = fetch_all("families", {"id": f"eq.{family_id}", "select": "id,guardian_name"}) if family_id else (None, True)
            name = next((f.get("guardian_name") for f in families or [] if f.get("id") == family_id), None) if not err else None
            send_push_to_admins(title, f"{name}: {text}" if name else text, tag=tag)
        except Exception:
            logging.exception("Could not send the admin alert")
    if app.config.get("TESTING"):
        _send()
    else:
        threading.Thread(target=_send, daemon=True).start()


def load_teacher_push_subscriptions():
    remote = supabase_kv_get("teacher_push_subscriptions")
    if isinstance(remote, list):
        return remote
    if not os.path.exists(TEACHER_PUSH_SUBS_FILE):
        return []
    try:
        with open(TEACHER_PUSH_SUBS_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except (OSError, ValueError):
        return []


def save_teacher_push_subscriptions(subs):
    supabase_kv_set("teacher_push_subscriptions", subs)
    try:
        with open(TEACHER_PUSH_SUBS_FILE, "w", encoding="utf-8") as f:
            json.dump(subs, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def _normalize_teacher_reminders(raw_list, fallback_time="16:35"):
    out = []
    for idx, item in enumerate(raw_list or []):
        if not isinstance(item, dict):
            continue
        t_val = str(item.get("time") or "").strip()
        if not re.match(r"^\d{2}:\d{2}$", t_val):
            continue
        hh, mm = map(int, t_val.split(":"))
        if hh > 23 or mm > 59:
            continue
        out.append({
            "id": str(item.get("id") or f"tr-{idx+1}").strip(),
            "label": (str(item.get("label") or "Attendance Reminder").strip())[:60],
            "time": t_val,
            "message": (str(item.get("message") or "Assalam-o-Alaikum, please take today's hall attendance now!").strip())[:240],
            "enabled": bool(item.get("enabled", True)),
        })
    if not out:
        out.append({
            "id": "tr-default",
            "label": "Daily Attendance",
            "time": fallback_time or "16:35",
            "message": "Assalam-o-Alaikum, please take today's hall attendance now!",
            "enabled": True,
        })
    return out


def load_teacher_reminder_settings():
    default_time = "16:35"
    data = None
    remote = supabase_kv_get("teacher_reminder_settings")
    if isinstance(remote, dict):
        data = remote
    elif os.path.exists(TEACHER_REMINDER_SETTINGS_FILE):
        try:
            with open(TEACHER_REMINDER_SETTINGS_FILE, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                data = loaded
        except (OSError, ValueError):
            pass
    if not isinstance(data, dict):
        data = {"enabled": True, "time": default_time}
    t_val = str(data.get("time") or default_time)
    reminders = _normalize_teacher_reminders(data.get("reminders"), fallback_time=t_val)
    return {
        "enabled": bool(data.get("enabled", True)),
        "time": reminders[0]["time"],
        "reminders": reminders,
    }


def save_teacher_reminder_settings(cfg):
    t_val = str((cfg or {}).get("time") or "16:35").strip() or "16:35"
    reminders = _normalize_teacher_reminders((cfg or {}).get("reminders"), fallback_time=t_val)
    clean = {
        "enabled": bool((cfg or {}).get("enabled", True)),
        "time": reminders[0]["time"],
        "reminders": reminders,
    }
    supabase_kv_set("teacher_reminder_settings", clean)
    try:
        with open(TEACHER_REMINDER_SETTINGS_FILE, "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
    except OSError:
        pass
    return clean


def load_teacher_reminder_log():
    remote = supabase_kv_get("teacher_reminder_log")
    if isinstance(remote, dict):
        return remote
    if os.path.exists(TEACHER_REMINDER_LOG_FILE):
        try:
            with open(TEACHER_REMINDER_LOG_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}
    return {}


def save_teacher_reminder_log(log_data):
    supabase_kv_set("teacher_reminder_log", log_data)
    try:
        with open(TEACHER_REMINDER_LOG_FILE, "w", encoding="utf-8") as f:
            json.dump(log_data, f, ensure_ascii=False, indent=2)
    except OSError:
        pass


def load_teacher_notif_history():
    remote = supabase_kv_get("teacher_notif_history")
    if isinstance(remote, list):
        return remote
    return []


def append_teacher_notif_history(title, body, kind="reminder"):
    items = load_teacher_notif_history()
    items.insert(0, {
        "id": secrets.token_hex(8),
        "kind": kind,
        "title": title,
        "body": body,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })
    supabase_kv_set("teacher_notif_history", items[:100])


def send_push_to_all_teachers(title, body, tag="teacher-att-reminder", record_history=True):
    if not (webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY):
        return {"sent": 0, "failed": 0, "total_devices": 0, "errors": ["VAPID keys not configured on server."]}
    subs = load_teacher_push_subscriptions()
    if not subs:
        return {"sent": 0, "failed": 0, "total_devices": 0, "errors": []}
    sent = 0
    failed = 0
    dead_endpoints = set()
    errors = []
    results = []
    payload = json.dumps({"title": title, "body": body, "url": "/teacher", "tag": tag})
    for entry in subs:
        sub_info = entry.get("subscription")
        if not sub_info:
            failed += 1
            results.append({"endpoint_ref": "unknown", "status": "invalid", "error": "Subscription data is missing."})
            continue
        outcome, ep, err = _deliver_single_push(sub_info, payload)
        results.append({"endpoint_ref": _push_endpoint_ref(ep), "status": outcome, "error": err})
        if outcome == "sent":
            sent += 1
        elif outcome == "expired":
            failed += 1
            dead_endpoints.add(ep)
            if err:
                errors.append(err)
        else:
            failed += 1
            if err:
                errors.append(err)
    if dead_endpoints:
        cleaned = [s for s in subs if (s.get("subscription") or {}).get("endpoint") not in dead_endpoints]
        save_teacher_push_subscriptions(cleaned)
    if record_history and sent > 0:
        append_teacher_notif_history(title, body, kind="reminder")
    return {"sent": sent, "failed": failed, "total_devices": len(subs), "errors": errors[:5], "results": results}


def run_teacher_attendance_reminder(now_pkt=None):
    """Send 1 daily attendance reminder push to all subscribed teachers at the configured PKT time."""
    now_pkt = now_pkt or datetime.now(PKT_TZ)
    cfg = load_teacher_reminder_settings()
    if not cfg.get("enabled", True):
        return {"skipped": "disabled", "sent": 0}

    today_iso = now_pkt.date().isoformat()
    # Skip regular Sundays unless a Custom Sunday class is scheduled
    if now_pkt.weekday() == 6:
        try:
            sun_dates = {rec.get("date") for rec in load_sunday_schedule()}
            if today_iso not in sun_dates:
                return {"skipped": "sunday", "sent": 0}
        except Exception:
            return {"skipped": "sunday", "sent": 0}

    now_hhmm = now_pkt.strftime("%H:%M")
    log_data = load_teacher_reminder_log()
    sent_keys = log_data.get("sent_keys") if isinstance(log_data.get("sent_keys"), dict) else {}
    subs = load_teacher_push_subscriptions()
    if not subs:
        return {"skipped": "no_subscriptions", "sent": 0}

    reminders = cfg.get("reminders") or _normalize_teacher_reminders(None, fallback_time=cfg.get("time", "16:35"))
    total_sent = 0
    for rem in reminders:
        if not rem.get("enabled", True):
            continue
        rem_id = rem.get("id") or "tr-default"
        if now_hhmm < (rem.get("time") or "16:35"):
            continue
        run_key = f"{today_iso}:{rem_id}"
        if sent_keys.get(run_key) or (rem_id == "tr-default" and log_data.get("last_sent_date") == today_iso):
            continue
        res = send_push_to_all_teachers(
            title=f"PEMS Academy — {rem.get('label') or 'Attendance Reminder'}",
            body=rem.get("message") or "Assalam-o-Alaikum, please take today's hall attendance now!",
            tag=f"teacher-rem-{rem_id}-{today_iso}",
        )
        if res.get("sent", 0) > 0:
            total_sent += res.get("sent", 0)
            sent_keys[run_key] = now_pkt.isoformat()
            if rem_id == "tr-default":
                log_data["last_sent_date"] = today_iso

    if total_sent > 0:
        # Keep only last 30 sent keys
        log_data["sent_keys"] = dict(list(sent_keys.items())[-30:])
        save_teacher_reminder_log(log_data)
    return {"date": today_iso, "sent": total_sent}


@app.route("/api/teacher/edit-names", methods=["PATCH"])
def teacher_edit_names():
    """Allow teachers to edit ONLY student name and family guardian_name (never fees, phones, passwords, or other fields)."""
    data = request.json or {}
    student_id = (data.get("student_id") or "").strip()
    family_id = (data.get("family_id") or "").strip()
    student_name = (data.get("student_name") or "").strip()
    guardian_name = (data.get("guardian_name") or "").strip()

    if not student_id and not family_id:
        return jsonify({"error": "student_id or family_id is required."}), 400
    if student_id and not student_name:
        return jsonify({"error": "Student name cannot be empty."}), 400
    if family_id and "guardian_name" in data and not guardian_name:
        return jsonify({"error": "Family name cannot be empty."}), 400

    headers = get_headers()
    if session.get("role") == "teacher":
        if not student_id:
            return jsonify({"error": "A student in your assigned halls is required to edit names."}), 403
        student_response = _sb_get(
            f"{SUPABASE_URL}/rest/v1/students",
            headers=headers,
            params={"id": f"eq.{student_id}", "select": "id,family_id,hall_name"},
        )
        if not student_response.ok or not student_response.json():
            return jsonify({"error": "Student not found or access denied."}), 403
        student = student_response.json()[0]
        if family_id and str(student.get("family_id") or "") != family_id:
            return jsonify({"error": "You can only edit the family linked to this student."}), 403
        if not teacher_can_access_student(None, student_id, student):
            return jsonify({"error": "You can only edit names for students in your assigned halls."}), 403

    updated = {}
    if student_id and student_name:
        r_st = _sb_patch(
            f"{SUPABASE_URL}/rest/v1/students",
            headers=headers,
            params={"id": f"eq.{student_id}"},
            json={"name": student_name},
            timeout=15,
        )
        if not r_st.ok:
            return jsonify({"error": "Could not update student name."}), r_st.status_code
        updated["student_name"] = student_name

    if family_id and guardian_name:
        r_fam = _sb_patch(
            f"{SUPABASE_URL}/rest/v1/families",
            headers=headers,
            params={"id": f"eq.{family_id}"},
            json={"guardian_name": guardian_name},
            timeout=15,
        )
        if not r_fam.ok:
            return jsonify({"error": "Could not update family name."}), r_fam.status_code
        updated["guardian_name"] = guardian_name

    return jsonify({"success": True, **updated})


@app.route("/api/teacher/notifications")
def teacher_notifications():
    """Return recent teacher attendance reminders + academy announcements for the Teacher Portal bell inbox."""
    results = []
    for item in load_teacher_notif_history()[:40]:
        results.append({
            "id": item.get("id") or secrets.token_hex(4),
            "kind": item.get("kind") or "reminder",
            "title": item.get("title") or "Attendance Reminder",
            "body": item.get("body") or "",
            "created_at": item.get("created_at") or "",
        })
    try:
        r_ann = _sb_get(
            f"{SUPABASE_URL}/rest/v1/announcements?target_class=neq.{SYS_STORE_CLASS}&order=created_at.desc&limit=20",
            headers=get_headers(),
            timeout=10,
        )
        if r_ann.ok:
            for a in r_ann.json():
                if a.get("target_class") == SYS_STORE_CLASS:
                    continue
                target = a.get("target_class") or "ALL"
                results.append({
                    "id": f"ann-{a.get('id', '')}",
                    "kind": "announcement",
                    "title": f"{a.get('title', 'Announcement')}" + ("" if target == "ALL" else f" ({target})"),
                    "body": a.get("message") or "",
                    "created_at": a.get("created_at") or "",
                })
    except Exception:
        pass
    results.sort(key=lambda x: str(x.get("created_at") or ""), reverse=True)
    return jsonify({"notifications": results[:40]})


@app.route("/api/teacher/push/status", methods=["POST"])
def teacher_push_status():
    """Verify whether this teacher device endpoint is saved in Supabase."""
    data = request.json or {}
    endpoint = (data.get("endpoint") or "").strip()
    enabled = bool(webpush and VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY)
    if not endpoint:
        return jsonify({"subscribed": False, "enabled": enabled, "public_key": VAPID_PUBLIC_KEY})
    subs = load_teacher_push_subscriptions()
    is_saved = any(
        (s.get("subscription") or {}).get("endpoint") == endpoint and _teacher_subscription_owned(s)
        for s in subs
    )
    return jsonify({"subscribed": is_saved, "enabled": enabled, "public_key": VAPID_PUBLIC_KEY})


@app.route("/api/teacher/push/subscribe", methods=["POST"])
def teacher_push_subscribe():
    data = request.json or {}
    subscription, subscription_error = normalize_push_subscription(data.get("subscription"))
    if subscription_error:
        return jsonify({"error": subscription_error}), 400
    teacher_name = session.get("teacher_name") or "Teacher"
    teacher_id = session.get("teacher_id")
    subs = load_teacher_push_subscriptions()
    endpoint = subscription["endpoint"]
    existing = next((entry for entry in subs if (entry.get("subscription") or {}).get("endpoint") == endpoint), None)
    if existing and not _teacher_subscription_owned(existing):
        return jsonify({"error": "This device subscription belongs to another teacher."}), 403
    subs = [s for s in subs if (s.get("subscription") or {}).get("endpoint") != endpoint]
    subs.append({
        "teacher_id": teacher_id,
        "teacher_name": teacher_name,
        "subscription": subscription,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })
    save_teacher_push_subscriptions(subs)
    return jsonify({"success": True, "count": len(subs)}), 201


@app.route("/api/teacher/push/unsubscribe", methods=["POST"])
def teacher_push_unsubscribe():
    data = request.json or {}
    endpoint = (data.get("endpoint") or "").strip()
    if not endpoint:
        return jsonify({"error": "endpoint is required."}), 400
    subs = load_teacher_push_subscriptions()
    matching = [entry for entry in subs if (entry.get("subscription") or {}).get("endpoint") == endpoint]
    if not matching or not any(_teacher_subscription_owned(entry) for entry in matching):
        return jsonify({"error": "Device subscription does not belong to this teacher."}), 403
    subs = [s for s in subs if (s.get("subscription") or {}).get("endpoint") != endpoint]
    save_teacher_push_subscriptions(subs)
    return jsonify({"success": True})


@app.route("/api/teacher-reminder-settings", methods=["GET", "POST"])
def handle_teacher_reminder_settings():
    if request.method == "POST":
        data = request.json or {}
        if isinstance(data.get("reminders"), list) and data.get("reminders"):
            for item in data["reminders"]:
                t_val = str((item or {}).get("time") or "").strip()
                if not re.match(r"^\d{2}:\d{2}$", t_val):
                    return jsonify({"error": "Each reminder time must be in HH:MM format."}), 400
                hh, mm = map(int, t_val.split(":"))
                if hh > 23 or mm > 59:
                    return jsonify({"error": "Enter a valid 24-hour time."}), 400
            saved = save_teacher_reminder_settings({
                "enabled": bool(data.get("enabled", True)),
                "reminders": data["reminders"],
            })
            return jsonify(saved)

        t_val = str(data.get("time") or "16:35").strip()
        if not re.match(r"^\d{2}:\d{2}$", t_val):
            return jsonify({"error": "Time must be in HH:MM format (e.g. 16:35)."}), 400
        hh, mm = map(int, t_val.split(":"))
        if hh > 23 or mm > 59:
            return jsonify({"error": "Enter a valid 24-hour time."}), 400
        saved = save_teacher_reminder_settings({"enabled": bool(data.get("enabled", True)), "time": t_val})
        return jsonify(saved)

    cfg = load_teacher_reminder_settings()
    subs = load_teacher_push_subscriptions()
    teachers = sorted({s.get("teacher_name") or "Teacher" for s in subs})
    return jsonify({**cfg, "subscribed_devices": len(subs), "subscribed_teachers": teachers})


@app.route("/api/teacher-reminder/send-now", methods=["POST"])
def send_teacher_reminder_now():
    data = request.json or {}
    label = (data.get("label") or "Attendance Reminder").strip()
    body = (data.get("message") or "Assalam-o-Alaikum, please take today's hall attendance now!").strip()
    res = send_push_to_all_teachers(
        title=f"PEMS Academy — {label}",
        body=body,
        tag=f"teacher-att-manual-{int(time.time())}",
    )
    return jsonify(res)


_last_health_reminder_ts = 0.0
_last_health_fee_ts = 0.0
_health_reminder_lock = threading.Lock()


def _run_scheduled_reminders_async():
    global _last_health_reminder_ts, _last_health_fee_ts
    if app.config.get("TESTING"):
        return
    now_ts = time.time()
    run_teacher = False
    run_fee = False
    with _health_reminder_lock:
        if now_ts - _last_health_reminder_ts >= 60:
            _last_health_reminder_ts = now_ts
            run_teacher = True
        if now_ts - _last_health_fee_ts >= 1800:
            _last_health_fee_ts = now_ts
            run_fee = True
    if not (run_teacher or run_fee):
        return

    def _task():
        if run_teacher:
            try:
                run_teacher_attendance_reminder()
            except Exception:
                logging.exception("Health-triggered teacher reminder failed")
        if run_fee:
            try:
                run_due_date_auto_reminders()
            except Exception:
                logging.exception("Health-triggered fee reminder failed")

    threading.Thread(target=_task, daemon=True).start()


@app.route("/health")
def health_check():
    _run_scheduled_reminders_async()
    return jsonify({"status": "ok"})


_reminder_worker_started = False
_reminder_lock_file = None


def _acquire_single_worker_lock():
    """Ensure only ONE Gunicorn worker runs background reminder loops (prevents duplicate notifications)."""
    global _reminder_lock_file
    try:
        import fcntl  # Linux / Render
        lock_path = "/tmp/pems_reminder_worker.lock"
        f = open(lock_path, "w")
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        _reminder_lock_file = f
        return True
    except ImportError:
        # Windows local dev runs single process
        return True
    except OSError:
        return False


def _start_auto_reminder_worker():
    global _reminder_worker_started
    if _reminder_worker_started:
        return
    if not _acquire_single_worker_lock():
        return
    _reminder_worker_started = True

    def _loop():
        time.sleep(15)
        last_fee_check = 0.0
        while True:
            try:
                run_teacher_attendance_reminder()
            except Exception:
                logging.exception("Teacher attendance reminder worker failed")
            now_ts = time.time()
            if now_ts - last_fee_check >= 3600:
                last_fee_check = now_ts
                try:
                    run_due_date_auto_reminders()
                except Exception:
                    logging.exception("Auto fee reminder worker failed")
            time.sleep(60)  # check every minute for teacher reminder time; fee reminders run hourly

    t = threading.Thread(target=_loop, daemon=True)
    t.start()


# Start background reminder worker under gunicorn/production servers too
if os.environ.get("RENDER") or "gunicorn" in os.environ.get("SERVER_SOFTWARE", "").lower():
    _start_auto_reminder_worker()



# ----------------- SUBJECT FEE PLAN + TEST SESSIONS / TEST FEES -----------------
# All data lives in the KV store (no schema migration needed). Existing fees are
# never touched: a student only follows the plan after the admin switches them.
import fee_plan

FEE_STORE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fee_plan_store.json")
_fee_store_lock = threading.RLock()


def _fee_store_get(key, default):
    remote = supabase_kv_get(key)
    if remote is not None:
        return deepcopy(remote)
    try:
        with open(FEE_STORE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict) and key in data:
            return data[key]
    except (OSError, ValueError):
        pass
    return default


def _fee_store_set(key, value):
    if has_request_context() and key in (getattr(g, "kv_read_failures", None) or ()):
        logging.warning("Refused to save %s: reading it from Supabase failed in this request", key)
        abort(503, description="Could not load the saved pricing or test data. Nothing was changed; please try again.")
    with _fee_store_lock:
        if _supabase_kv_enabled():
            if not supabase_kv_set(key, value):
                abort(503, description="Could not save pricing or test data.")
            return
        temporary = FEE_STORE_FILE + ".tmp"
        try:
            try:
                with open(FEE_STORE_FILE, encoding="utf-8") as fh:
                    data = json.load(fh)
            except FileNotFoundError:
                data = {}
            data[key] = value
            with open(temporary, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
            os.replace(temporary, FEE_STORE_FILE)
        except (OSError, ValueError, TypeError):
            logging.exception("Could not save local pricing or test data")
            abort(503, description="Could not save pricing or test data.")


def _lock_test_updates(handler):
    @wraps(handler)
    def locked(*args, **kwargs):
        if request.method == "GET":
            return handler(*args, **kwargs)
        with _fee_store_lock:
            return handler(*args, **kwargs)
    return locked


def load_fee_plan_versions():
    versions = _fee_store_get("fee_plan_versions", None)
    if isinstance(versions, list) and versions:
        return versions
    plan = _fee_store_get("fee_plan", None)
    if not isinstance(plan, dict) or not isinstance(plan.get("classes"), dict):
        plan = fee_plan.default_plan()
    return [{"effective_from": "0001-01", "plan": plan}]


def load_fee_plan(month=None):
    month = month or fee_plan.month_key(pkt_today())
    return next(
        version["plan"] for version in reversed(load_fee_plan_versions())
        if version["effective_from"] <= month
    )


def load_test_prices():
    prices = _fee_store_get("test_price_lists", None)
    if not isinstance(prices, list) or not prices:
        prices = fee_plan.default_test_prices()
    return prices


def load_student_pricing():
    data = _fee_store_get("student_pricing", {})
    return data if isinstance(data, dict) else {}


def load_test_sessions():
    data = _fee_store_get("test_sessions", [])
    return data if isinstance(data, list) else []


def load_test_fees():
    data = _fee_store_get("test_fees", [])
    return data if isinstance(data, list) else []


def _parse_iso_date(value, field, required=True):
    text = str(value or "").strip()
    if not text:
        if required:
            raise ValueError(f"{field} is required.")
        return None
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise ValueError(f"{field} must be a date (YYYY-MM-DD).")


def _parse_month_key(value, field="Billing month"):
    text = str(value or "").strip()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", text):
        raise ValueError(f"{field} must look like 2027-01.")
    return text


@app.route("/api/fee-plan/settings", methods=["GET", "POST"])
def fee_plan_settings():
    next_month = fee_plan.next_month_key(pkt_today())
    if request.method == "POST":
        data, json_err = require_json_object()
        if json_err:
            return json_err
        try:
            plan = fee_plan.clean_plan(data["plan"]) if "plan" in data else None
            prices = fee_plan.clean_test_prices(data["test_prices"]) if "test_prices" in data else None
            if plan is not None:
                effective = _parse_month_key(data.get("effective_from") or next_month)
                if effective < next_month:
                    raise ValueError("Monthly price changes must start next month or later.")
        except ValueError as err:
            return jsonify({"error": str(err)}), 400
        with _fee_store_lock:
            if prices is not None:
                today = pkt_today().isoformat()
                historical = [entry for entry in load_test_prices() if entry["effective_from"] <= today]
                if [entry for entry in prices if entry["effective_from"] <= today] != historical:
                    return jsonify({"error": "Keep active test prices and add a list with a future start date."}), 400
            if plan is not None:
                versions = [v for v in load_fee_plan_versions() if v["effective_from"] != effective]
                versions.append({"effective_from": effective, "plan": plan})
                _fee_store_set("fee_plan_versions", sorted(versions, key=lambda v: v["effective_from"]))
            if prices is not None:
                _fee_store_set("test_price_lists", prices)
    return jsonify({
        "plan": load_fee_plan(),
        "scheduled_plans": [v for v in load_fee_plan_versions() if v["effective_from"] >= next_month],
        "next_month": next_month,
        "today": pkt_today().isoformat(),
        "test_prices": load_test_prices(),
        "classes": load_classes(),
    })


@app.route("/api/fee-plan/preview", methods=["POST"])
def fee_plan_preview():
    data, json_err = require_json_object()
    if json_err:
        return json_err
    class_level = str(data.get("class_level") or "").strip()
    subjects = data.get("subjects") if isinstance(data.get("subjects"), list) else []
    return jsonify(fee_plan.compute_monthly_fee(load_fee_plan(), class_level, subjects))


def _fetch_student_with_family(student_id):
    resp = _sb_get(
        f"{SUPABASE_URL}/rest/v1/students",
        headers=get_headers(),
        params={"id": f"eq.{student_id}", "select": "id,name,class_level,family_id,custom_monthly_fee,is_active,subjects_mode,selected_subjects"},
    )
    if not resp.ok or not resp.json():
        return None
    return resp.json()[0]


def _student_tuition_paid(summary, student_id):
    return summary["status"] == "PAID" or (
        summary.get("billing_mode") == "STUDENT" and
        any(row["student_id"] == student_id and row["status"] == "PAID"
            for row in summary.get("student_payments", []))
    )


def _approved_subject_changes(requests, family_id, month):
    approved = sorted((row for row in requests.values() if row.get("status") == "APPROVED"
                       and row["family_id"] == family_id and row["kind"] == "SUBJECTS"
                       and row["month"] <= month and row.get("until", "9999-12") >= month),
                      key=lambda row: row["month"])
    return {row["student_id"]: row for row in approved}


def _family_with_approved_tuition(family, month_year, requests=None):
    if requests is None:
        requests = _fee_store_get("parent_enrollment_requests", {})
    if not requests:
        return family
    month = datetime.strptime(month_year, "%B %Y").strftime("%Y-%m")
    approved = _approved_subject_changes(requests, family.get("id"), month)
    if not approved:
        return family
    students = family.get("students", [])
    active = [student for student in students if student.get("is_active", True)]
    base = float(family.get("custom_monthly_fee") or 0)
    def student_with_fee(student):
        change = approved.get(student["id"])
        if not change or not student.get("is_active", True):
            return student
        return {**student, "custom_monthly_fee": change["monthly_fee"]}
    adjusted = [student_with_fee(student) for student in students]
    if all(before is after for before, after in zip(students, adjusted)):
        return family
    overrides = [approved[student["id"]] for student in active
                 if student["id"] in approved and "family_monthly_fee" in approved[student["id"]]]
    if overrides:
        latest = max(overrides, key=lambda row: (row["month"], row["approved_at"]))
        return {**family, "students": adjusted, "custom_monthly_fee": latest["family_monthly_fee"],
                "approved_shared_tuition": True}
    original_total = sum(float(student.get("custom_monthly_fee") or 0) for student in active)
    new_total = sum(float(student.get("custom_monthly_fee") or 0) for student in adjusted if student.get("is_active", True))
    return {**family, "students": adjusted,
            "custom_monthly_fee": new_total if len(active) == 1 else round(base + new_total - original_total, 2)}


def _parent_enrollment_options():
    options = _fee_store_get("parent_enrollment_options", {})
    return {key: options.get(key) is True for key in ("subject_changes", "test_applications", "show_packages")}


def _next_month_student_subjects(student, plan):
    selected = student.get("selected_subjects") if student.get("subjects_mode") == "SPECIFIC" else None
    return selected if selected is not None else fee_plan.offered_subjects(plan, student.get("class_level"))


@app.route("/api/fee-plan/parent-options", methods=["GET", "PUT"])
def parent_enrollment_settings():
    if request.method == "PUT":
        data, error = require_json_object()
        if error:
            return error
        current = _parent_enrollment_options()
        if any(key in data and not isinstance(data[key], bool) for key in current) or not any(key in data for key in current):
            return jsonify({"error": "Send the parent option settings as on/off values."}), 400
        _fee_store_set("parent_enrollment_options", {key: data.get(key, current[key]) for key in current})
    return jsonify({"options": _parent_enrollment_options(),
                    "requests": [row for row in _fee_store_get("parent_enrollment_requests", {}).values()
                             if not row.get("removal")]})


@app.route("/api/fee-plan/parent-options/approve", methods=["POST"])
@_lock_test_updates
def approve_subject_request():
    data, error = require_json_object()
    if error:
        return error
    month = fee_plan.next_month_key(pkt_today())
    student_id = data.get("student_id")
    if not isinstance(student_id, str) or data.get("month") != month:
        return jsonify({"error": "Approve a request for next month only."}), 400
    key = f"{student_id}:{month}"
    requests = _fee_store_get("parent_enrollment_requests", {})
    record = requests.get(key)
    if not record or record["kind"] != "SUBJECTS":
        return jsonify({"error": "Subject request not found."}), 404
    if record.get("status") == "APPROVED":
        return jsonify({"request": record})
    student = _fetch_student_with_family(student_id)
    if (not student or student.get("is_active") is False or student.get("family_id") != record["family_id"]
            or student.get("class_level") != record["class_level"] or student["class_level"] not in ("Class 9", "Class 10")):
        return jsonify({"error": "Student enrollment changed. Check the request before approving."}), 409
    family_id = record["family_id"]
    if load_student_pricing().get(student_id, {}).get("type") == "TEST_ONLY":
        return jsonify({"error": "This student is enrolled for tests only."}), 409
    with _fee_invoice_save_lock:
        summary, _, error, status = _family_fee_summary_for_month(family_id, pkt_today().strftime("%B %Y"))
        if error:
            return jsonify({"error": error}), status
        if not _student_tuition_paid(summary, student_id):
            return jsonify({"error": "Current tuition must be paid before approving."}), 409
        family, error, status = _load_monthly_billing_family(family_id)
        if error:
            return jsonify({"error": error}), status
        active = [row for row in family.get("students", []) if row.get("is_active", True)]
        shared = len(active) > 1 and (not float(student.get("custom_monthly_fee") or 0)
                  or abs(sum(float(row.get("custom_monthly_fee") or 0) for row in active)
                         - float(family.get("custom_monthly_fee") or 0)) >= 0.01)
        family_amount = None
        if shared:
            if data.get("family_monthly_fee") in (None, ""):
                return jsonify({"error": "Enter the agreed total tuition for this family next month.",
                                "needs_family_total": True}), 409
            try:
                family_amount = parse_money(data["family_monthly_fee"])
            except ValueError as err:
                return jsonify({"error": str(err)}), 400
        next_summary, next_invoice, error, status = _family_fee_summary_for_month(
            family_id, datetime.strptime(month, "%Y-%m").strftime("%B %Y"))
        if error:
            return jsonify({"error": error}), status
        if next_invoice or any(row.get("invoice_id") for row in next_summary.get("student_payments", [])):
            return jsonify({"error": "Next month already has an invoice. Review it before changing tuition."}), 409
        quote = fee_plan.compute_monthly_fee(load_fee_plan(month), student["class_level"], record["subjects"])
        if not quote["ok"]:
            return jsonify({"error": quote["error"]}), 400
        record.update(status="APPROVED", monthly_fee=parse_money(quote["fee"]), approved_at=pkt_now().isoformat())
        if family_amount is not None:
            record["family_monthly_fee"] = family_amount
        _fee_store_set("parent_enrollment_requests", requests)
    return jsonify({"request": record})


@app.route("/api/parent/enrollment-request/<student_id>", methods=["GET", "PUT", "DELETE"])
def parent_enrollment_request(student_id):
    family_id, error = _require_parent_family_id()
    if error:
        return error
    if not family_id:
        return jsonify({"error": "Parent login required."}), 401
    student = _fetch_student_with_family(student_id)
    if (not student or student.get("family_id") != family_id or student.get("is_active") is False
            or student.get("class_level") not in PACKAGE_CLASSES):
        return jsonify({"error": "Student not found."}), 404
    options = _parent_enrollment_options()
    month = fee_plan.next_month_key(pkt_today())
    plan = load_fee_plan(month)
    key = f"{student_id}:{month}"
    test_only = load_student_pricing().get(student_id, {}).get("type") == "TEST_ONLY"
    tuition_ready = False
    if options["subject_changes"] and not test_only:
        summary, _, error, _ = _family_fee_summary_for_month(family_id, pkt_today().strftime("%B %Y"))
        tuition_ready = not error and _student_tuition_paid(summary, student_id)
    options["subject_changes"] = options["subject_changes"] and tuition_ready
    response_request = None
    sessions = [row for row in load_test_sessions() if student["class_level"] in row["classes"]
                and _session_open_to_parents(row, options)]
    known_subjects = _student_known_subjects(student, plan)
    allowed = {"SUBJECTS": options["subject_changes"], "TEST_WITH_TUITION": bool(sessions),
               "TEST_ONLY": bool(sessions)}
    if request.method == "DELETE":
        # A parent may withdraw a test package request while the academy has not reviewed it yet.
        session_id = str(request.args.get("session_id") or "")
        cancel_key = f"{student_id}:test:{session_id}"
        with _fee_store_lock:
            requests = _fee_store_get("parent_enrollment_requests", {})
            record = requests.get(cancel_key)
            if not session_id or not record:
                return jsonify({"error": "Request not found."}), 404
            if record.get("status") in ("APPROVED", "DECLINED"):
                return jsonify({"error": "The academy has already reviewed this request."}), 409
            requests.pop(cancel_key)
            _fee_store_set("parent_enrollment_requests", requests)
        return jsonify({"success": True, "package_requests": _student_package_requests(student_id, requests)})
    if request.method == "PUT":
        data, error = require_json_object()
        if error:
            return error
        kind = data.get("kind")
        if not isinstance(kind, str) or not allowed.get(kind):
            return jsonify({"error": "This option is currently closed."}), 403
        test = None
        if kind != "SUBJECTS":
            test = next((row for row in sessions if row["id"] == data.get("session_id")), None)
            if not test:
                return jsonify({"error": "Choose an available test session."}), 400
            key = f"{student_id}:test:{test['id']}"
        package_choice = None
        if kind != "SUBJECTS" and test.get("packages"):
            package_choice = data.get("package")
            visible = _public_packages(test, known_subjects, plan["choice_groups"], student["class_level"])
            bundles = {b["id"]: b for b in visible.get("bundles", [])}
            if package_choice in ("TUITION_TEST", "TEST_ONLY") and visible.get(
                    "tuition_test_price" if package_choice == "TUITION_TEST" else "test_only_price") is None:
                return jsonify({"error": "That package is not offered for this test."}), 400
            if package_choice == "TUITION_TEST":
                kind = "TEST_WITH_TUITION"
            elif package_choice == "TEST_ONLY":
                kind = "TEST_ONLY"
            elif package_choice in bundles:
                kind = "TEST_ONLY"
            else:
                return jsonify({"error": "Choose a package."}), 400
            if kind == "TEST_WITH_TUITION" and load_student_pricing().get(student_id, {}).get("type") == "TEST_ONLY":
                return jsonify({"error": "Ask the academy to move this student to tuition first."}), 409
        if kind == "SUBJECTS" and student["class_level"] not in ("Class 9", "Class 10"):
            return jsonify({"error": "This option is currently closed."}), 403
        try:
            if package_choice:
                chosen = (bundles[package_choice]["subjects"] if package_choice in bundles else test["subjects"])
                subjects = _subjects_for_student(chosen, known_subjects, plan["choice_groups"], student["class_level"])
                picked = data.get("subjects")
                if test["packages"].get("allow_pick") and isinstance(picked, list) and picked:
                    if any(not isinstance(item, str) or item not in chosen for item in picked):
                        raise ValueError("Choose subjects from this package.")
                    subjects = [item for item in subjects if item in picked]
            else:
                subjects = (fee_plan.validate_subjects(plan, student["class_level"], data.get("subjects"))
                            if kind == "SUBJECTS"
                            else _validate_test_subjects(student["class_level"], data.get("subjects"), plan,
                                                         set(test["subjects"]) & set(_offered_test_subjects(student["class_level"]))))
            if not subjects:
                raise ValueError("Choose at least one subject.")
        except ValueError as err:
            return jsonify({"error": str(err)}), 400
        record = {"student_id": student_id, "student_name": student["name"], "class_level": student["class_level"],
                  "kind": kind, "subjects": subjects, "month": month, "family_id": family_id}
        if test:
            record.update(session_id=test["id"], session_title=test["title"], month=test["date"][:7])
            if package_choice:
                record["package_label"] = ("Tuition + Test" if package_choice == "TUITION_TEST" else "Test only"
                                           if package_choice == "TEST_ONLY" else bundles[package_choice]["name"])
                record["package"] = package_choice
                if package_choice in bundles:
                    record["bundle_id"] = package_choice
                picked_fee = _picked_package_fee(test, package_choice, subjects, student["class_level"])
                if picked_fee is not None:
                    record["picked_fee"] = picked_fee
        record["sent_at"] = pkt_now().isoformat()
        with _fee_store_lock:
            requests = _fee_store_get("parent_enrollment_requests", {})
            if requests.get(key, {}).get("status") in ("APPROVED", "DECLINED"):
                return jsonify({"error": "This request has already been reviewed."}), 409
            earlier = requests.get(key) or {}
            _fee_store_set("parent_enrollment_requests", {**requests, key: record})
        same = earlier and all(earlier.get(k) == record.get(k) for k in ("kind", "package", "bundle_id", "subjects"))
        if not same:      # one alert per new or changed request, never for a repeat of the same one
            if kind == "SUBJECTS":
                what = f"{student['name']} ({student['class_level']}) asked to change next month's subjects to {', '.join(subjects)}."
                alert_title = "New subject change request"
            else:
                what = (f"{student['name']} ({student['class_level']}) asked for {record.get('package_label') or 'a test fee'}"
                        f" for {record.get('session_title', 'a test')}" + (f": {', '.join(subjects)}" if record.get("picked_fee") is not None else "") + ".")
                alert_title = "New test package request"
            _notify_admins_async(family_id, alert_title, what, tag=f"admin-req-{key}")
        response_request = record
    requests = _fee_store_get("parent_enrollment_requests", {})
    return jsonify({
        "month": month, "options": options, "choice_groups": plan["choice_groups"],
        "tuition_subjects": fee_plan.offered_subjects(plan, student["class_level"]),
        "test_subjects": _offered_test_subjects(student["class_level"]) if options["test_applications"] else [],
        "sessions": [{**{k: row[k] for k in ("id", "title", "date")},
                      "subjects": _subjects_for_class(row["subjects"], student["class_level"]),
                      "packages": _public_packages(row, known_subjects, plan["choice_groups"], student["class_level"]) or None,
                      "allow_pick": bool((row.get("packages") or {}).get("allow_pick")),
                      "splits": ({key: value["lines"] for key, value in (_session_package_breakdowns(row, student["class_level"]) or {}).items()}
                                 if (row.get("packages") or {}).get("allow_pick") else None)}
                     for row in sessions],
        "current": _next_month_student_subjects(student, plan),
        "request": response_request or requests.get(key),
        "test_requests": {row["id"]: requests[f"{student_id}:test:{row['id']}"]
                          for row in sessions if f"{student_id}:test:{row['id']}" in requests},
        "package_requests": _student_package_requests(student_id, requests),
    })


def _student_package_requests(student_id, requests=None):
    """Test package requests a parent sent for one student, newest first, for the Packages tab.
    Requests for tests that already took place are left out."""
    if requests is None:
        requests = _fee_store_get("parent_enrollment_requests", {})
    sessions = {row["id"]: row for row in load_test_sessions()}
    today = pkt_today().isoformat()
    out = []
    for key, row in requests.items():
        if not key.startswith(f"{student_id}:test:") or row.get("removal"):
            continue
        session = sessions.get(row.get("session_id"))
        if not session or session.get("date", "") < today:
            continue
        out.append({**{k: row.get(k) for k in ("session_id", "session_title", "package", "package_label", "kind",
                                               "subjects", "status", "test_fee", "fee_billing_month", "fee_due_date",
                                               "sent_at", "reviewed_at", "decline_note", "picked_fee")},
                    "status": row.get("status") or "PENDING", "test_date": session.get("date"),
                    "test_time": session.get("time")})
    return sorted(out, key=lambda row: row.get("sent_at") or "", reverse=True)


@app.route("/api/fee-plan/student/<student_id>", methods=["GET", "PUT"])
def fee_plan_student(student_id):
    return _test_subject_preferences(student_id)


@app.route("/api/parent/test-subjects/<student_id>", methods=["GET", "PUT"])
def parent_test_subjects(student_id):
    family_id, error = _require_parent_family_id()
    if error:
        return error
    if not family_id:
        return jsonify({"error": "Parent login required."}), 401
    return _test_subject_preferences(student_id, family_id)


def _test_subject_preferences(student_id, family_id=None):
    student = _fetch_student_with_family(student_id)
    if (not student or student.get("is_active") is False
            or (family_id is not None and student.get("family_id") != family_id)):
        return jsonify({"error": "Active student not found."}), 404
    class_level = student["class_level"]
    offered = _offered_test_subjects(class_level)
    if request.method == "PUT":
        data, json_err = require_json_object()
        if json_err:
            return json_err
        subjects = data.get("test_subjects")
        if not isinstance(subjects, list) or any(not isinstance(s, str) for s in subjects):
            return jsonify({"error": "Choose test subjects from the list."}), 400
        try:
            subjects = _validate_test_subjects(class_level, subjects, load_fee_plan(), offered)
        except ValueError as err:
            return jsonify({"error": str(err)}), 400
        with _fee_store_lock:
            preferences = _fee_store_get("test_subject_preferences", {})
            _fee_store_set("test_subject_preferences", {**preferences, student_id: subjects})
    pricing = None
    if family_id is not None:
        student_type = load_student_pricing().get(student_id, {}).get("type")
        audience = "walkin" if student_type == "TEST_ONLY" else "member"
        price_list = fee_plan.pick_test_price_list(load_test_prices(), pkt_today())
        if price_list:
            pricing = fee_plan.price_block(price_list, student.get("class_level"), audience)
    return jsonify({
        "student": {k: student.get(k) for k in ("id", "name", "class_level")},
        "test_subjects": _fee_store_get("test_subject_preferences", {}).get(student_id, []),
        "offered": offered,
        "pricing": pricing,
        "choice_groups": load_fee_plan()["choice_groups"],
    })


def _validate_test_subjects(class_level, subjects, plan, offered=None):
    if offered is None:
        offered = _offered_test_subjects(class_level)
    selection_plan = {
        "classes": {class_level: {"rates": dict.fromkeys(offered, 0)}},
        "choice_groups": plan["choice_groups"],
    }
    return fee_plan.validate_subjects(selection_plan, class_level, subjects)


def _offered_test_subjects(class_level):
    plan = load_fee_plan()
    cfg = plan["classes"].get(class_level, {})
    religion = cfg.get("religion")
    prices = fee_plan.pick_test_price_list(load_test_prices(), pkt_today()) or {}
    offered = {subject for audience in ("member", "walkin")
               for subject in fee_plan.price_block(prices, class_level, audience).get("rates", {})}
    if religion:
        offered -= {"Islamiat", "Pak Studies"} - {religion}
    return sorted(offered)


# ----- test sessions -----

def _student_subjects_for_tests(student, rec, plan, session_subjects, preference=None):
    if preference:
        base = preference
    elif rec.get("subjects"):
        base = rec["subjects"]
    elif student.get("subjects_mode") == "SPECIFIC":
        base = student.get("selected_subjects")
    else:
        base = fee_plan.offered_subjects(plan, student.get("class_level")) or session_subjects
    blocked = _class_blocked_subjects(student.get("class_level"))
    return [s for s in session_subjects if s in (base or []) and s not in blocked]


def _default_due_date(family, billing_month):
    year, month = (int(part) for part in billing_month.split("-"))
    day = max(1, min(28, int((family or {}).get("custom_due_day") or 10)))
    return date(year, month, day).isoformat()


PACKAGE_CLASSES = ("Class 9", "Class 10", "1st Year", "2nd Year")


def _flag(value, default):
    return value if isinstance(value, bool) else default


def _clean_session_packages(data, subjects, previous=None):
    """Flat per-session prices chosen by the admin (replaces per-subject maths for that session).

    `previous` is the session's stored packages when the admin edits them: bundle ids are kept so
    requests parents already sent still point at the same package."""
    mode = str(data.get("package_mode") or (previous or {}).get("mode") or "").upper()
    if mode in ("", "NONE"):
        return None
    if mode not in ("TOPUP", "PACKAGES"):
        raise ValueError("Choose top-up or packages.")
    previous = previous or {}
    out = {"mode": mode, "tuition_test_price": parse_money(data.get("price_tuition_test"))}
    if mode == "PACKAGES":
        out["test_only_price"] = parse_money(data.get("price_test_only"))
        # Parents see nothing until the admin switches the session on.
        out["show_to_parents"] = _flag(data.get("show_to_parents"), previous.get("show_to_parents") is True)
        out["show_tuition_test"] = _flag(data.get("show_tuition_test"), previous.get("show_tuition_test", True))
        out["show_test_only"] = _flag(data.get("show_test_only"), previous.get("show_test_only", True))
        old_ids = {b.get("id") for b in previous.get("bundles", [])}
        bundles, used = [], set()
        items = data.get("bundles") if "bundles" in data else previous.get("bundles", [])
        if not isinstance(items, list):
            raise ValueError("Packages must be a list.")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Invalid subject bundle.")
            name = parse_text(item.get("name"), "Bundle name", required=True, max_len=60)
            chosen = list(dict.fromkeys(str(x).strip() for x in (item.get("subjects") or []) if str(x).strip()))
            if not chosen or not set(chosen).issubset(subjects):
                raise ValueError(f"{name}: choose bundle subjects that are in this test session.")
            bundle_id = item.get("id") if item.get("id") in old_ids and item.get("id") not in used else None
            if not bundle_id:
                number = 1
                while f"b{number}" in old_ids or f"b{number}" in used:
                    number += 1
                bundle_id = f"b{number}"
            used.add(bundle_id)
            bundles.append({"id": bundle_id, "name": name, "subjects": chosen,
                            "price": parse_money(item.get("price"), allow_zero=False),
                            "show": _flag(item.get("show"), True)})
        out["bundles"] = bundles
        # Optional: parents may pick some of a package's subjects; the fee then adds up from the
        # package's subject split (automatic, or the admin's own split when it adds up to the price).
        out["allow_pick"] = _flag(data.get("allow_pick"), previous.get("allow_pick") is True)
        splits = data.get("splits") if "splits" in data else previous.get("splits") or {}
        if not isinstance(splits, dict):
            raise ValueError("Subject split must be a list of amounts.")
        prices = {"TUITION_TEST": out["tuition_test_price"], "TEST_ONLY": out["test_only_price"],
                  **{b["id"]: b["price"] for b in bundles}}
        clean_splits = {}
        for key, split in splits.items():
            if key not in prices or not isinstance(split, dict) or not split:
                continue
            amounts = {str(label)[:60]: parse_money(amount) for label, amount in split.items()}
            if abs(sum(amounts.values()) - float(prices[key])) < 0.01:
                clean_splits[key] = amounts
            elif "splits" in data:
                raise ValueError("Each subject split must add up to its package price.")
        out["splits"] = clean_splits
    return out


def _session_open_to_parents(row, options):
    """True when parents may see/apply for this session: upcoming, and switched on by the admin."""
    if row.get("date", "") < pkt_today().isoformat():
        return False
    packages = row.get("packages")
    if not packages:
        return options["test_applications"]
    return (packages.get("mode") == "PACKAGES" and options["show_packages"]
            and packages.get("show_to_parents") is True)


def _student_known_subjects(student, plan=None):
    """The subjects we know this student takes, or None when unknown (all subjects)."""
    preference = _fee_store_get("test_subject_preferences", {}).get(student.get("id"))
    if preference:
        return list(preference)
    rec = load_student_pricing().get(student.get("id")) or {}
    if rec.get("subjects"):
        return list(rec["subjects"])
    if student.get("subjects_mode") == "SPECIFIC" and student.get("selected_subjects"):
        return list(student["selected_subjects"])
    return None


def _class_blocked_subjects(class_level, plan=None):
    """Subjects a class does not study: 9th and 1st Year take Islamiat, 10th and 2nd Year take Pak Studies
    (the class's `religion` in the fee plan). Other classes are not restricted."""
    religion = (((plan or load_fee_plan())["classes"]).get(class_level) or {}).get("religion")
    return {"Islamiat", "Pak Studies"} - {religion} if religion else set()


def _subjects_for_class(subjects, class_level):
    blocked = _class_blocked_subjects(class_level)
    return [s for s in subjects if s not in blocked]


def _check_session_subjects(subjects, classes):
    """Error text when a chosen subject is not studied by any of the session's classes."""
    plan = load_fee_plan()
    for subject in subjects:
        if all(subject in _class_blocked_subjects(c, plan) for c in classes):
            return f"{subject} is not taken by {', '.join(classes)}. Untick it, or add a class that takes it."
    return None


def _unfit_subjects(known, choice_groups):
    """Subjects the student does not take because they picked another one from its choice group
    (e.g. a Computer student does not take Biology)."""
    if not known:
        return set()
    known = set(known)
    out = set()
    for group in choice_groups or []:
        if known.intersection(group):
            out |= set(group) - known
    return out


def _subjects_for_student(subjects, known, choice_groups, class_level=None):
    unfit = _unfit_subjects(known, choice_groups) | _class_blocked_subjects(class_level)
    return [s for s in subjects if s not in unfit]


def _public_packages(row, known=None, choice_groups=None, class_level=None):
    """Packages a parent may pick: only the ones the admin shows, and no bundle for a subject the
    student does not take (Biology-only is hidden from Computer students and the other way round)."""
    packages = row.get("packages")
    if not packages or packages.get("mode") != "PACKAGES":
        return {}
    unfit = _unfit_subjects(known, choice_groups) | _class_blocked_subjects(class_level)
    bundles = []
    for bundle in packages.get("bundles", []):
        subjects = [s for s in bundle["subjects"] if s not in unfit]
        if not bundle.get("show", True) or not subjects:
            continue
        # A bundle whose only choice-group subject the student does not take (e.g. a Biology bundle
        # for a Computer student) is hidden; a Science bundle with "Computer, Biology" keeps the one they take.
        if any(set(bundle["subjects"]) & set(group) and not set(subjects) & set(group) for group in choice_groups or []):
            continue
        bundles.append({"id": bundle["id"], "name": bundle["name"], "subjects": subjects, "price": bundle["price"]})
    return {
        "tuition_test_price": packages.get("tuition_test_price") if packages.get("show_tuition_test", True) else None,
        "test_only_price": packages.get("test_only_price") if packages.get("show_test_only", True) else None,
        "bundles": bundles,
    }


def _package_breakdown(price, subjects, rates, choice_groups, custom=None):
    """Split a flat package price across its subjects in proportion to the test price list.
    Subjects from one choice group (Computer / Biology) count as one slot, as a student takes one."""
    slots, seen = [], set()
    for subject in subjects:
        if subject in seen:
            continue
        group = next((g for g in choice_groups or [] if subject in g), None)
        # Label follows the choice group's own order, so it stays the same whatever order subjects are saved in.
        members = [s for s in group if s in subjects] if group else [subject]
        seen.update(members)
        slots.append((" / ".join(members), float(rates.get(members[0]) or 0)))
    total = sum(rate for _, rate in slots)
    price = float(price or 0)
    if custom and {label for label, _ in slots} == set(custom):
        return {"price": int(price) if price == int(price) else price,
                "list_total": int(total) if total == int(total) else total, "custom": True,
                "lines": [{"subject": label, "list_rate": int(rate) if rate == int(rate) else rate,
                           "share": int(custom[label]) if float(custom[label]) == int(custom[label]) else custom[label]}
                          for label, rate in slots]}
    lines, given = [], 0
    for index, (label, rate) in enumerate(slots):
        if index == len(slots) - 1:
            share = round(price - given)
        else:
            share = round(price * rate / total) if total else round(price / len(slots))
        given += share
        lines.append({"subject": label, "list_rate": int(rate) if rate == int(rate) else rate, "share": int(share)})
    return {"price": int(price) if price == int(price) else price, "list_total": int(total) if total == int(total) else total,
            "lines": lines}


def _session_package_breakdowns(row, class_level=None):
    packages = row.get("packages")
    if not packages or packages.get("mode") != "PACKAGES":
        return None
    # Only the subjects this class studies share the price (a 1st Year split has no Pak Studies).
    # Without a class (admin card), a one-class session uses that class; a mixed session shows all.
    if class_level is None and len(row.get("classes") or []) == 1:
        class_level = row["classes"][0]
    entry = fee_plan.pick_test_price_list(load_test_prices(), date.fromisoformat(row["date"])) or {}
    member = fee_plan.price_block(entry, class_level, "member").get("rates") or {}
    walkin = fee_plan.price_block(entry, class_level, "walkin").get("rates") or {}
    groups = load_fee_plan()["choice_groups"]
    splits = packages.get("splits") or {}
    own = (lambda names: _subjects_for_class(names, class_level)) if class_level else (lambda names: list(names))
    out = {"TUITION_TEST": _package_breakdown(packages["tuition_test_price"], own(row["subjects"]), member, groups, splits.get("TUITION_TEST")),
           "TEST_ONLY": _package_breakdown(packages["test_only_price"], own(row["subjects"]), walkin, groups, splits.get("TEST_ONLY"))}
    for bundle in packages.get("bundles", []):
        out[bundle["id"]] = _package_breakdown(bundle["price"], own(bundle["subjects"]), walkin, groups, splits.get(bundle["id"]))
    return out


def _picked_package_fee(row, package_key, subjects, class_level=None):
    """Fee when a parent picked only some of a package's subjects: the sum of those subjects'
    shares of the package split, never more than the full package price. None = full package."""
    packages = row.get("packages") or {}
    if not packages.get("allow_pick") or not package_key:
        return None
    breakdown = (_session_package_breakdowns(row, class_level) or {}).get(package_key)
    if not breakdown:
        return None
    chosen = set(subjects or [])
    picked = [line for line in breakdown["lines"] if chosen & set(line["subject"].split(" / "))]
    if len(picked) == len(breakdown["lines"]):
        return None
    return min(sum(line["share"] for line in picked), breakdown["price"])


def _session_fee_quote(row, audience, subjects, bundle_id=None, package_key=None, class_level=None):
    """Fee for one student in one session. Flat package prices when the session has them.
    class_level picks that class's own test prices where the admin has set them."""
    packages = row.get("packages")
    if not packages:
        return fee_plan.compute_test_fee(load_test_prices(), date.fromisoformat(row["date"]), audience, subjects,
                                         class_level)
    picked = _picked_package_fee(row, package_key, subjects, class_level)
    if picked is not None:
        return {"ok": True, "fee": picked, "raw_total": picked, "cap": None, "lines": [], "list_effective_from": None}
    if packages["mode"] == "TOPUP" or audience == "member":
        fee = packages["tuition_test_price"]
    elif bundle_id:
        bundle = next((b for b in packages.get("bundles", []) if b["id"] == bundle_id), None)
        if not bundle:
            return {"ok": False, "error": "That subject package is no longer offered."}
        fee = bundle["price"]
    else:
        fee = packages["test_only_price"]
    return {"ok": True, "fee": fee, "raw_total": fee, "cap": None, "lines": [], "list_effective_from": None}


def _generate_session_fees(session_row, billing_month, due_date, extra_student_ids, *, include_compulsory=True, application=None,
                           skipped=None):
    """Create the test fee for every student the session covers.

    For a whole-class batch (no `application`) a student who cannot be priced is skipped and listed in
    `skipped` (if given), so one student's problem never blocks everybody else's fee."""
    plan = load_fee_plan()
    prices = load_test_prices()
    pricing = load_student_pricing()
    students, err = fetch_all("students", {"is_active": "eq.true", "select": "id,name,class_level,family_id,subjects_mode,selected_subjects"})
    if err:
        return None, "Could not load students."
    families, err = fetch_all("families", {"select": "id,guardian_name,custom_due_day"})
    if err:
        return None, "Could not load families."
    families = {f["id"]: f for f in (families or [])}
    fees = load_test_fees()
    existing = {(f.get("session_id"), f.get("student_id")) for f in fees}
    extras = set(extra_student_ids or [])
    preferences = _fee_store_get("test_subject_preferences", {})
    created = []
    test_date = date.fromisoformat(session_row["date"])
    for student in students:
        sid = student["id"]
        rec = pricing.get(sid) or {}
        stype = rec.get("type") or "TUITION"
        in_audience = (
            student.get("class_level") in session_row["classes"]
            and ((include_compulsory and session_row.get("compulsory") and stype == "TUITION") or sid in extras)
        )
        if (sid in extras and not application and student.get("class_level") not in session_row["classes"]
                and skipped is not None):
            skipped.append({"student_id": sid, "name": student.get("name", sid),
                            "reason": f"is in {student.get('class_level') or 'no class'}, but this test is only for "
                                      + ", ".join(session_row["classes"])})
            continue
        if not in_audience or (session_row["id"], sid) in existing:
            continue
        subjects = (application["subjects"] if application else
                    _student_subjects_for_tests(student, rec, plan, session_row["subjects"], preferences.get(sid)))
        audience = ("walkin" if application["kind"] == "TEST_ONLY" else "member") if application else (
            "walkin" if stype == "TEST_ONLY" else "member")
        if session_row.get("packages") and not application:
            subjects = _subjects_for_student(session_row["subjects"], _student_known_subjects(student), plan["choice_groups"], student.get("class_level"))
        if not subjects:
            if skipped is not None and not application:
                skipped.append({"student_id": sid, "name": student.get("name", sid),
                                "reason": "none of the test's subjects are in this student's subject list"})
            continue
        if not session_row.get("packages"):
            clash = next((g for g in plan["choice_groups"] if len(set(subjects).intersection(g)) > 1), None)
            if clash:
                if skipped is not None and not application:
                    skipped.append({"student_id": sid, "name": student.get("name", sid),
                                    "reason": "takes only one of " + " / ".join(clash)
                                              + ", so set this student's subjects and add the fee again"})
                    continue
                return None, f"Choose one test subject for {student.get('name', sid)} from each choice group."
        result = _session_fee_quote(session_row, audience, subjects, (application or {}).get("bundle_id"),
                                    (application or {}).get("package"), student.get("class_level"))
        if not result.get("ok"):
            if skipped is not None and not application:
                skipped.append({"student_id": sid, "name": student.get("name", sid), "reason": result["error"]})
                continue
            return None, f"{student.get('name', sid)}: {result['error']}"
        family = families.get(student.get("family_id")) or {}
        created.append({
            "id": uuid.uuid4().hex[:12],
            "session_id": session_row["id"],
            "family_id": student.get("family_id"),
            "family_name": family.get("guardian_name", ""),
            "student_id": sid,
            "student_name": student.get("name", ""),
            "title": (f"{session_row['title']} · {application['package_label']}"
                      if application and application.get("package_label") else session_row["title"]),
            "subjects": subjects,
            "amount": result["fee"],
            "billing_month": billing_month,
            "due_date": due_date or _default_due_date(family, billing_month),
            "status": "PENDING" if result["fee"] else "WAIVED",
            "audience": audience,
            "compulsory": bool(session_row.get("compulsory")),
            "created_at": pkt_now().isoformat(),
        })
    if created:
        _fee_store_set("test_fees", fees + created)
    return created, None


@app.route("/api/fee-plan/test-application/review", methods=["POST"])
@_lock_test_updates
def review_test_application():
    data, error = require_json_object()
    if error:
        return error
    student_id, session_id, action = (data.get(key) for key in ("student_id", "session_id", "action"))
    if not isinstance(student_id, str) or not isinstance(session_id, str) or action not in ("approve", "decline"):
        return jsonify({"error": "Select a test application and review action."}), 400
    key = f"{student_id}:test:{session_id}"
    requests = _fee_store_get("parent_enrollment_requests", {})
    application = requests.get(key)
    if not application or application["kind"] not in ("TEST_WITH_TUITION", "TEST_ONLY"):
        return jsonify({"error": "Test application not found."}), 404
    if application.get("status") in ("APPROVED", "DECLINED"):
        return jsonify({"request": application})
    if action == "approve":
        row = next((item for item in load_test_sessions() if item["id"] == session_id), None)
        student = _fetch_student_with_family(student_id)
        if (not row or row["date"] < pkt_today().isoformat() or not student or student.get("is_active") is False
                or student.get("family_id") != application["family_id"]
                or student.get("class_level") != application["class_level"] or student["class_level"] not in row["classes"]
                or not set(application["subjects"]).issubset(row["subjects"])):
            return jsonify({"error": "The test or student enrollment changed. Review the application."}), 409
        audience = "walkin" if application["kind"] == "TEST_ONLY" else "member"
        quote = _session_fee_quote(row, audience, application["subjects"], application.get("bundle_id"),
                                   application.get("package"), student.get("class_level"))
        if not quote["ok"]:
            return jsonify({"error": quote["error"]}), 400
        # Where the fee line shows: the admin may bill it this month (so the parent sees and pays it
        # before the test) or in the test's month. Default stays the test's month.
        try:
            billing_month = (_parse_month_key(data["billing_month"]) if data.get("billing_month")
                             else row["date"][:7])
            due_date = _parse_iso_date(data.get("due_date"), "Fee due date", required=False) or row["date"]
        except ValueError as err:
            return jsonify({"error": str(err)}), 400
        if billing_month < fee_plan.month_key(pkt_today()) or billing_month > max(row["date"][:7], fee_plan.month_key(pkt_today())):
            return jsonify({"error": "Bill the test fee this month or in the test's month."}), 400
        if due_date < pkt_today().isoformat():
            return jsonify({"error": "The fee due date cannot be in the past."}), 400
        removal = None
        if application["kind"] == "TEST_ONLY" and data.get("tuition_share") not in (None, ""):
            try:
                share = parse_money(data["tuition_share"])
            except ValueError as err:
                return jsonify({"error": str(err)}), 400
            family, fam_error, fam_status = _load_monthly_billing_family(application["family_id"])
            if fam_error:
                return jsonify({"error": fam_error}), fam_status
            current_fee = float(family.get("custom_monthly_fee") or 0)
            if share > current_fee:
                return jsonify({"error": "The tuition share is more than the family's monthly fee."}), 400
            removal = {"kind": "SUBJECTS", "removal": True, "status": "APPROVED", "family_id": application["family_id"],
                       "student_id": student_id, "student_name": application.get("student_name", ""),
                       "class_level": application["class_level"], "subjects": [], "month": row["date"][:7],
                       "until": row["date"][:7], "monthly_fee": 0,
                       "family_monthly_fee": parse_money(current_fee - share),
                       "approved_at": pkt_now().isoformat()}
        fees = load_test_fees()
        prior = next((fee for fee in fees if fee.get("student_id") == student_id and fee.get("session_id") == session_id), None)
        if prior:
            matches = (prior.get("audience") == audience and set(prior.get("subjects") or []) == set(application["subjects"])
                       and prior["amount"] == quote["fee"])
            if not matches:
                pending = _pending_combined_payment(application["family_id"])
                if prior["status"] != "PENDING" or (pending and any(charge["id"] == prior["id"] for charge in pending["charges"])):
                    return jsonify({"error": "The existing charge was paid or included in a payment. Review it before approving."}), 409
                prior.update(audience=audience, subjects=application["subjects"], amount=quote["fee"],
                             status="PENDING" if quote["fee"] else "WAIVED")
                _fee_store_set("test_fees", fees)
        else:
            created, error = _generate_session_fees(row, billing_month, due_date, [student_id],
                                                    include_compulsory=False, application=application)
            if error or not created:
                return jsonify({"error": error or "Could not create a fee for this student."}), 409
        fee_row = next((fee for fee in load_test_fees()
                        if fee.get("student_id") == student_id and fee.get("session_id") == session_id), None) or {}
        application.update(status="APPROVED", test_fee=quote["fee"], reviewed_at=pkt_now().isoformat(),
                           fee_billing_month=fee_row.get("billing_month", billing_month),
                           fee_due_date=fee_row.get("due_date", due_date))
        if removal:
            application["tuition_share_removed"] = removal["family_monthly_fee"]
            requests[f"{student_id}:tuition-removal:{session_id}"] = removal
    else:
        application.update(status="DECLINED", reviewed_at=pkt_now().isoformat())
        note = parse_text(data.get("note", ""), "Note", required=False, max_len=200) if isinstance(data.get("note", ""), str) else ""
        if note:
            application["decline_note"] = note
    _fee_store_set("parent_enrollment_requests", requests)
    _notify_package_review(application)
    return jsonify({"request": application})


def _notify_package_review(application):
    """Tell the family (bell inbox + phone push) that the academy reviewed their package request."""
    label = application.get("package_label") or "Test package"
    who = application.get("student_name") or "your child"
    if application.get("status") == "APPROVED":
        month = application.get("fee_billing_month") or ""
        try:
            month_name = datetime.strptime(month, "%Y-%m").strftime("%B %Y") if month else ""
        except ValueError:
            month_name = ""
        title = "Test package approved"
        body = (f"{label} for {who} ({application.get('session_title', 'test')}) is approved. "
                f"Rs. {int(application.get('test_fee') or 0):,} is added to your fees"
                + (f" for {month_name}" if month_name else "") + ".")
    else:
        title = "Test package request declined"
        body = f"The academy could not approve {label} for {who}. " + (
            application.get("decline_note") or "Please contact the office for details.")
    family_id = application.get("family_id")
    tag = f"pkg-{application.get('student_id')}-{application.get('session_id')}"

    def _send():
        try:
            send_push_to_family(family_id, title, body, url="/parent", tag=tag)
        except Exception:
            logging.exception("Could not send package review notification")

    if app.config.get("TESTING"):
        _send()
    else:
        threading.Thread(target=_send, daemon=True).start()


@app.route("/api/test-sessions", methods=["GET", "POST"])
@_lock_test_updates
def test_sessions_collection():
    if request.method == "GET":
        sessions = sorted(load_test_sessions(), key=lambda s: s.get("date", ""))
        fees = load_test_fees()
        for row in sessions:
            row["fee_count"] = sum(1 for f in fees if f.get("session_id") == row["id"])
            row["package_breakdown"] = _session_package_breakdowns(row)
        return jsonify(sessions)

    data, json_err = require_json_object()
    if json_err:
        return json_err
    try:
        title = parse_text(data.get("title"), "Title", required=True, max_len=120)
        test_date = _parse_iso_date(data.get("date"), "Test date")
        test_time = parse_text(data.get("time", ""), "Time", required=False, max_len=20)
        due_date = _parse_iso_date(data.get("due_date"), "Fee due date", required=False)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    if any(not isinstance(data.get(key), list) for key in ("classes", "subjects")):
        return jsonify({"error": "Classes and subjects must be lists."}), 400
    valid_classes = set(load_classes())
    classes = [str(c).strip() for c in (data.get("classes") or []) if str(c).strip() in valid_classes]
    subjects = list(dict.fromkeys(str(s).strip()[:60] for s in data["subjects"] if str(s).strip()))
    if not classes or not subjects:
        return jsonify({"error": "Choose at least one class and one subject."}), 400
    subject_error = _check_session_subjects(subjects, classes)
    if subject_error:
        return jsonify({"error": subject_error}), 400
    try:
        packages = _clean_session_packages(data, set(subjects))
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    billing = str(data.get("billing") or "this").lower()
    today = pkt_today()
    billing_month = fee_plan.next_month_key(today) if billing == "next" else fee_plan.month_key(today)
    row = {
        "id": uuid.uuid4().hex[:12],
        "title": title,
        "date": test_date,
        "time": test_time,
        "classes": classes,
        "subjects": subjects,
        "compulsory": bool(data.get("compulsory")) or bool(packages and packages["mode"] == "TOPUP"),
        "created_at": pkt_now().isoformat(),
    }
    if packages:
        row["packages"] = packages
    sessions = load_test_sessions()
    sessions.append(row)
    _fee_store_set("test_sessions", sessions)
    created_count = 0
    skipped = []
    chosen_ids = data.get("student_ids")
    explicit_roster = isinstance(chosen_ids, list)
    if explicit_roster:
        # The admin ticked exactly who gets the fee. Everyone else in the classes is "excluded"
        # (automatic tests) or "not included yet" (optional and package tests, which wait for the parent).
        chosen_ids = [i for i in chosen_ids if isinstance(i, str)]
        candidates, cand_err = _session_candidates(classes)
        if cand_err:
            return jsonify({"error": cand_err}), 502
        if row["compulsory"] or (packages and packages["mode"] == "TOPUP"):
            row["excluded_student_ids"] = [c["student_id"] for c in candidates if c["student_id"] not in chosen_ids]
            _fee_store_set("test_sessions", sessions)
    if explicit_roster and chosen_ids:
        created, gen_err = _generate_session_fees(row, billing_month, due_date, chosen_ids, include_compulsory=False,
                                                  skipped=skipped)
        if gen_err:
            return jsonify({"session": row, "warning": gen_err}), 201
        created_count = len(created)
    elif not explicit_roster and data.get("generate_fees", True):
        extras = data.get("extra_student_ids") if isinstance(data.get("extra_student_ids"), list) else []
        if packages and packages["mode"] == "TOPUP":
            data["generate_fees"] = True
        created, gen_err = _generate_session_fees(row, billing_month, due_date, extras, skipped=skipped)
        if gen_err:
            return jsonify({"session": row, "warning": gen_err}), 201
        created_count = len(created)
    if data.get("notify", True) is not False:
        try:
            _announce_test_session(row)
        except Exception:
            logging.exception("Could not announce the new test")
    result = {"session": row, "fees_created": created_count, "billing_month": billing_month}
    if skipped:
        result["skipped"] = skipped
    return jsonify(result), 201


def _nice_date(iso):
    try:
        return date.fromisoformat(iso).strftime("%a %d %b")
    except (TypeError, ValueError):
        return iso or ""


def _announce_test_session(session_row, *, force=False):
    """Tell parents a test is being held: one push plus bell copy per family (not per child).

    Automatic tests go to the families who got a fee (the message names the amount, read AFTER the fees exist);
    optional and package tests go to every family with a child in the session's classes once the session is
    open to parents. Excluded students and deactivated families are skipped. Sent once per session unless
    `force` (the admin's "Notify parents again" button). Returns the number of families told."""
    if session_row.get("announced_at") and not force:
        return 0
    if session_row.get("date", "") < pkt_today().isoformat():
        return 0
    fees = [f for f in load_test_fees() if f.get("session_id") == session_row["id"] and f.get("status") != "WAIVED"]
    automatic = bool(session_row.get("compulsory"))
    if not automatic and not _session_open_to_parents(session_row, _parent_enrollment_options()):
        return 0
    students, err = fetch_all("students", {"is_active": "eq.true", "select": "id,name,class_level,family_id"})
    families, ferr = fetch_all("families", {"select": "id,is_active"})
    if err or ferr:
        return 0
    inactive = {f["id"] for f in families or [] if f.get("is_active") is False}
    excluded = set(session_row.get("excluded_student_ids") or [])
    classes = set(session_row.get("classes") or [])
    fees_by_family = {}
    for fee in fees:
        fees_by_family.setdefault(fee.get("family_id"), []).append(fee)
    audience = {}
    if not automatic:
        for student in students or []:
            if student.get("class_level") in classes and student["id"] not in excluded and student.get("family_id") not in inactive:
                audience[student["family_id"]] = True
    for family_id in fees_by_family:
        if family_id and family_id not in inactive:
            audience[family_id] = True
    when = _nice_date(session_row.get("date"))
    title = f"Test on {when}"
    told = 0
    for family_id in audience:
        mine = fees_by_family.get(family_id) or []
        if mine:
            parts = ", ".join(f"{f.get('student_name') or 'your child'} Rs. {int(parse_money(f.get('amount') or 0)):,}" for f in mine)
            body = (f"{session_row['title']} is on {when}. Fee: {parts}. "
                    "Open the parent portal to see it and pay.")
        else:
            body = (f"{session_row['title']} is on {when} for {', '.join(session_row.get('classes') or [])}. "
                    "Open the parent portal to choose your test package.")
        _notify_family_async(family_id, title, body, tag=f"test-{session_row['id']}")
        told += 1
    sessions = load_test_sessions()
    stored = next((row for row in sessions if row.get("id") == session_row["id"]), None)
    if stored is not None:
        stored.update(announced_at=pkt_now().isoformat(), announced_families=told)
        session_row.update(announced_at=stored["announced_at"], announced_families=told)
        _fee_store_set("test_sessions", sessions)
    return told


@app.route("/api/test-sessions/<session_id>/notify", methods=["POST"])
@_lock_test_updates
def notify_test_session(session_id):
    row = next((s for s in load_test_sessions() if s.get("id") == session_id), None)
    if not row:
        return jsonify({"error": "Test session not found."}), 404
    if row.get("date", "") < pkt_today().isoformat():
        return jsonify({"error": "This test has already happened."}), 409
    told = _announce_test_session(row, force=True)
    if not told:
        return jsonify({"error": "Nobody to tell yet. Hidden tests and tests with no fees are not announced."}), 409
    return jsonify({"families": told})


def _notify_new_session_fees(session_row, created):
    """One message per family for fees added to an existing test (e.g. from the Students sheet)."""
    per_family = {}
    for fee in created or []:
        per_family.setdefault(fee.get("family_id"), []).append(fee)
    for family_id, fees in per_family.items():
        if not family_id:
            continue
        parts = ", ".join(f"{f.get('student_name') or 'your child'} Rs. {int(parse_money(f.get('amount') or 0)):,}" for f in fees)
        _notify_family_async(family_id, "Test fee added",
                             f"{session_row['title']} on {_nice_date(session_row.get('date'))}: {parts}. Your tuition fee is not changed.",
                             tag=f"test-fee-{session_row['id']}")


def _session_candidates(classes):
    """Active students in the given classes, for the 'who gets the fee' lists."""
    students, err = fetch_all("students", {"is_active": "eq.true", "select": "id,name,class_level,family_id"})
    if err:
        return None, "Could not load students."
    families, err = fetch_all("families", {"select": "id,guardian_name"})
    if err:
        return None, "Could not load families."
    names = {f["id"]: f.get("guardian_name", "") for f in families or []}
    pricing = load_student_pricing()
    rows = [{"student_id": s["id"], "name": s.get("name", ""), "class_level": s.get("class_level", ""),
             "family_name": names.get(s.get("family_id"), ""),
             "type": (pricing.get(s["id"]) or {}).get("type") or "TUITION"}
            for s in students or [] if s.get("class_level") in set(classes)]
    return sorted(rows, key=lambda r: (r["class_level"], r["name"].lower())), None


@app.route("/api/test-sessions/candidates", methods=["GET"])
def test_session_candidates():
    classes = [c for c in (request.args.get("classes") or "").split(",") if c.strip()]
    rows, err = _session_candidates([c.strip() for c in classes])
    if err:
        return jsonify({"error": err}), 502
    return jsonify(rows)


def _fees_in_review():
    return {charge["id"] for payment in _combined_payments().values() if payment.get("status") == "PENDING"
            for charge in payment.get("charges", [])}


def _removable_unpaid(fee, in_review):
    return fee.get("status") == "PENDING" and fee.get("id") not in in_review


@app.route("/api/test-sessions/<session_id>/roster", methods=["GET", "POST"])
@_lock_test_updates
def test_session_roster(session_id):
    """Who has, or has not, got this test's fee. POST includes or excludes students."""
    row = next((s for s in load_test_sessions() if s.get("id") == session_id), None)
    if not row:
        return jsonify({"error": "Test session not found."}), 404
    all_students, err = fetch_all("students", {"select": "id,name,class_level,family_id,is_active"})
    if err:
        return jsonify({"error": "Could not load students."}), 502
    by_id = {s["id"]: s for s in all_students or []}
    fees = load_test_fees()
    fee_of = {f.get("student_id"): f for f in fees if f.get("session_id") == session_id}
    excluded = set(row.get("excluded_student_ids") or [])
    in_review = _fees_in_review()

    if request.method == "GET":
        families, ferr = fetch_all("families", {"select": "id,guardian_name"})
        names = {f["id"]: f.get("guardian_name", "") for f in (families or [])}
        pricing = load_student_pricing()
        requests_ = _fee_store_get("parent_enrollment_requests", {})
        out = []
        for sid, student in by_id.items():
            in_classes = student.get("class_level") in row["classes"]
            fee = fee_of.get(sid)
            if not fee and (not in_classes or student.get("is_active") is False):
                continue
            if fee:
                status = "fee"
            elif sid in excluded:
                status = "excluded"
            elif (requests_.get(f"{sid}:test:{session_id}") or {}).get("status") == "PENDING":
                status = "requested"
            else:
                status = "not_yet"
            out.append({"student_id": sid, "name": student.get("name", ""), "class_level": student.get("class_level", ""),
                        "family_name": names.get(student.get("family_id"), ""),
                        "type": (pricing.get(sid) or {}).get("type") or "TUITION",
                        "in_classes": in_classes, "active": student.get("is_active") is not False, "status": status,
                        "fee": ({"id": fee["id"], "amount": fee["amount"], "status": fee["status"],
                                 "in_review": fee["id"] in in_review} if fee else None)})
        return jsonify({"session": {k: row.get(k) for k in ("id", "title", "date", "classes", "subjects", "compulsory")},
                        "students": sorted(out, key=lambda r: (not r["in_classes"], r["class_level"], r["name"].lower()))})

    data, json_err = require_json_object()
    if json_err:
        return json_err
    include = [i for i in (data.get("include") or []) if isinstance(i, str)]
    exclude = [i for i in (data.get("exclude") or []) if isinstance(i, str)]
    if set(include) & set(exclude):
        return jsonify({"error": "A student cannot be included and excluded at once."}), 400
    try:
        due_date = _parse_iso_date(data.get("due_date"), "Fee due date", required=False)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    if due_date and due_date < pkt_today().isoformat():
        return jsonify({"error": "The fee due date cannot be in the past."}), 400
    today = pkt_today()
    billing_month = fee_plan.next_month_key(today) if str(data.get("billing") or "this").lower() == "next" else fee_plan.month_key(today)

    refused, removable = [], []
    for sid in exclude:
        fee = fee_of.get(sid)
        if not fee:
            continue
        if _removable_unpaid(fee, in_review):
            removable.append(fee)
        else:
            why = "already paid" if fee.get("status") == "PAID" else ("waived" if fee.get("status") == "WAIVED" else "in a payment waiting for approval")
            refused.append({"student_id": sid, "name": by_id.get(sid, {}).get("name", sid), "reason": f"their fee is {why}, so it was kept"})
    if removable and data.get("confirm_remove_unpaid") is not True:
        return jsonify({"error": "Excluding these students removes their unpaid fee. Confirm to continue.",
                        "needs_confirm": True, "unpaid_fees": len(removable),
                        "families": len({f.get("family_id") for f in removable}),
                        "total": sum(parse_money(f.get("amount") or 0) for f in removable)}), 409

    removed_ids = {f["id"] for f in removable}
    if removed_ids:
        _fee_store_set("test_fees", [f for f in fees if f.get("id") not in removed_ids])
    skipped = []
    created = []
    to_add = [sid for sid in include if sid not in fee_of]
    if to_add:
        created, gen_err = _generate_session_fees(row, billing_month, due_date, to_add, include_compulsory=False, skipped=skipped)
        if gen_err:
            return jsonify({"error": gen_err}), 502
    sessions = load_test_sessions()
    stored = next(s for s in sessions if s["id"] == session_id)
    kept = {sid for sid in (set(stored.get("excluded_student_ids") or []) | set(exclude)) if sid not in set(include)}
    # A student who was refused (fee kept) is not "excluded": they still have a fee.
    kept -= {item["student_id"] for item in refused}
    if kept or "excluded_student_ids" in stored:
        stored["excluded_student_ids"] = sorted(kept)
        _fee_store_set("test_sessions", sessions)
    if created:
        _notify_new_session_fees(row, created)
    for family_id in {f.get("family_id") for f in removable if f.get("family_id")}:
        gone = [f for f in removable if f.get("family_id") == family_id]
        _notify_family_async(family_id, "Test fee removed",
                             f"{row['title']}: " + ", ".join(f"{f.get('student_name') or 'your child'} Rs. {int(parse_money(f.get('amount') or 0)):,}" for f in gone)
                             + " removed from your fees. Your tuition fee is not changed.", tag=f"test-fee-removed-{session_id}")
    return jsonify({"added": len(created), "removed": len(removed_ids), "excluded": len(kept),
                    "refused": refused, "skipped": skipped, "billing_month": billing_month})


@app.route("/api/test-sessions/<session_id>", methods=["PATCH"])
@_lock_test_updates
def test_session_edit(session_id):
    """Edit a session's title, date, time, classes, subjects and the due date of its unpaid fees.

    Paid fees, fees in a payment waiting for approval and invoices are never touched. Anything that
    would change unpaid fees is described first and only done after the admin confirms."""
    sessions = load_test_sessions()
    row = next((s for s in sessions if s.get("id") == session_id), None)
    if not row:
        return jsonify({"error": "Test session not found."}), 404
    data, json_err = require_json_object()
    if json_err:
        return json_err
    try:
        title = parse_text(data["title"], "Title", required=True, max_len=120) if "title" in data else row["title"]
        test_date = _parse_iso_date(data["date"], "Test date") if "date" in data else row["date"]
        test_time = parse_text(data.get("time", ""), "Time", required=False, max_len=20) if "time" in data else row.get("time", "")
        new_due = _parse_iso_date(data.get("due_date"), "Fee due date", required=False) if "due_date" in data else None
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    if "date" in data and test_date != row["date"] and test_date < pkt_today().isoformat():
        return jsonify({"error": "The test date cannot be in the past."}), 400
    if new_due and new_due < pkt_today().isoformat():
        return jsonify({"error": "The fee due date cannot be in the past."}), 400
    classes, subjects = row["classes"], row["subjects"]
    if "classes" in data:
        if not isinstance(data["classes"], list):
            return jsonify({"error": "Classes must be a list."}), 400
        valid = set(load_classes())
        classes = [str(c).strip() for c in data["classes"] if str(c).strip() in valid]
        if not classes:
            return jsonify({"error": "Choose at least one class."}), 400
    if "subjects" in data:
        if not isinstance(data["subjects"], list):
            return jsonify({"error": "Subjects must be a list."}), 400
        subjects = list(dict.fromkeys(str(s).strip()[:60] for s in data["subjects"] if str(s).strip()))
        if not subjects:
            return jsonify({"error": "Choose at least one subject."}), 400
        removed_subjects = set(row["subjects"]) - set(subjects)
        used = {name for bundle in (row.get("packages") or {}).get("bundles", []) for name in bundle["subjects"]} & removed_subjects
        if used:
            return jsonify({"error": "Remove " + ", ".join(sorted(used)) + " from the packages first (Edit packages), then take it out of the test."}), 400
    if "subjects" in data or "classes" in data:
        subject_error = _check_session_subjects(subjects, classes)
        if subject_error:
            return jsonify({"error": subject_error}), 400

    fees = load_test_fees()
    mine = [f for f in fees if f.get("session_id") == session_id]
    in_review = _fees_in_review()
    unpaid = [f for f in mine if _removable_unpaid(f, in_review)]
    dropped_classes = set(row["classes"]) - set(classes)
    leaving = []
    if dropped_classes and unpaid:
        students, err = fetch_all("students", {"select": "id,class_level"})
        if err:
            return jsonify({"error": "Could not load students."}), 502
        klass = {s["id"]: s.get("class_level") for s in students or []}
        leaving = [f for f in unpaid if klass.get(f.get("student_id")) in dropped_classes]
    due_changes = [f for f in unpaid if new_due and f not in leaving and f.get("due_date") != new_due]
    subjects_changed = "subjects" in data and set(subjects) != set(row["subjects"]) and bool(unpaid)
    if (leaving or due_changes or subjects_changed) and data.get("confirm") is not True:
        return jsonify({"error": "This change affects fees already added. Confirm to continue.", "needs_confirm": True,
                        "remove_unpaid_fees": len(leaving), "change_due_date": len(due_changes),
                        "subjects_note": ("Fees already added keep their amounts. Only new fees use the new subjects."
                                          if subjects_changed else None)}), 409
    leaving_ids = {f["id"] for f in leaving}
    old_title = row["title"]
    for fee in fees:
        if fee.get("session_id") != session_id or fee.get("id") in leaving_ids or not _removable_unpaid(fee, in_review):
            continue
        if title != old_title and str(fee.get("title", "")).startswith(old_title):
            fee["title"] = title + fee["title"][len(old_title):]
        if new_due:
            fee["due_date"] = new_due
    fees = [f for f in fees if f.get("id") not in leaving_ids]
    moved = (test_date != row["date"]) or (test_time != row.get("time", ""))
    row.update(title=title, date=test_date, time=test_time, classes=classes, subjects=subjects)
    if leaving_ids:
        row["excluded_student_ids"] = sorted(set(row.get("excluded_student_ids") or []) | {f["student_id"] for f in leaving})
    _fee_store_set("test_sessions", sessions)
    _fee_store_set("test_fees", fees)
    if moved and test_date >= pkt_today().isoformat():
        left = {f.get("id") for f in leaving}
        fam_rows, fam_err = fetch_all("families", {"select": "id,is_active"})
        inactive = {f["id"] for f in (fam_rows or []) if f.get("is_active") is False}
        for family_id in {f.get("family_id") for f in fees if f.get("session_id") == session_id
                          and f.get("status") != "WAIVED" and f.get("id") not in left and f.get("family_id")} - inactive:
            _notify_family_async(family_id, "Test date changed",
                                 f"{title} is now on {_nice_date(test_date)}" + (f" at {test_time}" if test_time else "") + ".",
                                 tag=f"test-moved-{session_id}")
    return jsonify({"session": row, "removed_unpaid_fees": len(leaving_ids), "due_date_changed": len(due_changes)})


@app.route("/api/test-sessions/<session_id>/fees", methods=["POST"])
@_lock_test_updates
def test_session_add_fees(session_id):
    """Add fees for specific students (e.g. test-only students) to an existing session."""
    row = next((s for s in load_test_sessions() if s.get("id") == session_id), None)
    if not row:
        return jsonify({"error": "Test session not found."}), 404
    data, json_err = require_json_object()
    if json_err:
        return json_err
    ids = data.get("student_ids")
    if not isinstance(ids, list) or any(not isinstance(i, str) for i in ids):
        return jsonify({"error": "Student IDs must be a list of strings."}), 400
    if not ids:
        return jsonify({"error": "Choose at least one student."}), 400
    try:
        due_date = _parse_iso_date(data.get("due_date"), "Fee due date", required=False)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    today = pkt_today()
    billing_month = fee_plan.next_month_key(today) if str(data.get("billing") or "this").lower() == "next" else fee_plan.month_key(today)
    # Enrolled students are charged even if the session is optional.
    skipped = []
    created, err = _generate_session_fees(row, billing_month, due_date, ids, include_compulsory=False, skipped=skipped)
    if err:
        return jsonify({"error": err}), 502
    if not created and skipped and all("only for" in item["reason"] for item in skipped):
        return jsonify({"error": "Only students in " + ", ".join(row["classes"]) + " can be added to this test. "
                                 "The ones you chose are in other classes."}), 400
    if created:
        _notify_new_session_fees(row, created)
    return jsonify({"fees_created": len(created), "billing_month": billing_month, "skipped": skipped})


@app.route("/api/test-sessions/<session_id>/packages", methods=["PUT"])
@_lock_test_updates
def test_session_packages(session_id):
    """Edit a session's packages (prices, names, subjects, show/hide).

    Only the offer changes: test fees already added and requests already approved keep their amounts."""
    sessions = load_test_sessions()
    row = next((s for s in sessions if s.get("id") == session_id), None)
    if not row:
        return jsonify({"error": "Test session not found."}), 404
    if (row.get("packages") or {}).get("mode") != "PACKAGES":
        return jsonify({"error": "This session has no parent packages to edit."}), 400
    data, json_err = require_json_object()
    if json_err:
        return json_err
    current = row["packages"]
    merged = {"package_mode": "PACKAGES",
              "price_tuition_test": data.get("price_tuition_test", current["tuition_test_price"]),
              "price_test_only": data.get("price_test_only", current["test_only_price"])}
    merged.update({key: data[key] for key in ("show_to_parents", "show_tuition_test", "show_test_only", "bundles",
                                              "allow_pick", "splits") if key in data})
    try:
        row["packages"] = _clean_session_packages(merged, set(row["subjects"]), previous=current)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    _fee_store_set("test_sessions", sessions)
    if current.get("show_to_parents") is not True and row["packages"].get("show_to_parents") is True and not row.get("announced_at"):
        try:
            _announce_test_session(row)       # first time the test becomes visible: tell the parents once
        except Exception:
            logging.exception("Could not announce the test")
    return jsonify({"session": {**row, "package_breakdown": _session_package_breakdowns(row)}})


@app.route("/api/test-sessions/<session_id>", methods=["DELETE"])
@_lock_test_updates
def test_session_item(session_id):
    included_ids = {charge["id"] for payment in _combined_payments().values() if payment["status"] == "PENDING"
                    for charge in payment["charges"]}
    if any(row["id"] in included_ids for row in load_test_fees() if row.get("session_id") == session_id):
        return jsonify({"error": "Review the combined payment before deleting this session."}), 409
    all_fees = load_test_fees()
    unpaid = [f for f in all_fees if f.get("session_id") == session_id and f.get("status") == "PENDING"]
    if unpaid and request.args.get("remove_unpaid") != "1":
        # Families may already have been told this fee was added. Make the admin confirm first.
        families = {f.get("family_id") for f in unpaid}
        return jsonify({
            "error": "This session has unpaid fees. Confirm to remove them.",
            "needs_confirm": True,
            "unpaid_fees": len(unpaid),
            "families": len(families),
            "total": sum(parse_money(f.get("amount") or 0) for f in unpaid),
        }), 409
    session = next((s for s in load_test_sessions() if s.get("id") == session_id), None)
    sessions = [s for s in load_test_sessions() if s.get("id") != session_id]
    _fee_store_set("test_sessions", sessions)
    # Unpaid fees of a deleted session are removed; paid ones are kept for the records.
    fees = [f for f in all_fees if not (f.get("session_id") == session_id and f.get("status") == "PENDING")]
    _fee_store_set("test_fees", fees)
    notified = 0
    if unpaid and request.args.get("notify") == "1":
        title = (session or {}).get("title") or (unpaid[0].get("title") or "Test")
        per_family = {}
        for fee in unpaid:
            per_family[fee.get("family_id")] = per_family.get(fee.get("family_id"), 0) + parse_money(fee.get("amount") or 0)
        for family_id, amount in per_family.items():
            if not family_id:
                continue
            _notify_family_async(family_id, "Test fee removed",
                                 f"{title} has been cancelled. Rs. {int(amount):,} is removed from your fees. "
                                 "Your tuition fee is not changed.", tag=f"fee-removed-{session_id}")
            notified += 1
    return jsonify({"success": True, "removed_unpaid": len(unpaid), "notified_families": notified})


# ----- test fees -----

@app.route("/api/test-fees", methods=["GET", "POST"])
@_lock_test_updates
def test_fees_collection():
    if request.method == "GET":
        month = (request.args.get("month") or "").strip()
        rows = load_test_fees()
        if month:
            try:
                _parse_month_key(month, "Month")
            except ValueError as err:
                return jsonify({"error": str(err)}), 400
            rows = [f for f in rows if f.get("billing_month") == month]
        rows = sorted(rows, key=lambda f: (f.get("due_date") or "", f.get("family_name") or ""))
        return jsonify(rows)

    data, json_err = require_json_object()
    if json_err:
        return json_err
    try:
        title = parse_text(data.get("title"), "Title", required=True, max_len=120)
        amount = parse_money(data.get("amount"), allow_zero=False)
        billing_month = _parse_month_key(data.get("billing_month"))
        due_date = _parse_iso_date(data.get("due_date"), "Due date")
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    if due_date < pkt_today().isoformat():
        return jsonify({"error": "The fee due date cannot be in the past."}), 400
    student = _fetch_student_with_family(str(data.get("student_id") or ""))
    if not student:
        return jsonify({"error": "Student not found."}), 404
    fam_resp = _sb_get(
        f"{SUPABASE_URL}/rest/v1/families",
        headers=get_headers(),
        params={"id": f"eq.{student['family_id']}", "select": "id,guardian_name"},
    )
    family = fam_resp.json()[0] if fam_resp.ok and fam_resp.json() else {}
    row = {
        "id": uuid.uuid4().hex[:12],
        "session_id": str(data.get("session_id") or "") or None,
        "family_id": student["family_id"],
        "family_name": family.get("guardian_name", ""),
        "student_id": student["id"],
        "student_name": student.get("name", ""),
        "title": title,
        "subjects": [str(s)[:60] for s in (data.get("subjects") or [])][:20],
        "amount": amount,
        "billing_month": billing_month,
        "due_date": due_date,
        "status": "PENDING",
        "audience": "manual",
        "compulsory": False,
        "created_at": pkt_now().isoformat(),
    }
    _fee_store_set("test_fees", load_test_fees() + [row])
    # Tell the family when the fee is visible to them now (this month or earlier); a fee billed in a
    # later month stays hidden from parents until that month, so no alert is sent for it yet.
    if billing_month <= fee_plan.month_key(pkt_today()) and data.get("notify", True) is not False:
        try:
            nice_due = date.fromisoformat(due_date).strftime("%d %b %Y")
        except ValueError:
            nice_due = due_date
        _notify_family_async(student["family_id"], "New fee added",
                             f"{title} for {student.get('name', 'your child')}: Rs. {int(amount):,}, due {nice_due}. "
                             "Your tuition fee is not changed.", tag=f"fee-{row['id']}")
    return jsonify(row), 201


def _notify_family_async(family_id, title, body, tag):
    def _send():
        try:
            send_push_to_family(family_id, title, body, url="/parent", tag=tag)
        except Exception:
            logging.exception("Could not send fee notification")
    if app.config.get("TESTING"):
        _send()
    else:
        threading.Thread(target=_send, daemon=True).start()


def _notify_fee_edit(before, after):
    """One message for an admin edit of a test fee, worded from the fee AS SAVED (never the old values).
    Fees billed in a later month are still hidden from parents, so they get nothing yet."""
    family_id = after.get("family_id")
    if not family_id or str(after.get("billing_month") or "") > fee_plan.month_key(pkt_today()):
        return
    name = f"{after.get('title')} for {after.get('student_name') or 'your child'}"
    amount = lambda fee: f"Rs. {int(parse_money(fee.get('amount') or 0)):,}"
    if before.get("status") != "WAIVED" and after.get("status") == "WAIVED":
        title, body = "Test fee removed", f"{name} ({amount(before)}) was removed from your fees."
    elif before.get("status") == "WAIVED" and after.get("status") == "PENDING":
        title, body = "Test fee added", f"{name}: {amount(after)}, due {_nice_date(after.get('due_date'))}."
    elif before.get("status") != "PAID" and after.get("status") == "PAID":
        title, body = "Payment received", f"Thank you. {name} ({amount(after)}) is marked paid."
    elif after.get("status") == "PENDING" and (before.get("amount") != after.get("amount") or before.get("due_date") != after.get("due_date")):
        changes = []
        if before.get("amount") != after.get("amount"):
            changes.append(f"now {amount(after)} (was {amount(before)})")
        if before.get("due_date") != after.get("due_date"):
            changes.append(f"due {_nice_date(after.get('due_date'))}")
        title, body = "Test fee updated", f"{name} is " + ", ".join(changes) + "."
    else:
        return
    _notify_family_async(family_id, title, body, tag=f"fee-edit-{after.get('id')}")


@app.route("/api/test-fees/<fee_id>", methods=["PATCH", "DELETE"])
@_lock_test_updates
def test_fee_item(fee_id):
    fees = load_test_fees()
    target = next((f for f in fees if f.get("id") == fee_id), None)
    if not target:
        return jsonify({"error": "Test fee not found."}), 404
    pending = _pending_combined_payment(target["family_id"])
    if pending and any(charge["id"] == fee_id for charge in pending["charges"]):
        return jsonify({"error": "Review the combined payment before editing this charge."}), 409
    if request.method == "DELETE":
        if target.get("status") == "PAID":
            return jsonify({"error": "A paid test fee cannot be deleted. Mark it unpaid first."}), 409
        _fee_store_set("test_fees", [f for f in fees if f.get("id") != fee_id])
        if target.get("status") == "PENDING":
            _notify_family_async(target.get("family_id"), "Test fee removed",
                                 f"{target.get('title')} for {target.get('student_name') or 'your child'} "
                                 f"(Rs. {int(parse_money(target.get('amount') or 0)):,}) was removed from your fees.",
                                 tag=f"fee-removed-{fee_id}")
        return jsonify({"success": True})
    data, json_err = require_json_object()
    if json_err:
        return json_err
    before = dict(target)
    try:
        if "amount" in data:
            target["amount"] = parse_money(data["amount"], allow_zero=False)
        if "due_date" in data:
            new_due = _parse_iso_date(data["due_date"], "Due date")
            if new_due != target.get("due_date") and new_due < pkt_today().isoformat():
                return jsonify({"error": "The fee due date cannot be in the past."}), 400
            target["due_date"] = new_due
        if "billing_month" in data:
            target["billing_month"] = _parse_month_key(data["billing_month"])
        if "title" in data:
            target["title"] = parse_text(data["title"], "Title", required=True, max_len=120)
        if "status" in data:
            status = str(data["status"]).upper()
            if status not in fee_plan.TEST_FEE_STATUSES:
                return jsonify({"error": "Status must be PENDING, PAID or WAIVED."}), 400
            target["status"] = status
            if status == "PAID":
                target["paid_at"] = pkt_now().isoformat()
                method = str(data.get("payment_method") or "CASH").upper()
                target["payment_method"] = method[:20]
            else:
                target.pop("paid_at", None)
                target.pop("payment_method", None)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400
    _fee_store_set("test_fees", fees)
    _notify_fee_edit(before, target)
    return jsonify(target)


def _combined_payments():
    return _fee_store_get("combined_online_payments", {})


def _pending_combined_payment(family_id):
    return next((row for row in _combined_payments().values()
                 if row["family_id"] == family_id and row["status"] == "PENDING"), None)


def _combined_payment_quote(summary, test_fees, test_only=False, surcharge=0):
    charges = [{"id": row["id"], "title": row["title"], "amount": parse_money(row["amount"])}
               for row in test_fees if row["status"] == "PENDING"]
    if not charges:
        return None
    tuition = 0 if test_only else parse_money(summary["balance_due"])
    tests = sum(row["amount"] for row in charges)
    extra = parse_money(surcharge or 0)
    return {"tuition": tuition, "test_fees": tests, "online_surcharge": extra,
            "total": tuition + tests + extra, "charges": charges}


@app.route("/api/parent/submit-combined-payment", methods=["POST"])
@_lock_test_updates
def parent_submit_combined_payment():
    data, error = require_json_object()
    if error:
        return error
    family_id, error = _require_parent_family_id(data.get("family_id"))
    if error:
        return error
    if not family_id:
        return jsonify({"error": "Parent login required."}), 401
    reference = data.get("transaction_ref")
    if not isinstance(reference, str) or not reference.strip() or len(reference.strip()) > 120:
        return jsonify({"error": "Enter a valid transaction reference."}), 400
    reference = reference.strip()
    payments = _combined_payments()
    existing = next((row for row in payments.values()
                     if row["transaction_ref"].casefold() == reference.casefold()), None)
    if existing:
        if existing["family_id"] == family_id and existing["status"] != "REJECTED":
            return jsonify({"success": True}), 200
        return jsonify({"error": "This transaction reference has already been used."}), 409
    if _pending_combined_payment(family_id):
        return jsonify({"error": "A payment is already awaiting verification."}), 409

    month = pkt_today().strftime("%B %Y")
    summary, invoice, error, status = _family_fee_summary_for_month(family_id, month)
    if error:
        return jsonify({"error": error}), status
    settings, ok = get_cached_academy_settings(get_headers())
    quote = _combined_payment_quote(summary, _parent_test_fees(family_id),
                                    surcharge=(settings or {}).get("online_extra_fee", 100) if ok else 100)
    if not quote or quote["total"] != data.get("expected_total"):
        return jsonify({"error": "The balance changed. Refresh the portal to check the new total."}), 409
    if quote["tuition"] and (summary["status"] == "VERIFICATION_PENDING" or
                             (summary["billing_mode"] == "STUDENT" and summary["status"] == "PARTIALLY_PAID")):
        return jsonify({"error": "Ask the academy to resolve the existing tuition payment first."}), 409

    methods = load_payment_methods(settings) if ok else []
    method = next((item for item in methods if item.get("id") == data.get("payment_method_id")
                   and item.get("code") in ("JAZZCASH", "EASYPAISA") and item.get("enabled")
                   and item.get("account_number") and not (
                       item["account_number"] == "03001234567" and not (settings or {}).get("jazzcash_number"))), None)
    if not method:
        return jsonify({"error": "This online payment method is unavailable."}), 409
    payment_id = uuid.uuid4().hex
    payments[payment_id] = {**quote, "id": payment_id, "family_id": family_id, "month": month,
                            "transaction_ref": reference, "payment_method": method["code"],
                            "status": "PENDING", "created_at": pkt_now().isoformat()}
    _fee_store_set("combined_online_payments", payments)
    _notify_admins_async(family_id, "Payment waiting for your check",
                         f"Rs. {int(float(payments[payment_id].get('total') or 0)):,} online ({method['code'].title()}), reference {reference}.",
                         tag=f"admin-pay-{payment_id}")
    return jsonify({"success": True}), 201


@app.route("/api/fees/combined-payments", methods=["GET"])
def combined_payments_collection():
    payments = sorted(_combined_payments().values(), key=lambda row: row["created_at"], reverse=True)
    pending = [row for row in payments if row["status"] == "PENDING"]
    approved = [row for row in payments if row["status"] == "APPROVED"][:10]
    if not pending and not approved:
        return jsonify([])
    families, error = fetch_all("families", {"select": "id,guardian_name"})
    if error:
        return jsonify({"error": "Could not load family names."}), 502
    names = {row["id"]: row.get("guardian_name", "") for row in families}
    return jsonify([{**row, "family_name": names.get(row["family_id"], "")}
                    for row in pending + approved])


@app.route("/api/fees/combined-payments/<payment_id>", methods=["POST"])
@_lock_test_updates
def combined_payment_review(payment_id):
    data, error = require_json_object()
    if error:
        return error
    action = data.get("action")
    if action not in ("approve", "reject"):
        return jsonify({"error": "Choose approve or reject."}), 400
    payments = _combined_payments()
    payment = payments.get(payment_id)
    if not payment:
        return jsonify({"error": "Payment not found."}), 404
    if payment["status"] == "APPROVED" and action == "approve":
        return jsonify({"success": True})
    if payment["status"] != "PENDING":
        return jsonify({"error": "Payment has already been reviewed."}), 409

    fees = load_test_fees()
    fee_by_id = {row["id"]: row for row in fees}
    included = [fee_by_id.get(charge["id"]) for charge in payment["charges"]]
    if any(row is None or row["family_id"] != payment["family_id"]
           or parse_money(row["amount"]) != charge["amount"]
           or (row["status"] != "PENDING" and row.get("combined_payment_id") != payment_id)
           for row, charge in zip(included, payment["charges"])):
        return jsonify({"error": "A test charge changed. Check the payment and contact the family."}), 409

    if payment["tuition"]:
        family_id, month = payment["family_id"], payment["month"]
        with _fee_invoice_save_lock:
            summary, invoice, error, status = _family_fee_summary_for_month(family_id, month)
            if error:
                return jsonify({"error": error}), status
            same_payment = (invoice and invoice.get("status") == "PAID"
                            and invoice.get("transaction_ref") == payment["transaction_ref"]
                            and parse_money(invoice.get("base_fee") or 0) == payment["tuition"])
            if same_payment and action == "reject":
                return jsonify({"error": "Tuition was already recorded. Finish approving this payment."}), 409
            if action == "approve" and not same_payment:
                if (parse_money(summary["balance_due"]) != payment["tuition"]
                        or summary["status"] == "VERIFICATION_PENDING"
                        or (summary["billing_mode"] == "STUDENT" and summary["status"] == "PARTIALLY_PAID")):
                    return jsonify({"error": "The tuition balance changed. Check the payment before approving."}), 409
                _, error, status = save_fee_invoice(family_id, month, None, {
                    "base_fee": payment["tuition"], "online_surcharge": payment.get("online_surcharge", 0), "status": "PAID",
                    "payment_method": payment["payment_method"], "transaction_ref": payment["transaction_ref"],
                    "paid_at": pkt_now().isoformat(), "due_date": pkt_today().isoformat(),
                }, combined_payment_id=payment_id)
                if error:
                    return jsonify({"error": error}), status
    if action == "approve":
        for row in included:
            row.update(status="PAID", paid_at=pkt_now().isoformat(),
                       payment_method=payment["payment_method"], combined_payment_id=payment_id)
        _fee_store_set("test_fees", fees)
    elif any(row.get("combined_payment_id") == payment_id for row in included):
        return jsonify({"error": "Test fees were already recorded. Finish approving this payment."}), 409
    payment["status"] = "APPROVED" if action == "approve" else "REJECTED"
    _fee_store_set("combined_online_payments", payments)
    return jsonify({"success": True})


@app.route("/api/test-fees/reminder-preview")
def test_fee_reminder_preview():
    today = pkt_today().isoformat()
    pending = [fee for fee in load_test_fees()
               if fee.get("status") == "PENDING" and
               (fee.get("due_date") or "9999-12-31") <= today and
               (fee.get("billing_month") or "9999-12") <= today[:7]]
    return jsonify(sorted(pending, key=lambda fee: fee["due_date"]))


def _parent_test_schedule(family, pricing):
    today = pkt_today().isoformat()
    registrations = {fee.get("session_id") for fee in load_test_fees()
                     if fee.get("family_id") == family["id"]}
    tuition_classes = {student.get("class_level") for student in family["students"]
                       if pricing.get(student["id"], {}).get("type") != "TEST_ONLY"}
    my_classes = {student.get("class_level") for student in family["students"]}

    def shown(row):
        mine = [c for c in row.get("classes", []) if c in my_classes] or list(my_classes)
        return [sub for sub in row.get("subjects", []) if any(sub not in _class_blocked_subjects(c) for c in mine)]

    return [{**{key: row.get(key) for key in ("id", "title", "date", "time")}, "subjects": shown(row)}
            for row in sorted(load_test_sessions(), key=lambda row: row.get("date", ""))
            if row.get("date", "") >= today and (row["id"] in registrations or
                (row.get("compulsory") and tuition_classes.intersection(row.get("classes", []))))]


def _test_fee_changes():
    data = _fee_store_get("test_fee_changes", {})
    return data if isinstance(data, dict) else {}


def _fee_in_pending_payment(fee):
    pending = _pending_combined_payment(fee.get("family_id"))
    return bool(pending and any(charge["id"] == fee.get("id") for charge in pending["charges"]))


def _fee_is_changeable(fee, session_row):
    """A parent may ask to change a test fee only while it is unpaid, not in a payment waiting for
    approval, and the test has not happened yet."""
    return bool(fee.get("status") == "PENDING" and session_row
                and session_row.get("date", "") >= pkt_today().isoformat()
                and not _fee_in_pending_payment(fee))


def _fee_change_quote(fee, session_row, subjects, class_level):
    """New amount if only `subjects` are kept. Returns (amount, error)."""
    packages = session_row.get("packages")
    audience = fee.get("audience") or "member"
    if packages:
        key = "TUITION_TEST" if audience == "member" else "TEST_ONLY"
        full = packages["tuition_test_price"] if audience == "member" else packages["test_only_price"]
        if set(subjects) == set(fee.get("subjects") or []):
            return fee.get("amount"), None
        if not packages.get("allow_pick") or packages.get("mode") != "PACKAGES" or float(fee.get("amount") or 0) != float(full):
            return None, "This test is priced as a package. Please ask the academy to change the subjects."
        picked = _picked_package_fee(session_row, key, subjects, class_level)
        return (picked if picked is not None else full), None
    result = fee_plan.compute_test_fee(load_test_prices(), date.fromisoformat(session_row["date"]), audience,
                                       subjects, class_level)
    if not result.get("ok"):
        return None, result.get("error") or "Could not price those subjects."
    return result["fee"], None


def _parent_test_fees(family_id):
    """Test fee lines visible to a parent (never exposes the internal compulsory flag)."""
    current = fee_plan.month_key(pkt_today())
    sessions = {row["id"]: row for row in load_test_sessions()}
    changes = _test_fee_changes()
    visible = []
    for fee in load_test_fees():
        if fee.get("family_id") != family_id or fee.get("status") == "WAIVED":
            continue
        if str(fee.get("billing_month") or "") > current:
            continue
        session_row = sessions.get(fee.get("session_id"))
        changeable = _fee_is_changeable(fee, session_row)
        packages = (session_row or {}).get("packages")
        change = changes.get(fee.get("id"))
        visible.append({
            "id": fee.get("id"),
            "session_id": fee.get("session_id"),
            "student_id": fee.get("student_id"),
            "billing_month": fee.get("billing_month"),
            "title": fee.get("title"),
            "student_name": fee.get("student_name"),
            "subjects": fee.get("subjects") or [],
            "amount": fee.get("amount"),
            "due_date": fee.get("due_date"),
            "status": fee.get("status"),
            "can_change": changeable,
            "can_pick_subjects": bool(changeable and len(fee.get("subjects") or []) > 1
                                      and (not packages or (packages.get("allow_pick") and packages.get("mode") == "PACKAGES"))),
            "change_request": ({k: change.get(k) for k in ("action", "subjects", "new_amount", "status", "decline_note")}
                               if change and change.get("status") in ("PENDING", "DECLINED") else None),
        })
    return sorted(visible, key=lambda f: f.get("due_date") or "")


@app.route("/api/parent/test-fee/<fee_id>/change", methods=["POST", "DELETE"])
def parent_test_fee_change(fee_id):
    family_id, error = _require_parent_family_id()
    if error:
        return error
    if not family_id:
        return jsonify({"error": "Parent login required."}), 401
    with _fee_store_lock:
        fee = next((f for f in load_test_fees() if f.get("id") == fee_id and f.get("family_id") == family_id), None)
        if not fee:
            return jsonify({"error": "Test fee not found."}), 404
        session_row = next((row for row in load_test_sessions() if row["id"] == fee.get("session_id")), None)
        changes = _test_fee_changes()
        if request.method == "DELETE":
            if changes.get(fee_id, {}).get("status") != "PENDING":
                return jsonify({"error": "There is no waiting request to withdraw."}), 404
            changes.pop(fee_id)
            _fee_store_set("test_fee_changes", changes)
            return jsonify({"success": True})
        if not _fee_is_changeable(fee, session_row):
            return jsonify({"error": "This fee can no longer be changed here. Please contact the academy."}), 409
        data, json_err = require_json_object()
        if json_err:
            return json_err
        action = data.get("action")
        if action not in ("subjects", "skip"):
            return jsonify({"error": "Choose which subjects to keep, or that your child is not sitting the test."}), 400
        record = {"fee_id": fee_id, "session_id": fee["session_id"], "session_title": (session_row or {}).get("title", ""),
                  "family_id": family_id, "student_id": fee.get("student_id"), "student_name": fee.get("student_name"),
                  "old_subjects": fee.get("subjects") or [], "old_amount": fee.get("amount"),
                  "action": action, "status": "PENDING", "sent_at": pkt_now().isoformat()}
        if action == "subjects":
            chosen = data.get("subjects")
            if (not isinstance(chosen, list) or not chosen or any(not isinstance(item, str) for item in chosen)
                    or not set(chosen).issubset(fee.get("subjects") or [])):
                return jsonify({"error": "Choose at least one of the subjects on this fee."}), 400
            chosen = [item for item in fee["subjects"] if item in chosen]
            if set(chosen) == set(fee["subjects"]):
                return jsonify({"error": "All subjects are still ticked. Untick one, or choose not to sit the test."}), 400
            student = _fetch_student_with_family(fee.get("student_id"))
            if not student or student.get("family_id") != family_id:
                return jsonify({"error": "Student not found."}), 404
            amount, quote_error = _fee_change_quote(fee, session_row, chosen, student.get("class_level"))
            if quote_error:
                return jsonify({"error": quote_error}), 409
            record.update(subjects=chosen, new_amount=amount, class_level=student.get("class_level"))
            if data.get("preview") is True:
                return jsonify({"preview": True, "subjects": chosen, "new_amount": amount, "old_amount": fee.get("amount")})
        elif data.get("preview") is True:
            return jsonify({"preview": True, "new_amount": 0, "old_amount": fee.get("amount")})
        earlier = changes.get(fee_id) or {}
        _fee_store_set("test_fee_changes", {**changes, fee_id: record})
    if not (earlier.get("status") == "PENDING" and earlier.get("action") == record["action"]
            and earlier.get("subjects") == record.get("subjects")):
        what = (f"{record['student_name']} is not sitting {record['session_title'] or 'the test'} (fee Rs. {int(float(record['old_amount'] or 0)):,} would be removed)."
                if action == "skip" else
                f"{record['student_name']} wants only {', '.join(record['subjects'])} for {record['session_title'] or 'the test'} "
                f"(Rs. {int(float(record['old_amount'] or 0)):,} becomes Rs. {int(float(record['new_amount'] or 0)):,}).")
        _notify_admins_async(family_id, "Test fee change request", what, tag=f"admin-feechange-{fee_id}")
    return jsonify({"success": True, "request": record})


@app.route("/api/test-fee-changes", methods=["GET"])
def list_test_fee_changes():
    rows = sorted(_test_fee_changes().values(), key=lambda row: row.get("sent_at") or "", reverse=True)
    return jsonify(rows)


@app.route("/api/test-fee-changes/<fee_id>/review", methods=["POST"])
@_lock_test_updates
def review_test_fee_change(fee_id):
    data, json_err = require_json_object()
    if json_err:
        return json_err
    action = data.get("action")
    if action not in ("approve", "decline"):
        return jsonify({"error": "Choose approve or decline."}), 400
    changes = _test_fee_changes()
    change = changes.get(fee_id)
    if not change:
        return jsonify({"error": "Request not found."}), 404
    if change.get("status") != "PENDING":
        return jsonify({"request": change})
    fees = load_test_fees()
    fee = next((f for f in fees if f.get("id") == fee_id), None)
    if action == "approve":
        session_row = next((row for row in load_test_sessions() if row["id"] == change.get("session_id")), None)
        if not fee or not _fee_is_changeable(fee, session_row):
            return jsonify({"error": "The fee was paid, removed or is in a payment waiting for approval, or the test has passed. Decline this request or sort the fee out first."}), 409
        if change["action"] == "skip":
            fee.update(status="WAIVED", waived_reason="Parent will not sit this test (approved)",
                       waived_at=pkt_now().isoformat())
        else:
            amount, quote_error = _fee_change_quote(fee, session_row, change["subjects"], change.get("class_level"))
            if quote_error:
                return jsonify({"error": quote_error}), 409
            fee.update(subjects=change["subjects"], amount=amount, status="PENDING" if amount else "WAIVED")
        _fee_store_set("test_fees", fees)
        change.update(status="APPROVED", reviewed_at=pkt_now().isoformat())
    else:
        note = parse_text(data.get("note", ""), "Note", required=False, max_len=200) if isinstance(data.get("note", ""), str) else ""
        change.update(status="DECLINED", reviewed_at=pkt_now().isoformat(), decline_note=note)
    _fee_store_set("test_fee_changes", {**changes, fee_id: change})
    _notify_test_fee_change(change, fee)
    return jsonify({"request": change})


def _notify_test_fee_change(change, fee):
    who = change.get("student_name") or "your child"
    test = change.get("session_title") or "the test"
    if change["status"] == "APPROVED" and change["action"] == "skip":
        title, body = "Test fee removed", f"{who} is not sitting {test}. The fee is removed."
    elif change["status"] == "APPROVED":
        title = "Test fee updated"
        body = f"{test} for {who} is now Rs. {int(float((fee or {}).get('amount') or 0)):,} for {', '.join(change['subjects'])}."
    else:
        title = "Test fee change not approved"
        body = f"The academy kept the original fee for {who}. " + (change.get("decline_note") or "Please contact the office for details.")
    family_id = change.get("family_id")

    def _send():
        try:
            send_push_to_family(family_id, title, body, url="/parent", tag=f"tfc-{change.get('fee_id')}")
        except Exception:
            logging.exception("Could not send test fee change notification")

    if app.config.get("TESTING"):
        _send()
    else:
        threading.Thread(target=_send, daemon=True).start()


if __name__ == "__main__":
    # In local dev, only start background push reminder loops if explicitly enabled
    # (production Render/Gunicorn starts them automatically above).
    if os.environ.get("ENABLE_LOCAL_REMINDERS") == "1" and (os.environ.get("WERKZEUG_RUN_MAIN") == "true" or not app.debug):
        _start_auto_reminder_worker()
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), debug=os.environ.get("FLASK_DEBUG", "1") == "1")
