"""Local web server (127.0.0.1 only): serves the UI and a small JSON API.
Server mode for friends (multi.py) reuses BaseHandler and the mapping routes below."""
import json
import os
import threading
import time
import traceback
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import matcher, scanner
from .config import (MAPPINGS_PATH, RESULTS_PATH, edit_mappings, load_config, load_mappings,
                     public_config, update_config)
from .henrik import HenrikClient
from .twitch import TwitchClient
from .util import WEB_DIR, ConfigError, HttpError, read_json, write_json

STATIC = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/app.css": ("app.css", "text/css; charset=utf-8"),
}
CSP = ("default-src 'self'; img-src 'self' https: data:; style-src 'self'; script-src 'self'; "
       "connect-src 'self'; frame-src https://player.twitch.tv; frame-ancestors 'none'; base-uri 'none'")
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")


class App:
    mappings_path = MAPPINGS_PATH

    def __init__(self, demo=False):
        self.lock = threading.Lock()
        self.demo = demo
        self.status = {"running": False, "phase": "Idle", "done": 0, "total": 0,
                       "log": [], "error": "", "last_scan": 0}
        if demo:
            from .demo import demo_results
            self.results = demo_results()
        else:
            self.results = read_json(RESULTS_PATH, None)
        threading.Thread(target=self._watch_loop, daemon=True).start()

    def log(self, msg):
        line = f"{time.strftime('%H:%M:%S')}  {msg}"
        print(line, flush=True)
        with self.lock:
            self.status["log"] = (self.status["log"] + [line])[-300:]

    def progress(self, phase, done=0, total=0):
        with self.lock:
            self.status.update(phase=phase, done=done, total=total)

    def snapshot(self):
        with self.lock:
            status = dict(self.status, log=list(self.status["log"]))
            results_at = (self.results or {}).get("generated_at")
        return {"status": status, "results_at": results_at, "mode": "local",
                "config": public_config(load_config()), "demo": self.demo}

    def start_scan(self, notify=False):
        with self.lock:
            if self.status["running"]:
                return False
            self.status.update(running=True, phase="Starting", done=0, total=0, error="", log=[])
        threading.Thread(target=self._scan, args=(notify,), daemon=True).start()
        return True

    def _scan(self, notify):
        cfg = load_config()
        caches = scanner.Caches()
        error = ""
        try:
            henrik = HenrikClient(cfg["henrik_api_key"], self.log)
            twitch = TwitchClient(cfg["twitch_client_id"], cfg["twitch_client_secret"], self.log)
            mappings = load_mappings()
            prev = self.results
            res = scanner.scan(cfg, henrik, twitch, caches, mappings, self.progress, self.log)
            write_json(RESULTS_PATH, res)
            with self.lock:
                self.results = res
            st = res["stats"]
            self.log(f"Done: {st['clips']} clips from {st['streamers']} streamer(s) "
                     f"in {st['with_streamers']}/{st['matches']} matches")
            if notify and cfg["discord_webhook_url"]:
                fresh = scanner.new_events(prev, res)
                try:
                    sent = scanner.notify_discord(cfg["discord_webhook_url"], fresh, cfg, mappings["delays"])
                    if sent:
                        self.log(f"Sent {sent} new clip(s) to Discord")
                except HttpError as e:
                    self.log(f"Discord notification failed: {e}")
        except ConfigError as e:
            error = str(e)
        except HttpError as e:
            error = f"API error: {e}"
        except Exception as e:  # keep the server alive, show the problem in the UI
            traceback.print_exc()
            error = f"Unexpected error: {e!r}"
        finally:
            caches.save()
            if error:
                self.log(error)
            with self.lock:
                self.status.update(running=False, phase="Idle", done=0, total=0, error=error,
                                   last_scan=int(time.time() * 1000))

    def _watch_loop(self):
        while True:
            time.sleep(30)
            cfg = load_config()
            every = cfg["watch_interval_minutes"]
            if self.demo or every <= 0 or not cfg["riot_id"]:
                continue
            with self.lock:
                due = (not self.status["running"]
                       and time.time() * 1000 - self.status["last_scan"] >= every * 60_000)
            if due:
                self.start_scan(notify=True)


# ---------------------------------------------------------------- shared POST routes
# `ctx` is anything with .mappings_path: the local App, or a logged-in friend in server mode.

