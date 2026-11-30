"""Official Twitch Helix API with an app access token (register an app at dev.twitch.tv/console)."""
import threading
import time

from .util import ConfigError, HttpError, iso_utc, parse_duration, parse_iso_ms, request_json

API = "https://api.twitch.tv/helix"
TOKEN_URL = "https://id.twitch.tv/oauth2/token"


class TwitchClient:
    def __init__(self, client_id, client_secret, log=lambda msg: None):
        self.client_id = (client_id or "").strip()
        self.secret = (client_secret or "").strip()
        self.log = log
        if not (self.client_id and self.secret):
            raise ConfigError("Add your Twitch Client ID and Client Secret in Settings.")
        self._token = None
        self._token_exp = 0
        self._lock = threading.Lock()

    def _access_token(self):
        with self._lock:
            if self._token and time.time() < self._token_exp - 60:
                return self._token
            try:
                res = request_json("POST", TOKEN_URL, form={
                    "client_id": self.client_id,
                    "client_secret": self.secret,
                    "grant_type": "client_credentials",
                })
            except HttpError as e:
                if e.status in (400, 401, 403):
                    raise ConfigError(f"Twitch rejected the Client ID/Secret ({e}).") from None
                raise
            self._token = res["access_token"]
            self._token_exp = time.time() + int(res.get("expires_in") or 3600)
            return self._token

    def _get(self, path, params):
        for attempt in range(2):
            headers = {"Client-Id": self.client_id, "Authorization": "Bearer " + self._access_token()}
            try:
                return request_json(
                    "GET", API + path, headers=headers, params=params,
                    on_wait=lambda s, code: self.log(f"Twitch rate limit ({code}), waiting {s:.0f}s"),
                ) or {}
            except HttpError as e:
                if e.status == 401 and attempt == 0:  # token expired or revoked: get a new one
                    with self._lock:
                        self._token = None
                    continue
                raise
        return {}

    def users(self, logins):
        """{login: user} for the logins that exist (max 100 per call)."""
        out = {}
        for i in range(0, len(logins), 100):
            res = self._get("/users", {"login": list(logins[i:i + 100])})
            for u in res.get("data") or []:
                login = (u.get("login") or "").lower()
                out[login] = {
                    "id": u.get("id"),
                    "login": login,
                    "display_name": u.get("display_name") or login,
                    "type": u.get("broadcaster_type") or "",
                    "image": u.get("profile_image_url") or "",
                }
        return out

    def channels(self, ids):
        """{broadcaster_id: {"game": last category, "title": stream title}}."""
        out = {}
        for i in range(0, len(ids), 100):
            res = self._get("/channels", {"broadcaster_id": list(ids[i:i + 100])})
            for c in res.get("data") or []:
                out[c.get("broadcaster_id")] = {"game": c.get("game_name") or "", "title": c.get("title") or ""}
        return out

    def search(self, query, first=20):
        res = self._get("/search/channels", {"query": query, "first": first})
        return [{
            "id": c.get("id"),
            "login": (c.get("broadcaster_login") or "").lower(),
            "display_name": c.get("display_name") or "",
            "game": c.get("game_name") or "",
            "image": c.get("thumbnail_url") or "",
        } for c in res.get("data") or []]

    def clips(self, broadcaster_id, start_ms, end_ms):
        """Clips created on a channel in a time window; each carries the category at that moment."""
        res = self._get("/clips", {"broadcaster_id": broadcaster_id, "started_at": iso_utc(start_ms),
                                   "ended_at": iso_utc(end_ms), "first": 50})
        return [{"game_id": c.get("game_id") or "", "video_id": c.get("video_id") or ""}
                for c in res.get("data") or []]

    def archives(self, user_id, since_ms):
        """Past-broadcast VODs (newest first) that end after since_ms."""
        vods, cursor = [], None
        while True:
            params = {"user_id": user_id, "type": "archive", "first": 100}
            if cursor:
                params["after"] = cursor
            res = self._get("/videos", params)
            page = res.get("data") or []
            for v in page:
                vods.append({
                    "id": v.get("id"),
                    "title": v.get("title") or "",
                    "start_ms": parse_iso_ms(v.get("created_at")),
                    "duration_s": parse_duration(v.get("duration")),
                    "viewable": v.get("viewable") or "public",
                    "muted": [[s.get("offset", 0), s.get("duration", 0)] for s in v.get("muted_segments") or []],
                })
            cursor = (res.get("pagination") or {}).get("cursor")
            oldest = vods[-1] if vods else None
            if not cursor or not page or (oldest and oldest["start_ms"] + oldest["duration_s"] * 1000 < since_ms):
                break
        return [v for v in vods if v["start_ms"] + v["duration_s"] * 1000 >= since_ms]
