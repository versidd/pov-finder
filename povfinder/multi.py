"""Server mode: one instance shared with friends (invite links, per-friend profiles, a scan queue).

Configured only through environment variables (see deploy/povfinder.env.example), so the API keys
never appear in the web page. Run with:  python run.py --server
"""
import os
import threading
import time
import traceback
from collections import deque
from http.cookies import SimpleCookie
from http.server import ThreadingHTTPServer
from urllib.parse import urlparse

from . import scanner, util
from .accounts import Accounts
from .config import DEFAULTS, PROFILE_KEYS, coerce_profile, load_mappings
from .henrik import HenrikClient
from .server import LOCAL_HOSTS, MAPPING_ROUTES, STATIC, BaseHandler
from .twitch import TwitchClient
from .util import ConfigError, HttpError, read_json, write_json

COOKIE = "pov_session"


def load_settings(env=None):
    env = os.environ if env is None else env
    s = {
        "henrik_api_key": env.get("POV_HENRIK_API_KEY", "").strip(),
        "twitch_client_id": env.get("POV_TWITCH_CLIENT_ID", "").strip(),
        "twitch_client_secret": env.get("POV_TWITCH_CLIENT_SECRET", "").strip(),
        "public_host": env.get("POV_PUBLIC_HOST", "").strip().lower().removeprefix("https://").strip("/"),
        "port": int(env.get("POV_PORT") or 8765),
        "data_dir": env.get("POV_DATA_DIR") or util.DATA_DIR,
        "cooldown": int(env.get("POV_SCAN_COOLDOWN") or 120),
        "caps": {"lookback_days": int(env.get("POV_MAX_LOOKBACK_DAYS") or 14),
                 "max_matches": int(env.get("POV_MAX_MATCHES") or 40)},
    }
    missing = [k for k in ("POV_HENRIK_API_KEY", "POV_TWITCH_CLIENT_ID", "POV_TWITCH_CLIENT_SECRET")
               if not env.get(k, "").strip()]
    return s, missing


def base_url(settings):
    return f"https://{settings['public_host']}" if settings["public_host"] else f"http://localhost:{settings['port']}"


class Friend:
    """Paths + profile for one logged-in friend. Also the `ctx` for the shared mapping routes."""

    def __init__(self, data_dir, uid, user):
        self.uid, self.user = uid, user
        self.dir = os.path.join(data_dir, "users", uid)
        self.mappings_path = os.path.join(self.dir, "mappings.json")
        self.results_path = os.path.join(self.dir, "results.json")
        self.profile_path = os.path.join(self.dir, "profile.json")

    def profile(self, caps):
        base = {k: DEFAULTS[k] for k in PROFILE_KEYS}
        return coerce_profile(base, read_json(self.profile_path, {}), caps)


class ScanQueue:
    """One scan at a time for everyone (the API keys are shared), one queued scan per friend."""

    def __init__(self, run, cooldown):
        self.run, self.cooldown = run, cooldown
        self.cond = threading.Condition()
        self.waiting = deque()
        self.current = None
        self.status = {}
        threading.Thread(target=self._worker, daemon=True).start()

    def _st(self, uid):
        return self.status.setdefault(uid, {"running": False, "queued": False, "phase": "Idle", "done": 0,
                                            "total": 0, "log": [], "error": "", "last_scan": 0})

    def enqueue(self, uid):
        with self.cond:
            st = self._st(uid)
            if st["running"] or st["queued"]:
                return False, "Your scan is already queued or running."
            wait = self.cooldown - (time.time() - st["last_scan"] / 1000)
            if wait > 0:
                return False, f"Please wait {int(wait) + 1}s before scanning again."
            st.update(queued=True, error="", log=[], phase="Waiting in queue", done=0, total=0)
            self.waiting.append(uid)
            self.cond.notify()
            return True, ""

    def snapshot(self, uid):
        with self.cond:
            st = dict(self._st(uid))
            st["log"] = list(st["log"])
            pos = list(self.waiting).index(uid) + 1 if uid in self.waiting else 0
            if pos:
                st["phase"] = f"Waiting in queue (#{pos})"
            st["running"] = st["running"] or st["queued"]  # the UI only knows "busy"
            st["position"] = pos
            return st

    def overview(self):
        with self.cond:
            return {"running": self.current, "waiting": list(self.waiting)}

    def _worker(self):
        while True:
            with self.cond:
                while not self.waiting:
                    self.cond.wait()
                uid = self.waiting.popleft()
                self.current = uid
                st = self._st(uid)
                st.update(queued=False, running=True, phase="Starting")

            def progress(phase, done=0, total=0):
                with self.cond:
                    st.update(phase=phase, done=done, total=total)

            def log(msg):
                line = f"{time.strftime('%H:%M:%S')}  {msg}"
                print(f"[{uid}] {line}", flush=True)
                with self.cond:
                    st["log"] = (st["log"] + [line])[-300:]

            error = self.run(uid, progress, log)
            with self.cond:
                now = time.time() * 1000
                # failed scans only cost a short wait, successful ones the full cooldown
                last = now if not error else now - max(self.cooldown - 15, 0) * 1000
                st.update(running=False, phase="Idle", done=0, total=0, error=error, last_scan=last)
                self.current = None


