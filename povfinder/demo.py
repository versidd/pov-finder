"""Made-up results so the UI can be tried without API keys: python run.py --demo
All names are fictional and the VOD ids don't exist, so the player shows an error."""
import time

FILLER = ["Kestrel#4410", "lowgrav#EUW", "Orrery#111", "mintpanic#0420", "Sablecat#NA1",
          "Weltall#777", "Driftwood#2002", "Paperplane#999", "Tinfoil#UWU", "Halcyon#1234"]
AGENTS = ["Omen", "Sova", "Killjoy", "Raze", "Viper", "Fade", "Sage", "Breach", "Cypher"]


def _streamer(puuid, riot, agent, rel, login, conf, why, match_offset_s, events):
    evs = []
    for kind, rnd, t_s, rt_s, weapon, victim in events:
        evs.append({"kind": kind, "round": rnd, "t": t_s * 1000, "rt": rt_s * 1000, "weapon": weapon,
                    "victim": victim, "victim_agent": "", "raw_s": match_offset_s + t_s, "muted": False,
                    "id": f"demo:{login}:{kind}:{t_s}"})
    return {"puuid": puuid, "riot": riot, "agent": agent, "rank": "", "rel": rel, "login": login,
            "display_name": login.capitalize(), "image": "", "confidence": conf, "why": why,
            "vod": {"id": "1000000001", "title": f"ranked grind w/ chat | {login}", "start_ms": 0, "duration_s": 5 * 3600},
            "match_raw_s": match_offset_s, "events": evs}


def _match(now, idx, map_, mode, hours_ago, result, score, my_agent, kda, specials, streamers):
    players = [{"puuid": "me", "riot": "You#DEMO", "agent": my_agent, "rank": "Platinum 2",
                "rel": "me", "kda": kda, "hint": False, "linked": ""}]
    for slot in range(9):
        rel = "team" if slot < 4 else "enemy"
        riot, agent, hint = specials.get(slot, (FILLER[(slot + idx) % len(FILLER)], AGENTS[slot], False))
        players.append({"puuid": f"m{idx}p{slot}", "riot": riot, "agent": agent, "rank": "Platinum 1",
                        "rel": rel, "kda": f"{9 + slot}/{12 + slot % 4}/{slot % 6}", "hint": hint, "linked": ""})
    k, d, a = (int(x) for x in kda.split("/"))
    return {"id": f"demo-{idx}", "map": map_, "mode": mode, "start_ms": now - hours_ago * 3_600_000,
            "length_ms": 38 * 60_000, "me": {"agent": my_agent, "k": k, "d": d, "a": a},
            "result": result, "score": score, "players": players, "streamers": streamers}


def demo_results():
    now = int(time.time() * 1000)
    why_hi = ["Twitch name matches the Riot name without TTV/twitch", "Riot ID mentions streaming (TTV/twitch)",
              "Channel's latest category is VALORANT"]
    why_mid = ["Twitch name matches the Riot name", "Channel's latest category is VALORANT"]
    why_lo = ["Twitch name is the Riot name plus a common suffix/prefix", "Channel's latest category is VALORANT"]
    matches = [
        _match(now, 0, "Ascent", "Competitive", 3, "win", "13-9", "Jett", "24/15/4",
               {4: ("TTV NovaFlick#TTV", "Reyna", True), 1: ("PixelMender#4410", "Sova", False)},
               [_streamer("m0p4", "TTV NovaFlick#TTV", "Reyna", "enemy", "novaflick", 95, why_hi, 2710, [
                   ("you_killed", 3, 262, 38, "Vandal", "TTV NovaFlick#TTV"),
                   ("killed_you", 7, 731, 51, "Sheriff", "You#DEMO"),
                   ("you_killed", 11, 1204, 22, "Operator", "TTV NovaFlick#TTV")]),
                _streamer("m0p1", "PixelMender#4410", "Sova", "team", "pixelmender", 80, why_mid, 905, [
                   ("team_view", 3, 262, 38, "Vandal", "TTV NovaFlick#TTV"),
                   ("team_view", 5, 498, 64, "Ghost", "Weltall#777")])]),
        _match(now, 1, "Lotus", "Unrated", 20, "loss", "10-13", "Omen", "15/17/9", {}, []),
        _match(now, 2, "Bind", "Competitive", 49, "win", "13-11", "Jett", "21/18/3",
               {6: ("Quietstorm#EUW", "Chamber", False)},
               [_streamer("m2p6", "Quietstorm#EUW", "Chamber", "enemy", "quietstormlive", 55, why_lo, 7322, [
                   ("you_killed", 14, 1650, 71, "Phantom", "Quietstorm#EUW")])]),
        _match(now, 3, "Haven", "Swiftplay", 97, "win", "5-3", "Raze", "11/6/2", {}, []),
    ]
    streamers = [s for m in matches for s in m["streamers"]]
    return {
        "demo": True, "generated_at": now, "riot_id": "You#DEMO", "puuid": "me", "region": "eu",
        "lookback_days": 14,
        "stats": {"matches": len(matches), "with_streamers": sum(1 for m in matches if m["streamers"]),
                  "streamers": len(streamers), "clips": sum(len(s["events"]) for s in streamers)},
        "matches": matches,
    }
