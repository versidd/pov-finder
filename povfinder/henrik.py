"""HenrikDev VALORANT API client (get a free key at https://api.henrikdev.xyz/dashboard/)."""
import urllib.parse

from .util import ConfigError, HttpError, parse_iso_ms, request_json

BASE = "https://api.henrikdev.xyz"


def _q(s):
    return urllib.parse.quote(s, safe="")


class HenrikClient:
    def __init__(self, api_key, log=lambda msg: None):
        self.key = (api_key or "").strip()
        self.log = log
        if not self.key:
            raise ConfigError("Add your HenrikDev API key in Settings.")

    def _get(self, path, params=None):
        try:
            res = request_json(
                "GET", BASE + path, headers={"Authorization": self.key}, params=params,
                on_wait=lambda s, code: self.log(f"HenrikDev rate limit ({code}), waiting {s:.0f}s"),
            )
        except HttpError as e:
            if e.status in (401, 403):
                raise ConfigError(f"HenrikDev rejected the API key ({e}).") from None
            raise
        return (res or {}).get("data")

    def account(self, name, tag):
        try:
            return self._get(f"/valorant/v2/account/{_q(name)}/{_q(tag)}") or {}
        except HttpError as e:
            if e.status == 404:
                raise ConfigError(f"Riot ID {name}#{tag} was not found.") from None
            raise

    def matches(self, region, platform, puuid, start=0, size=10, mode=None):
        params = {"start": start, "size": size}
        if mode:
            params["mode"] = mode
        return self._get(f"/valorant/v4/by-puuid/matches/{region}/{platform}/{_q(puuid)}", params) or []


def _num(v):
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def normalize_match(raw):
    """Shrink a v4 match to the fields the scanner needs."""
    md = raw.get("metadata") or {}
    queue = md.get("queue") or {}
    players = []
    for p in raw.get("players") or []:
        stats = p.get("stats") or {}
        players.append({
            "puuid": p.get("puuid") or "",
            "name": p.get("name") or "",
            "tag": p.get("tag") or "",
            "team": p.get("team_id") or "",
            "agent": (p.get("agent") or {}).get("name") or "",
            "rank": (p.get("tier") or {}).get("name") or "",
            "k": _num(stats.get("kills")),
            "d": _num(stats.get("deaths")),
            "a": _num(stats.get("assists")),
        })
    kills = []
    for k in raw.get("kills") or []:
        kills.append({
            "t": _num(k.get("time_in_match_in_ms")),
            "rt": _num(k.get("time_in_round_in_ms")),
            "round": _num(k.get("round")),
            "killer": (k.get("killer") or {}).get("puuid") or "",
            "victim": (k.get("victim") or {}).get("puuid") or "",
            "weapon": (k.get("weapon") or {}).get("name") or "",
        })
    teams = {}
    for t in raw.get("teams") or []:
        rounds = t.get("rounds") or {}
        teams[t.get("team_id") or ""] = {"won": t.get("won"), "rounds_won": rounds.get("won")}
    return {
        "id": md.get("match_id") or "",
        "map": (md.get("map") or {}).get("name") or "Unknown map",
        "mode": queue.get("name") or queue.get("id") or "",
        "mode_id": (queue.get("id") or "").lower(),
        "start_ms": parse_iso_ms(md.get("started_at")),
        "length_ms": _num(md.get("game_length_in_ms")),
        "players": players,
        "kills": kills,
        "teams": teams,
        "round_winners": [r.get("winning_team") or "" for r in raw.get("rounds") or []],
    }
