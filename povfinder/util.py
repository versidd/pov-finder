"""Shared helpers: paths, JSON files, time parsing, HTTP with retries, a tiny disk cache."""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(APP_DIR, "data")
CACHE_DIR = os.path.join(DATA_DIR, "cache")
WEB_DIR = os.path.join(APP_DIR, "web")

USER_AGENT = "pov-finder/1.0 (personal use)"
_io_lock = threading.Lock()


class ConfigError(Exception):
    """Something the user has to fix (missing key, bad Riot ID, ...)."""


class HttpError(Exception):
    def __init__(self, status, message):
        super().__init__(f"HTTP {status}: {message}" if status else str(message))
        self.status = status


# ---------------------------------------------------------------- files

def read_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, obj, pretty=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    with _io_lock:
        with open(tmp, "w", encoding="utf-8") as f:
            if pretty:
                json.dump(obj, f, ensure_ascii=False, indent=2)
            else:
                json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, path)


# ---------------------------------------------------------------- time

_ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:\.(\d+))?(Z|[+-]\d{2}:?\d{2})?$")
_DUR_RE = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")


def parse_iso_ms(value):
    """'2026-11-20T18:04:05.123Z' -> epoch milliseconds (0 if unparseable)."""
    m = _ISO_RE.match((value or "").strip())
    if not m:
        return 0
    date, clock, frac, tz = m.groups()
    dt = datetime.strptime(f"{date}T{clock}", "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    offset = 0
    if tz and tz != "Z":
        sign = 1 if tz[0] == "+" else -1
        offset = sign * (int(tz[1:3]) * 3600 + int(tz[-2:]) * 60)
    millis = int((frac or "0")[:3].ljust(3, "0"))
    return int(dt.timestamp() - offset) * 1000 + millis


def parse_duration(value):
    """Twitch duration '3h8m33s' -> seconds."""
    m = _DUR_RE.match((value or "").strip())
    if not m:
        return 0
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s


def iso_utc(ms):
    """Epoch milliseconds -> '2026-11-25T06:49:49Z' (RFC 3339, what Twitch expects)."""
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def twitch_t(seconds):
    """Seconds -> Twitch '?t=' format, e.g. 1h2m3s."""
    seconds = max(0, int(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}h{m}m{s}s"


# ---------------------------------------------------------------- http

def _wait_seconds(headers, attempt):
    for name in ("Retry-After", "X-RateLimit-Reset", "Ratelimit-Reset"):
        raw = headers.get(name) if headers else None
        if not raw:
            continue
        try:
            n = float(raw)
        except ValueError:
            continue
        if n > 1e9:  # epoch timestamp rather than a delay
            n -= time.time()
        return max(1.0, min(n + 0.5, 90.0))
    return min(2.0 * 2 ** attempt, 30.0)


def _error_message(raw):
    try:
        j = json.loads(raw)
    except ValueError:
        return (raw or b"")[:200].decode("utf-8", "replace")
    if isinstance(j, dict):
        if j.get("message"):
            return str(j["message"])
        errs = j.get("errors")
        if isinstance(errs, list) and errs and isinstance(errs[0], dict):
            return str(errs[0].get("message") or errs[0].get("details") or errs[0])
        if j.get("error"):
            return str(j["error"])
    return str(j)[:200]


def request_json(method, url, headers=None, params=None, data=None, form=None,
                 timeout=30, retries=4, on_wait=None):
    """HTTP request returning parsed JSON. Retries 429/5xx/network errors with backoff."""
    if params:
        query = urllib.parse.urlencode(params, doseq=True, quote_via=urllib.parse.quote)  # spaces -> %20
        url += ("&" if "?" in url else "?") + query
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    hdrs.update(headers or {})
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        hdrs["Content-Type"] = "application/json"
    elif form is not None:
        body = urllib.parse.urlencode(form).encode()
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"

    attempt = 0
    while True:
        req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                return json.loads(raw) if raw.strip() else None
        except urllib.error.HTTPError as e:
            raw = e.read()
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                wait = _wait_seconds(e.headers, attempt)
                if on_wait:
                    on_wait(wait, e.code)
                time.sleep(wait)
                attempt += 1
                continue
            raise HttpError(e.code, _error_message(raw) or e.reason) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt < retries:
                time.sleep(min(2 ** attempt, 10))
                attempt += 1
                continue
            raise HttpError(0, f"network error: {getattr(e, 'reason', e)}") from None


# ---------------------------------------------------------------- cache

MISSING = object()


class DiskCache:
    """JSON-file cache with per-entry timestamps. persist=False keeps it in memory (tests)."""

    def __init__(self, name, max_age=None, persist=True):
        self.path = os.path.join(CACHE_DIR, name + ".json") if persist else None
        self._lock = threading.Lock()
        self._data = read_json(self.path, {}) if self.path else {}
        self._dirty = False
        if max_age:
            cutoff = time.time() - max_age
            stale = [k for k, e in self._data.items() if e.get("t", 0) < cutoff]
            for k in stale:
                del self._data[k]
            self._dirty = bool(stale)

    def get(self, key, ttl=None):
        with self._lock:
            entry = self._data.get(key)
        if entry is None or (ttl is not None and time.time() - entry["t"] > ttl):
            return MISSING
        return entry["v"]

    def set(self, key, value):
        with self._lock:
            self._data[key] = {"t": time.time(), "v": value}
            self._dirty = True

    def values(self):
        with self._lock:
            return [e["v"] for e in self._data.values()]

    def save(self):
        if not self.path:
            return
        with self._lock:
            if not self._dirty:
                return
            snapshot = dict(self._data)
            self._dirty = False
        write_json(self.path, snapshot)