class ServerApp:
    def __init__(self, settings):
        self.s = settings
        self.data_dir = settings["data_dir"]
        util.CACHE_DIR = os.path.join(self.data_dir, "cache")  # cache shared by everyone
        self.accounts = Accounts(os.path.join(self.data_dir, "server"))
        self.queue = ScanQueue(self._run_scan, settings["cooldown"])
        self.results_at = {}

    def friend(self, uid, user=None):
        return Friend(self.data_dir, uid, user or self.accounts.users.get(uid, {}))

    def scan_config(self, friend):
        cfg = dict(DEFAULTS)
        cfg.update(friend.profile(self.s["caps"]))
        cfg.update(henrik_api_key=self.s["henrik_api_key"], twitch_client_id=self.s["twitch_client_id"],
                   twitch_client_secret=self.s["twitch_client_secret"], watch_interval_minutes=0,
                   discord_webhook_url="")
        return cfg

    def _run_scan(self, uid, progress, log):
        friend = self.friend(uid)
        caches = scanner.Caches()
        try:
            cfg = self.scan_config(friend)
            henrik = HenrikClient(cfg["henrik_api_key"], log)
            twitch = TwitchClient(cfg["twitch_client_id"], cfg["twitch_client_secret"], log)
            res = scanner.scan(cfg, henrik, twitch, caches, load_mappings(friend.mappings_path), progress, log)
            write_json(friend.results_path, res)
            self.results_at[uid] = res["generated_at"]
            st = res["stats"]
            log(f"Done: {st['clips']} clips from {st['streamers']} streamer(s) "
                f"in {st['with_streamers']}/{st['matches']} matches")
            return ""
        except ConfigError as e:
            log(str(e))
            return str(e)
        except HttpError as e:
            log(f"API error: {e}")
            return f"API error: {e}"
        except Exception as e:
            traceback.print_exc()
            return f"Unexpected error: {e!r}"
        finally:
            caches.save()

    def results_time(self, friend):
        if friend.uid not in self.results_at:
            self.results_at[friend.uid] = (read_json(friend.results_path, None) or {}).get("generated_at")
        return self.results_at[friend.uid]

    def state(self, friend):
        config = dict(friend.profile(self.s["caps"]), limits=self.s["caps"], watch_interval_minutes=0,
                      secrets_set={})
        return {"status": self.queue.snapshot(friend.uid), "results_at": self.results_time(friend),
                "mode": "server", "demo": False, "config": config,
                "user": {"name": friend.user.get("name", ""), "admin": bool(friend.user.get("admin"))}}

    def admin_overview(self):
        out = self.accounts.overview()
        q = self.queue.overview()
        names = {u["uid"]: u["name"] for u in out["users"]}
        out["queue"] = {"running": names.get(q["running"]), "waiting": [names.get(u, u) for u in q["waiting"]]}
        out["cooldown"] = self.s["cooldown"]
        out["limits"] = self.s["caps"]
        return out


# ---------------------------------------------------------------- routes (logged-in friend)

def r_config(app, friend, body):
    profile = coerce_profile(friend.profile(app.s["caps"]), body, app.s["caps"])
    write_json(friend.profile_path, profile, pretty=True)
    return dict(profile, limits=app.s["caps"], watch_interval_minutes=0, secrets_set={})


def r_scan(app, friend, body):
    if not friend.profile(app.s["caps"])["riot_id"]:
        raise ValueError("Add your Riot ID in Settings first.")
    ok, message = app.queue.enqueue(friend.uid)
    return {"started": ok, "message": message}


def _uid(body):
    return str(body.get("uid") or "")


ADMIN_ROUTES = {
    "/api/admin/invite": lambda app, b: {"link": f"{base_url(app.s)}/join/"
                                                  f"{app.accounts.create_invite(str(b.get('name') or ''), bool(b.get('admin')))[0]}"},
    "/api/admin/login_link": lambda app, b: {"link": f"{base_url(app.s)}/join/"
                                                      f"{app.accounts.create_invite('', uid=_uid(b))[0]}"},
    "/api/admin/revoke": lambda app, b: app.accounts.revoke_user(_uid(b)) or app.admin_overview(),
    "/api/admin/restore": lambda app, b: app.accounts.restore_user(_uid(b)) or app.admin_overview(),
    "/api/admin/revoke_invite": lambda app, b: app.accounts.revoke_invite(str(b.get("id") or "")) or app.admin_overview(),
}

