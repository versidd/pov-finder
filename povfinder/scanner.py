"""Scan pipeline: your matches -> who was streaming -> their Twitch VODs -> POV clip timestamps."""
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed

from . import matcher
from .henrik import normalize_match
from .util import MISSING, ConfigError, DiskCache, HttpError, request_json, twitch_t

DAY = 86400


class Caches:
    def __init__(self, persist=True):
        self.account = DiskCache("account", persist=persist)
        self.matches = DiskCache("matches", max_age=90 * DAY, persist=persist)
        self.users = DiskCache("twitch_users", max_age=7 * DAY, persist=persist)
        self.channels = DiskCache("twitch_channels", max_age=3 * DAY, persist=persist)
        self.vods = DiskCache("twitch_vods", max_age=3 * DAY, persist=persist)
        self.search = DiskCache("twitch_search", max_age=7 * DAY, persist=persist)
        self.clips = DiskCache("twitch_clips", max_age=3 * DAY, persist=persist)
        self.history = DiskCache("player_history", max_age=2 * DAY, persist=persist)

    def save(self):
        for cache in vars(self).values():
            cache.save()


def split_riot_id(riot_id):
    name, sep, tag = (riot_id or "").strip().rpartition("#")
    if not sep or not name.strip() or not tag.strip():
        raise ConfigError("Enter your Riot ID as Name#TAG in Settings.")
    return name.strip(), tag.strip()


# ---------------------------------------------------------------- riot side

def resolve_account(henrik, caches, name, tag):
    key = f"{name}#{tag}".lower()
    acct = caches.account.get(key, ttl=DAY)
    if acct is MISSING:
        raw = henrik.account(name, tag)
        acct = {"puuid": raw.get("puuid") or "", "region": (raw.get("region") or "").lower(),
                "name": raw.get("name") or name, "tag": raw.get("tag") or tag}
        if not acct["puuid"]:
            raise ConfigError(f"Couldn't resolve {name}#{tag}.")
        caches.account.set(key, acct)
    return acct


def fetch_matches(cfg, henrik, caches, puuid, region, progress):
    cutoff = (time.time() - cfg["lookback_days"] * DAY) * 1000
    modes = set(cfg["modes"])
    wanted_mode = lambda m: not modes or m["mode_id"] in modes or m["mode"].lower() in modes
    api_mode = next(iter(modes)) if len(modes) == 1 else None
    found, start = {}, 0
    while len(found) < cfg["max_matches"]:
        progress("Downloading your match history", len(found), cfg["max_matches"])
        try:
            page = henrik.matches(region, cfg["platform"], puuid, start=start, size=10, mode=api_mode)
        except HttpError as e:
            if e.status == 404:  # no (more) matches
                break
            raise
        if not page:
            break
        start += len(page)
        too_old = False
        for raw in page:
            m = normalize_match(raw)
            if not m["id"]:
                continue
            if m["start_ms"] and m["start_ms"] < cutoff:
                too_old = True
                continue
            caches.matches.set(m["id"], m)
            if wanted_mode(m):
                found[m["id"]] = m
        if too_old or len(page) < 10:
            break
    # Matches remembered from earlier scans that the API no longer pages back to.
    for m in caches.matches.values():
        if (m["id"] not in found and m["start_ms"] >= cutoff and wanted_mode(m)
                and any(p["puuid"] == puuid for p in m["players"])):
            found[m["id"]] = m
    return sorted(found.values(), key=lambda m: m["start_ms"], reverse=True)[:cfg["max_matches"]]


# ---------------------------------------------------------------- twitch side

def lookup_users(twitch, caches, logins, progress):
    users, todo = {}, []
    for login in sorted(logins):
        v = caches.users.get(login, ttl=3 * DAY)
        if v is MISSING:
            todo.append(login)
        elif v:
            users[login] = v
    for i in range(0, len(todo), 100):
        progress("Checking which names exist on Twitch", i, len(todo))
        chunk = todo[i:i + 100]
        found = twitch.users(chunk)
        for login in chunk:
            caches.users.set(login, found.get(login))
            if found.get(login):
                users[login] = found[login]
    return users


