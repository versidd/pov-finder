"""Pure logic: Riot name -> Twitch login guesses, evidence + confidence, VOD lookup, POV events."""
import difflib
import math
import re
import unicodedata

VALORANT_GAME_ID = "516575"
MARKERS = {"twitchtv", "twitch", "ttv", "tv", "yt", "youtube", "live", "kick", "stream"}
GLUED = ("twitchtv", "twitch", "ttv")
HINT_TAGS = {"ttv", "twitch", "twtch", "live", "tv", "yt", "strm", "kick"}
SUFFIXES = ("tv", "ttv", "_tv", "_ttv", "live", "_live", "val", "_val", "vlr", "plays", "gaming", "_")
PREFIXES = ("ttv", "ttv_", "its", "itz", "the", "iam")
LOGIN_RE = re.compile(r"^[a-z0-9][a-z0-9_]{3,24}$")

# Words that only really show up in Valorant stream titles (agent names that are
# ordinary English words like sage/omen/fade are left out on purpose).
VALORANT_WORDS = re.compile(
    r"\b(valorant|valo|vct|radiant|immortal|ascendant|premier|jett|reyna|raze|yoru|sova|skye|"
    r"kay/?o|killjoy|cypher|chamber|astra|gekko|clove|vyse|tejo|waylay|brimstone)\b", re.I)
OTHER_GAME_WORDS = re.compile(
    r"\b(gta ?(?:vi|v|6|5|rp)?|grand theft|roleplay|nopixel|minecraft|smp|fortnite|league of legends|"
    r"tft|cs ?2|csgo|counter[- ]strike|apex|warzone|call of duty|cod|tarkov|rust|overwatch|"
    r"marvel rivals|just chatting|irl|elden ring|dota|pubg|rocket league|dead by daylight|dbd|"
    r"poker|slots|pico park|among us|fall guys|ea fc|fifa|chess|react(?:s|ing)?|subathon)\b", re.I)

KIND_WHY = {
    "linked": "You linked this channel to this player",
    "exact": "Twitch name matches the Riot name",
    "stripped": "Twitch name matches the Riot name without TTV/twitch",
    "affix": "Twitch name is the Riot name plus a common suffix/prefix",
    "search": "Found with Twitch channel search",
}


def fold(s):
    """Lowercase ASCII-only version of a name ('Ñandú' -> 'nandu', CJK -> '')."""
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()


def tokens(s):
    return [t for t in re.split(r"[^a-z0-9]+", fold(s)) if t]


def _unglue(t):
    for m in GLUED:
        if t.startswith(m) and len(t) - len(m) >= 3:
            return t[len(m):]
        if t.endswith(m) and len(t) - len(m) >= 3:
            return t[:-len(m)]
    return t


def core_tokens(name):
    """Name tokens with streaming markers removed: 'TTV Shroud' / 'shroudTTV' -> ['shroud']."""
    toks = tokens(name)
    core = [t for t in toks if t not in MARKERS] or toks
    return [_unglue(t) for t in core]


def stream_hint(name, tag):
    """Does the Riot ID itself suggest the player streams?"""
    toks = tokens(name)
    if len(toks) > 1 and any(t in MARKERS for t in toks):
        return True
    if any(_unglue(t) != t for t in toks):
        return True
    t = fold(tag)
    return t in HINT_TAGS or t.startswith("ttv")


def candidates(name, tag=""):
    """{twitch_login: (kind, base_score)} guesses for a Riot name. A name alone is weak evidence."""
    out = {}

    def add(login, kind, base):
        if LOGIN_RE.match(login) and out.get(login, ("", -1))[1] < base:
            out[login] = (kind, base)

    toks = tokens(name)
    if not toks:
        return out
    add("".join(toks), "exact", 30)
    add("_".join(toks), "exact", 30)
    core = core_tokens(name)
    if core != toks:
        add("".join(core), "stripped", 31)  # the TTV hint itself is scored separately
        add("_".join(core), "stripped", 31)
    base = "".join(core)
    for s in SUFFIXES:
        add(base + s, "affix", 15)
    for p in PREFIXES:
        add(p + base, "affix", 15)
    t = fold(tag)
    if t.isalnum() and t not in HINT_TAGS:
        add(base + t, "affix", 15)
    return out


def search_query(name):
    core = core_tokens(name)
    return " ".join(core) if core else (name or "").strip()


def search_score(name, login, display_name):
    """Base score for a Twitch search hit, 0 if it doesn't look like the same person."""
    n = "".join(core_tokens(name))
    if not n:  # non-latin names: compare display names directly
        return 30 if (display_name or "").strip().casefold() == (name or "").strip().casefold() else 0
    l = "".join(core_tokens(login))
    d = "".join(core_tokens(display_name))
    if n in (l, d):
        return 30
    if len(n) >= 4:
        for x in (l, d):
            if x and (x.startswith(n) or x.endswith(n)) and len(x) - len(n) <= 5:
                return 20
    if len(n) >= 5 and difflib.SequenceMatcher(None, n, l).ratio() >= 0.85:
        return 15
    return 0


def title_signal(title):
    """+1 Valorant title, -1 clearly another game/category, 0 unknown."""
    if not title:
        return 0
    if VALORANT_WORDS.search(title):
        return 1
    return -1 if OTHER_GAME_WORDS.search(title) else 0