LOCKED_PAGE = b"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>POV Finder</title>
<link rel="stylesheet" href="/app.css"></head><body><main class="locked"><div class="card">
<h2>POV Finder</h2><p class="muted">This instance is invite-only. Ask its owner for an invite link.</p>
</div></main></body></html>"""
BAD_INVITE_PAGE = LOCKED_PAGE.replace(b"This instance is invite-only. Ask its owner for an invite link.",
                                      b"This invite link is invalid or was already used. Ask for a new one.")


class MultiHandler(BaseHandler):
    @property
    def app(self):
        return self.server.app

    def host_ok(self):
        self.allowed_hosts = LOCAL_HOSTS + ((self.app.s["public_host"],) if self.app.s["public_host"] else ())
        return super().host_ok()

    def _token(self):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get("Cookie") or "")
        except Exception:
            return ""
        return cookie[COOKIE].value if COOKIE in cookie else ""

    def _friend(self):
        uid, user = self.app.accounts.user_for(self._token())
        return self.app.friend(uid, user) if uid else None

    def _cookie(self, token, max_age):
        local = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]").lower() in LOCAL_HOSTS
        return f"{COOKIE}={token}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Lax" + ("" if local else "; Secure")

    def do_GET(self):
        if not self.host_ok():
            return self.send(403, {"error": "unknown host"})
        path = urlparse(self.path).path
        if path.startswith("/join/"):
            redeemed = self.app.accounts.redeem(path[len("/join/"):])
            if not redeemed:
                return self.send(403, BAD_INVITE_PAGE, "text/html; charset=utf-8")
            uid, token = redeemed
            print(f"[{uid}] logged in with an invite link", flush=True)
            return self.send(302, b"", "text/plain", headers=[("Location", "/"),
                                                               ("Set-Cookie", self._cookie(token, 31536000))])
        if path in ("/app.js", "/app.css"):
            return self.send_static(path)
        friend = self._friend()
        if path == "/":
            return self.send_static("/") if friend else self.send(200, LOCKED_PAGE, "text/html; charset=utf-8")
        if not friend:
            return self.send(401, {"error": "Not logged in. Open your invite link again or ask for a new one."})
        if path == "/api/state":
            return self.send(200, self.app.state(friend))
        if path == "/api/results":
            return self.send(200, {"results": read_json(friend.results_path, None),
                                   "mappings": load_mappings(friend.mappings_path)})
        if path == "/api/admin":
            if not friend.user.get("admin"):
                return self.send(403, {"error": "admins only"})
            return self.send(200, self.app.admin_overview())
        return self.send(404, {"error": "not found"})

    def do_POST(self):
        if not self.post_allowed():
            return self.send(403, {"error": "forbidden"})
        friend = self._friend()
        if not friend:
            return self.send(401, {"error": "Not logged in. Open your invite link again or ask for a new one."})
        path = urlparse(self.path).path
        try:
            body = self.json_body()
            if path == "/api/logout":
                self.app.accounts.logout(self._token())
                return self.send(200, {"ok": True}, headers=[("Set-Cookie", self._cookie("", 0))])
            if path == "/api/config":
                return self.send(200, r_config(self.app, friend, body))
            if path == "/api/scan":
                return self.send(200, r_scan(self.app, friend, body))
            if path in MAPPING_ROUTES:
                return self.send(200, MAPPING_ROUTES[path](friend, body))
            if path in ADMIN_ROUTES:
                if not friend.user.get("admin"):
                    return self.send(403, {"error": "admins only"})
                return self.send(200, ADMIN_ROUTES[path](self.app, body))
            return self.send(404, {"error": "not found"})
        except (ValueError, TypeError) as e:
            return self.send(400, {"error": str(e)})


def new_admin_link(settings):
    accounts = Accounts(os.path.join(settings["data_dir"], "server"))
    code, _ = accounts.create_invite("admin", admin=True)
    return f"{base_url(settings)}/join/{code}"


def serve_multi(settings):
    app = ServerApp(settings)
    if not app.accounts.has_admin():
        code, _ = app.accounts.create_invite("admin", admin=True)
        print("No admin yet. Open this one-time link to become the admin:", flush=True)
        print(f"   {base_url(settings)}/join/{code}", flush=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", settings["port"]), MultiHandler)
    httpd.daemon_threads = True
    httpd.app = app
    print(f"POV Finder server mode on 127.0.0.1:{settings['port']} -> {base_url(settings)}", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