def deep_search(twitch, caches, people, users, mode, rejected, progress, log):
    """Twitch channel search for players whose Twitch name differs from their Riot name."""
    queries = {}
    for puuid, info in people.items():
        if info["linked"] or (mode == "hinted" and not info["hint"]):
            continue
        q = matcher.search_query(info["name"])
        if len(q) >= 3:
            queries.setdefault(q, []).append(puuid)
    results, todo = {}, []
    for q in queries:
        v = caches.search.get(q.lower(), ttl=3 * DAY)
        if v is MISSING:
            todo.append(q)
        else:
            results[q] = v
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {pool.submit(twitch.search, q): q for q in todo}
        for n, fut in enumerate(as_completed(futures), 1):
            q = futures[fut]
            try:
                results[q] = fut.result()
                caches.search.set(q.lower(), results[q])
            except HttpError as e:
                log(f"Twitch search failed for '{q}': {e}")
            progress("Searching Twitch for renamed streamers", n, len(todo))
    known_channels = {}
    for q, puuids in queries.items():
        for hit in results.get(q) or []:
            for puuid in puuids:
                info = people[puuid]
                if hit["login"] in rejected.get(puuid, []):
                    continue
                base = matcher.search_score(info["name"], hit["login"], hit["display_name"])
                if not base or info["cands"].get(hit["login"], ("", -1))[1] >= base:
                    continue
                info["cands"][hit["login"]] = ("search", base)
                users.setdefault(hit["login"], {"id": hit["id"], "login": hit["login"], "type": "",
                                                "display_name": hit["display_name"], "image": hit["image"]})
                known_channels[hit["id"]] = {"game": hit["game"], "title": ""}
    return known_channels


def lookup_channels(twitch, caches, ids, known, progress):
    out, todo = dict(known), []
    for uid in sorted(ids):
        if uid in out:
            continue
        v = caches.channels.get(uid, ttl=12 * 3600)
        if v is MISSING:
            todo.append(uid)
        else:
            out[uid] = v
    for i in range(0, len(todo), 100):
        progress("Reading Twitch channel info", i, len(todo))
        chunk = todo[i:i + 100]
        found = twitch.channels(chunk)
        for uid in chunk:
            out[uid] = found.get(uid) or {"game": "", "title": ""}
            caches.channels.set(uid, out[uid])
    return out


def fetch_vods(twitch, caches, user_ids, since_ms, progress, log):
    out, todo = {}, []
    for uid in sorted(user_ids):
        v = caches.vods.get(uid, ttl=20 * 60)
        if v is MISSING:
            todo.append(uid)
        else:
            out[uid] = v
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(twitch.archives, uid, since_ms): uid for uid in todo}
        for n, fut in enumerate(as_completed(futures), 1):
            uid = futures[fut]
            try:
                out[uid] = fut.result()
                caches.vods.set(uid, out[uid])
            except HttpError as e:
                log(f"Couldn't list VODs for Twitch channel {uid}: {e}")
                out[uid] = []
            progress("Listing streamers' past broadcasts", n, len(todo))
    return out


def fetch_clip_evidence(twitch, caches, pairs, users, now_ms, progress, log):
    """{(channel_id, match_id): "valorant" | "other" | None} from clips made during the match."""
    windows = {}
    for m, me, p, rel, login, vod, delay in pairs:
        start = m["start_ms"] - 120_000
        end = m["start_ms"] + m["length_ms"] + max(delay, 0) * 1000 + 600_000  # viewers clip late
        windows[(users[login]["id"], m["id"])] = (start, min(end, now_ms))
    out, todo = {}, []
    for key in windows:
        v = caches.clips.get(f"{key[0]}:{key[1]}", ttl=12 * 3600)
        if v is MISSING:
            todo.append(key)
        else:
            out[key] = v
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(twitch.clips, key[0], *windows[key]): key for key in todo}
        for n, fut in enumerate(as_completed(futures), 1):
            key = futures[fut]
            try:
                out[key] = matcher.clip_signal(fut.result())
                caches.clips.set(f"{key[0]}:{key[1]}", out[key])
            except HttpError as e:
                log(f"Couldn't read clips for channel {key[0]}: {e}")
            progress("Checking clips for which game was on stream", n, len(todo))
    return out