def clip_signal(clips):
    """Clips viewers made during the match carry the stream's category at that moment."""
    if not clips:
        return None
    return "valorant" if any(c.get("game_id") == VALORANT_GAME_ID for c in clips) else "other"


def _overlap(a0, a1, b0, b1):
    return min(a1, b1) - max(a0, b0)


def corroborate(player_matches, vods, delay_s, now_ms, min_matches=3):
    """Was this channel live during the player's *other* matches more often than chance?

    player_matches: [(start_ms, length_ms)]. Returns {"k", "n", "r", "verdict"} where verdict is
    "match" (history lines up), "mismatch" (no better than chance) or "unknown" (too little data).
    """
    vods = [v for v in vods or [] if v.get("duration_s")]
    if not vods:
        return {"k": 0, "n": 0, "r": 0, "verdict": "unknown"}
    shift = float(delay_s or 0) * 1000
    window = min(v["start_ms"] for v in vods) - shift  # older VODs may have expired
    span = max(now_ms - window, 1)
    live = sum(max(0, _overlap(v["start_ms"] - shift, v["start_ms"] - shift + v["duration_s"] * 1000, window, now_ms))
               for v in vods)
    r = min(max(live / span, 0.02), 0.98)
    games = [(s, max(l, 60_000)) for s, l in player_matches if s >= window and s + l <= now_ms]
    n = len(games)
    k = 0
    for s, l in games:
        if any(_overlap(v["start_ms"] - shift, v["start_ms"] - shift + v["duration_s"] * 1000, s, s + l) >= 0.5 * l
               for v in vods):
            k += 1
    verdict = "unknown"
    if n >= min_matches:
        p_value = sum(math.comb(n, i) * r ** i * (1 - r) ** (n - i) for i in range(k, n + 1))
        if k >= 2 and p_value < 0.02:
            verdict = "match"
        elif k / n <= r + 0.1:
            verdict = "mismatch"
    return {"k": k, "n": n, "r": round(r, 2), "verdict": verdict}


def confidence(kind, base, hint, game, vod_title, clips=None, corr=None):
    """Score 0-100 plus the reasons. Name matches alone stay below the default 50 threshold;
    clips or a matching history are what push a channel over it."""
    if kind == "linked":
        return 100, [KIND_WHY["linked"]], True
    score, why, verified = base, [KIND_WHY.get(kind, kind)], False
    if hint:
        score += 10
        why.append("Riot ID mentions streaming (TTV/twitch)")
    if (game or "").lower() == "valorant":  # current category only; says little about the past VOD
        score += 5
        why.append("Channel's latest category is VALORANT")
    t = title_signal(vod_title)
    if t > 0:
        score += 15
        why.append("Stream title mentions Valorant")
    elif t < 0:
        score -= 30
        why.append("Stream title is about another game")
    cap = 99
    if clips == "valorant":
        score += 45
        verified = True
        why.append("Viewers clipped VALORANT on this stream during your match")
    elif clips == "other":
        cap = 10
        why.append("Clips from this stream during your match are not VALORANT")
    if corr and corr["verdict"] == "match":
        score += 45
        verified = True
        why.append(f"Stream was live for {corr['k']} of this player's {corr['n']} other recent matches")
    elif corr and corr["verdict"] == "mismatch":
        cap = min(cap, 10)
        why.append(f"Stream history doesn't line up with this player's matches ({corr['k']}/{corr['n']})")
    if cap < 99:
        verified = False
    return max(0, min(score, cap)), why, verified


def find_vod(vods, start_ms, end_ms, delay_s=0, min_overlap_ms=30_000):
    """Public VOD that best overlaps the match window (VOD shifted back by the stream delay)."""
    best, best_overlap = None, min_overlap_ms
    shift = float(delay_s or 0) * 1000
    for v in vods or []:
        if v.get("viewable", "public") != "public":
            continue
        vs = v["start_ms"] - shift
        overlap = _overlap(vs, vs + v["duration_s"] * 1000, start_ms, end_ms)
        if overlap >= best_overlap:
            best, best_overlap = v, overlap
    return best


def events_for(match, me, other, rel, include_deaths):
    """Kill events worth watching on `other`'s stream."""
    by_id = {p["puuid"]: p for p in match["players"]}
    winners = match.get("round_winners") or []
    side = by_id.get(other, {}).get("team", "")
    out = []
    for k in match["kills"]:
        if rel == "enemy":
            if k["killer"] == me and k["victim"] == other:
                kind = "you_killed"
            elif include_deaths and k["killer"] == other and k["victim"] == me:
                kind = "killed_you"
            else:
                continue
        elif k["killer"] == me:
            kind = "team_view"
        else:
            continue
        victim = by_id.get(k["victim"], {})
        out.append({
            "kind": kind,
            "round": k["round"] + 1,
            "t": k["t"],
            "rt": k["rt"],
            "weapon": k["weapon"],
            "victim": f'{victim.get("name", "?")}#{victim.get("tag", "")}',
            "victim_agent": victim.get("agent", ""),
            # Score on the streamer's HUD during this round (their team first), to check the clip.
            "score": score_before(winners, k["round"], side),
        })
    return out


def score_before(winners, round_index, side):
    """'4-2' = rounds won by `side` vs the other team before round `round_index` (0-based)."""
    if not side or len(winners) <= round_index:
        return ""
    done = winners[:round_index]
    ours = sum(1 for w in done if w == side)
    return f"{ours}-{sum(1 for w in done if w) - ours}"