def clean_login(value):
    v = str(value or "").strip().lower()
    if "twitch.tv/" in v:
        v = v.split("twitch.tv/", 1)[1]
    v = v.strip("/@ ").split("/")[0].split("?")[0]
    if not matcher.LOGIN_RE.match(v):
        raise ValueError("That doesn't look like a Twitch username.")
    return v


def _puuid(body):
    p = str(body.get("puuid") or "")
    if not p:
        raise ValueError("missing puuid")
    return p


def r_link(ctx, body):
    puuid, login = _puuid(body), clean_login(body.get("login"))

    def fn(m):
        m["links"][puuid] = {"login": login, "riot": str(body.get("riot") or "")[:40]}
        if login in m["rejected"].get(puuid, []):
            m["rejected"][puuid].remove(login)
    return edit_mappings(fn, ctx.mappings_path)


def r_unlink(ctx, body):
    puuid = _puuid(body)
    return edit_mappings(lambda m: m["links"].pop(puuid, None), ctx.mappings_path)


def r_reject(ctx, body):
    puuid, login = _puuid(body), clean_login(body.get("login"))

    def fn(m):
        rejected = m["rejected"].setdefault(puuid, [])
        if login not in rejected:
            rejected.append(login)
        if (m["links"].get(puuid) or {}).get("login") == login:
            m["links"].pop(puuid)
    return edit_mappings(fn, ctx.mappings_path)


def r_delay(ctx, body):
    login = clean_login(body.get("login"))
    seconds = max(-600.0, min(900.0, float(body.get("seconds") or 0)))

    def fn(m):
        if abs(seconds) < 0.5:
            m["delays"].pop(login, None)
        else:
            m["delays"][login] = round(seconds, 1)
    return edit_mappings(fn, ctx.mappings_path)


MAPPING_ROUTES = {"/api/link": r_link, "/api/unlink": r_unlink, "/api/reject": r_reject, "/api/delay": r_delay}


def r_config(app, body):
    changes = {k: v for k, v in body.items() if k != "clear"}
    return public_config(update_config(changes, clear=body.get("clear") or ()))


def r_scan(app, body):
    if app.demo:
        raise ValueError("Demo mode: restart without --demo to scan for real.")
    return {"started": app.start_scan()}


POST_ROUTES = dict(MAPPING_ROUTES, **{"/api/config": r_config, "/api/scan": r_scan})


# ---------------------------------------------------------------- http

class BaseHandler(BaseHTTPRequestHandler):
    server_version = "POVFinder"
    allowed_hosts = LOCAL_HOSTS

    def log_message(self, fmt, *args):
        pass

    def host_ok(self):
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower()
        return host in self.allowed_hosts

    def send(self, code, body, ctype="application/json; charset=utf-8", headers=()):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.send_header("Content-Security-Policy", CSP)
        for name, value in headers:
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(data)

    def send_static(self, path):
        name, ctype = STATIC[path]
        try:
            with open(os.path.join(WEB_DIR, name), "rb") as f:
                return self.send(200, f.read(), ctype)
        except OSError:
            return self.send(404, {"error": f"missing web/{name}"})

    def json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(min(length, 1_000_000)) or b"{}") if length else {}
        if not isinstance(body, dict):
            raise ValueError("expected a JSON object")
        return body

    def post_allowed(self):
        # The custom header can't be sent cross-site without a CORS preflight we never answer,
        # so other websites can't drive this API from your browser.
        return self.host_ok() and self.headers.get("X-POV") == "1"


class Handler(BaseHandler):
    def do_GET(self):
        if not self.host_ok():
            return self.send(403, {"error": "Open http://localhost instead."})
        path = urlparse(self.path).path
        if path in STATIC:
            return self.send_static(path)
        if path == "/api/state":
            return self.send(200, self.server.app.snapshot())
        if path == "/api/results":
            return self.send(200, {"results": self.server.app.results, "mappings": load_mappings()})
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        if not self.post_allowed():
            return self.send(403, {"error": "forbidden"})
        route = POST_ROUTES.get(urlparse(self.path).path)
        if not route:
            return self.send(404, {"error": "not found"})
        try:
            return self.send(200, route(self.server.app, self.json_body()))
        except (ValueError, TypeError) as e:
            return self.send(400, {"error": str(e)})


def serve(port=8765, open_browser=True, demo=False):
    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    httpd.daemon_threads = True
    httpd.app = App(demo=demo)
    url = f"http://localhost:{port}/"
    print(f"POV Finder is running at {url}  (close this window or press Ctrl+C to stop)")
    if open_browser:
        threading.Timer(0.8, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