HISTORY_LOOKUPS_PER_SCAN = 25  # the free HenrikDev key allows ~30 requests/minute


def fetch_history_evidence(cfg, henrik, caches, order, region, scan_ids, vods_by_login, delays,
                           now_ms, progress, log):
    """{(puuid, login): corroborate(...)} comparing a player's other matches to a channel's VODs."""
    out, fetched, skipped = {}, 0, 0
    for i, (puuid, login) in enumerate(order):
        history = caches.history.get(puuid, ttl=6 * 3600)
        if history is MISSING:
            if fetched >= HISTORY_LOOKUPS_PER_SCAN:
                skipped += 1
                continue
            progress("Cross-checking suspects' match history", i, len(order))
            try:
                raw = henrik.matches(region, cfg["platform"], puuid, start=0, size=10)
            except HttpError as e:
                if e.status != 404:
                    log(f"Couldn't load match history for a player: {e}")
                raw = []
            history = [[m["id"], m["start_ms"], m["length_ms"]] for m in map(normalize_match, raw) if m["id"]]
            caches.history.set(puuid, history)
            fetched += 1
        games = [(s, l) for mid, s, l in history if mid not in scan_ids]
        out[(puuid, login)] = matcher.corroborate(games, vods_by_login.get(login), delays.get(login, 0), now_ms)
    if skipped:
        log(f"History cross-check postponed for {skipped} suspect(s) to stay under the API limit; scan again later.")
    return out


# ---------------------------------------------------------------- pipeline

def _person(p, links, rejected):
    link = links.get(p["puuid"])
    if link and link.get("login"):
        cands = {link["login"].lower(): ("linked", 100)}
    else:
        cands = matcher.candidates(p["name"], p["tag"])
        for login in rejected.get(p["puuid"], []):
            cands.pop(login.lower(), None)
    return {"name": p["name"], "tag": p["tag"], "linked": bool(link and link.get("login")),
            "hint": matcher.stream_hint(p["name"], p["tag"]), "cands": cands}


def _streamer(m, me, p, rel, user, vod, conf, why, delay, include_deaths):
    events = []
    for ev in matcher.events_for(m, me["puuid"], p["puuid"], rel, include_deaths):
        raw_s = (m["start_ms"] + ev["t"] - vod["start_ms"]) / 1000
        if raw_s + delay < 0 or raw_s + delay > vod["duration_s"]:
            continue  # this moment isn't inside the VOD
        ev["raw_s"] = round(raw_s, 1)
        ev["muted"] = any(a <= raw_s + delay <= a + d for a, d in vod["muted"])
        ev["id"] = f'{m["id"]}:{user["login"]}:{ev["kind"]}:{ev["t"]}'
        events.append(ev)
    return {
        "puuid": p["puuid"], "riot": f'{p["name"]}#{p["tag"]}', "agent": p["agent"], "rank": p["rank"],
        "rel": rel, "login": user["login"], "display_name": user["display_name"], "image": user["image"],
        "confidence": conf, "why": why,
        "vod": {"id": vod["id"], "title": vod["title"], "start_ms": vod["start_ms"], "duration_s": vod["duration_s"]},
        "match_raw_s": round((m["start_ms"] - vod["start_ms"]) / 1000, 1),
        "events": events,
    }


def _summary(m, me, streamers, people, links):
    teams = m["teams"]
    mine = teams.get(me["team"]) or {}
    other = next((t for tid, t in teams.items() if tid != me["team"]), {}) if len(teams) == 2 else {}
    if mine.get("won") is True:
        result = "win"
    elif other.get("won") is True:
        result = "loss"
    elif mine.get("won") is False and other.get("won") is False:
        result = "draw"
    else:
        result = ""
    score = ""
    if mine.get("rounds_won") is not None and other.get("rounds_won") is not None:
        score = f'{mine["rounds_won"]}-{other["rounds_won"]}'
    players = []
    for p in m["players"]:
        rel = "me" if p["puuid"] == me["puuid"] else ("team" if p["team"] == me["team"] and m["mode_id"] != "deathmatch" else "enemy")
        players.append({"puuid": p["puuid"], "riot": f'{p["name"]}#{p["tag"]}', "agent": p["agent"],
                        "rank": p["rank"], "rel": rel, "kda": f'{p["k"]}/{p["d"]}/{p["a"]}',
                        "hint": people.get(p["puuid"], {}).get("hint", False),
                        "linked": (links.get(p["puuid"]) or {}).get("login", "")})
    return {
        "id": m["id"], "map": m["map"], "mode": m["mode"], "start_ms": m["start_ms"], "length_ms": m["length_ms"],
        "me": {"agent": me["agent"], "k": me["k"], "d": me["d"], "a": me["a"]},
        "result": result, "score": score, "players": players,
        "streamers": sorted(streamers, key=lambda s: (-len(s["events"]), -s["confidence"])),
    }


def scan(cfg, henrik, twitch, caches, mappings, progress=lambda *a: None, log=lambda msg: None):
    name, tag = split_riot_id(cfg["riot_id"])
    progress("Looking up your Riot account", 0, 0)
    acct = resolve_account(henrik, caches, name, tag)
    region = cfg["region"] or acct["region"]
    if not region:
        raise ConfigError("Pick your region in Settings.")
    me_id = acct["puuid"]
    matches = fetch_matches(cfg, henrik, caches, me_id, region, progress)
    log(f"{len(matches)} matches from the last {cfg['lookback_days']} days")

    links, rejected, delays = mappings["links"], mappings["rejected"], mappings["delays"]
    plan, people = [], {}
    for m in matches:
        me = next((p for p in m["players"] if p["puuid"] == me_id), None)
        if not me:
            continue
        for p in m["players"]:
            if not p["puuid"] or p["puuid"] == me_id:
                continue
            rel = "enemy" if m["mode_id"] == "deathmatch" or p["team"] != me["team"] else "team"
            if rel == "team" and not cfg["include_teammates"]:
                continue
            plan.append((m, me, p, rel))
            if p["puuid"] not in people:
                people[p["puuid"]] = _person(p, links, rejected)

    users = lookup_users(twitch, caches, {l for i in people.values() for l in i["cands"]}, progress)
    known = {}
    if cfg["deep_search"] != "off":
        known = deep_search(twitch, caches, people, users, cfg["deep_search"], rejected, progress, log)
    channels = lookup_channels(twitch, caches, {u["id"] for u in users.values()}, known, progress)

    viable, need = {}, set()
    for puuid, info in people.items():
        for login, (kind, base) in info["cands"].items():
            user = users.get(login)
            if not user:
                continue
            plays_valorant = (channels.get(user["id"]) or {}).get("game", "").lower() == "valorant"
            if (kind == "affix" or (kind == "search" and base < 30)) and not plays_valorant:
                continue  # weak guess and the channel isn't a Valorant channel: skip
            viable.setdefault(puuid, []).append(login)
            need.add(user["id"])
    since_ms = (time.time() - (cfg["lookback_days"] + 1) * DAY) * 1000
    vods = fetch_vods(twitch, caches, need, since_ms, progress, log)

    # Every (player, channel) whose broadcast was running during a match is only a suspect:
    # a same-named channel can be live with a completely different game.
    pairs = []
    for m, me, p, rel in plan:
        for login in viable.get(p["puuid"], []):
            delay = float(delays.get(login, 0))
            end_ms = m["start_ms"] + max(m["length_ms"], 60_000)
            vod = matcher.find_vod(vods.get(users[login]["id"]), m["start_ms"], end_ms, delay)
            if vod:
                pairs.append((m, me, p, rel, login, vod, delay))

    def judge(m, p, login, vod, clips=None, corr=None):
        user = users[login]
        kind, base = people[p["puuid"]]["cands"][login]
        game = (channels.get(user["id"]) or {}).get("game")
        return matcher.confidence(kind, base, people[p["puuid"]]["hint"], game, vod["title"], clips, corr)

    now_ms = int(time.time() * 1000)
    clip_ev = fetch_clip_evidence(twitch, caches, pairs, users, now_ms, progress, log)
    # Cross-check match history for suspects the clips didn't settle, most promising first.
    unsettled = {}
    for m, me, p, rel, login, vod, delay in pairs:
        if clip_ev.get((users[login]["id"], m["id"])) is None and people[p["puuid"]]["cands"][login][0] != "linked":
            score = judge(m, p, login, vod)[0]
            key = (p["puuid"], login)
            unsettled[key] = max(score, unsettled.get(key, -1))
    order = sorted(unsettled, key=unsettled.get, reverse=True)
    corr_ev = fetch_history_evidence(cfg, henrik, caches, order, region, {m["id"] for m in matches},
                                     {u["login"]: vods.get(u["id"]) for u in users.values()},
                                     delays, now_ms, progress, log)

    progress("Matching kills to VOD timestamps", 0, 0)
    best = {}
    for m, me, p, rel, login, vod, delay in pairs:
        conf, why, verified = judge(m, p, login, vod, clip_ev.get((users[login]["id"], m["id"])),
                                    corr_ev.get((p["puuid"], login)))
        key = (m["id"], p["puuid"])
        if key not in best or conf > best[key][0]:
            best[key] = (conf, why, verified, m, me, p, rel, login, vod, delay)
    found = {}
    for conf, why, verified, m, me, p, rel, login, vod, delay in best.values():
        entry = _streamer(m, me, p, rel, users[login], vod, conf, why, delay, cfg["include_deaths"])
        entry["verified"] = verified
        found.setdefault(m["id"], []).append(entry)

    out = []
    for m in matches:
        me = next((p for p in m["players"] if p["puuid"] == me_id), None)
        if me:
            out.append(_summary(m, me, found.get(m["id"], []), people, links))
    streamers = [s for m in out for s in m["streamers"]]
    return {
        "generated_at": int(time.time() * 1000),
        "riot_id": f'{acct["name"]}#{acct["tag"]}', "puuid": me_id, "region": region,
        "lookback_days": cfg["lookback_days"],
        "stats": {"matches": len(out), "with_streamers": sum(1 for m in out if m["streamers"]),
                  "streamers": len(streamers), "clips": sum(len(s["events"]) for s in streamers)},
        "matches": out,
    }


# ---------------------------------------------------------------- notifications

KIND_TEXT = {
    "you_killed": "You killed {riot}",
    "killed_you": "{riot} killed you",
    "team_view": "Your kill on {victim}, seen by teammate {riot}",
}


def new_events(prev, cur):
    if not prev or prev.get("puuid") != cur.get("puuid"):
        return []
    seen = {e["id"] for m in prev.get("matches", []) for s in m["streamers"] for e in s["events"]}
    return [(m, s, e) for m in cur["matches"] for s in m["streamers"] for e in s["events"] if e["id"] not in seen]


def clip_url(streamer, event, cfg, delays):
    sec = (event["raw_s"] + float(delays.get(streamer["login"], 0))
           + cfg["global_offset_seconds"] - cfg["preroll_seconds"])
    return f'https://www.twitch.tv/videos/{streamer["vod"]["id"]}?t={twitch_t(sec)}'


def valid_webhook(url):
    u = urllib.parse.urlparse(url or "")
    return (u.scheme == "https" and u.path.startswith("/api/webhooks/")
            and u.hostname in ("discord.com", "discordapp.com", "ptb.discord.com", "canary.discord.com"))


def notify_discord(url, items, cfg, delays):
    items = [(m, s, e) for m, s, e in items if s["confidence"] >= cfg["min_confidence"]]
    if not items or not valid_webhook(url):
        return 0
    lines = [f"**{len(items)} new POV clip{'s' if len(items) > 1 else ''}**"]
    for m, s, e in items[:10]:
        text = KIND_TEXT[e["kind"]].format(riot=s["riot"], victim=e["victim"])
        lines.append(f'{text} - {m["map"]} R{e["round"]} {e["weapon"]} <{clip_url(s, e, cfg, delays)}>')
    request_json("POST", url, data={"username": "POV Finder", "content": "\n".join(lines)[:1990],
                                    "allowed_mentions": {"parse": []}})
    return len(items)
