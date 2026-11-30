"""Offline tests: name matching, evidence scoring, time math, and the full scan against fake APIs.
Run: python -m unittest discover -s tests -v
"""
import os
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from povfinder import matcher, scanner  # noqa: E402
from povfinder.config import DEFAULTS  # noqa: E402
from povfinder.henrik import normalize_match  # noqa: E402
from povfinder.util import HttpError, iso_utc, parse_duration, parse_iso_ms, twitch_t  # noqa: E402

H = 3_600_000


def iso(ms):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms / 1000)) + f".{int(ms % 1000):03d}Z"


class NameMatching(unittest.TestCase):
    def test_ttv_prefix_is_stripped(self):
        c = matcher.candidates("TTV Shroudy", "1234")
        self.assertEqual(c["shroudy"], ("stripped", 31))
        self.assertEqual(c["ttvshroudy"], ("exact", 30))
        self.assertIn("ttv_shroudy", c)

    def test_glued_marker(self):
        self.assertEqual(matcher.candidates("shroudyTTV", "")["shroudy"][0], "stripped")
        self.assertEqual(matcher.core_tokens("twitchtvMarlo"), ["marlo"])

    def test_spaces_and_affixes(self):
        c = matcher.candidates("Big Mike", "EUW")
        self.assertIn("bigmike", c)
        self.assertIn("big_mike", c)
        self.assertEqual(c["bigmiketv"][0], "affix")
        self.assertEqual(c["bigmikeeuw"][0], "affix")

    def test_invalid_logins_dropped(self):
        self.assertNotIn("ace", matcher.candidates("Ace", ""))  # Twitch logins are 4+ chars
        self.assertEqual(matcher.candidates("홍길동", "KR1"), {})

    def test_stream_hint(self):
        self.assertTrue(matcher.stream_hint("TTV Nova", "1"))
        self.assertTrue(matcher.stream_hint("Nova", "TTV"))
        self.assertTrue(matcher.stream_hint("novattv", "EUW"))
        self.assertFalse(matcher.stream_hint("Nova", "EUW"))
        self.assertFalse(matcher.stream_hint("Live", "NA1"))

    def test_search_score(self):
        self.assertEqual(matcher.search_score("TTV Nova Flick", "novaflick", "NovaFlick"), 30)
        self.assertEqual(matcher.search_score("NovaFlick", "novaflickvlr", "NovaFlickVLR"), 20)
        self.assertEqual(matcher.search_score("NovaFlick", "totallydifferent", "X"), 0)
        self.assertEqual(matcher.search_score("홍길동", "hong", "홍길동"), 30)


class Evidence(unittest.TestCase):
    def test_titles(self):
        self.assertEqual(matcher.title_signal("RADIANT DOMINATION (maybe) !hand"), 1)
        self.assertEqual(matcher.title_signal("🚨REACTS INTO MORE GTA 6🚨"), -1)
        self.assertEqual(matcher.title_signal("Money SMP S7 Tier list"), -1)
        self.assertEqual(matcher.title_signal("chill stream with chat"), 0)
        self.assertEqual(matcher.title_signal("valorant then gta rp later"), 1)

    def test_name_alone_never_passes_default_threshold(self):
        for kind, base in (("exact", 30), ("stripped", 31)):
            conf, _, verified = matcher.confidence(kind, base, True, "VALORANT", "", None, None)
            self.assertLess(conf, DEFAULTS["min_confidence"])
            self.assertFalse(verified)

    def test_other_game_is_buried(self):
        # The real-world false positive: big channel with the same short name, streaming GTA.
        conf, why, verified = matcher.confidence("exact", 30, False, "Just Chatting",
                                                 "REACTS INTO MORE GTA 6", "other", None)
        self.assertLessEqual(conf, 10)
        self.assertFalse(verified)
        conf, _, _ = matcher.confidence("exact", 30, False, "VALORANT", "radiant", None,
                                        {"k": 1, "n": 8, "r": 0.3, "verdict": "mismatch"})
        self.assertLessEqual(conf, 10)

    def test_clips_or_history_verify(self):
        conf, _, verified = matcher.confidence("exact", 30, False, "", "", "valorant", None)
        self.assertGreaterEqual(conf, 75)
        self.assertTrue(verified)
        conf, _, verified = matcher.confidence("exact", 30, False, "", "", None,
                                               {"k": 7, "n": 8, "r": 0.2, "verdict": "match"})
        self.assertGreaterEqual(conf, 75)
        self.assertTrue(verified)
        self.assertEqual(matcher.confidence("linked", 100, False, "", "GTA 6", "other", None)[0], 100)

    def test_score_before_round(self):
        winners = ["Red", "Red", "Blue", "Red", "Blue", "Red", "Blue"]
        self.assertEqual(matcher.score_before(winners, 6, "Red"), "4-2")   # round 7 starts at 4-2
        self.assertEqual(matcher.score_before(winners, 6, "Blue"), "2-4")
        self.assertEqual(matcher.score_before(winners, 0, "Red"), "0-0")
        self.assertEqual(matcher.score_before([], 3, "Red"), "")  # old cached match: no round data

    def test_clip_signal(self):
        self.assertIsNone(matcher.clip_signal([]))
        self.assertEqual(matcher.clip_signal([{"game_id": "32982"}, {"game_id": "516575"}]), "valorant")
        self.assertEqual(matcher.clip_signal([{"game_id": "509658"}]), "other")

    def test_corroborate(self):
        now = 100 * H
        vods = [{"start_ms": d * 24 * H + 18 * H - 72 * H + now - 24 * H, "duration_s": 4 * 3600}
                for d in range(3)]  # 4 h every evening for 3 days
        on_stream = [(v["start_ms"] + i * 45 * 60_000, 35 * 60_000) for v in vods for i in range(3)]
        self.assertEqual(matcher.corroborate(on_stream, vods, 0, now)["verdict"], "match")
        off_stream = [(v["start_ms"] - (6 + i) * H, 35 * 60_000) for v in vods for i in range(3)]
        self.assertEqual(matcher.corroborate(off_stream, vods, 0, now)["verdict"], "mismatch")
        self.assertEqual(matcher.corroborate(on_stream[:2], vods, 0, now)["verdict"], "unknown")
        self.assertEqual(matcher.corroborate(on_stream, [], 0, now)["verdict"], "unknown")


class TimeMath(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(parse_iso_ms("1970-01-01T00:00:01.5Z"), 1500)
        self.assertEqual(parse_iso_ms("1970-01-01T01:00:00+01:00"), 0)
        self.assertEqual(parse_iso_ms("garbage"), 0)
        self.assertEqual(parse_duration("3h8m33s"), 11313)
        self.assertEqual(parse_duration("45s"), 45)
        self.assertEqual(twitch_t(3723.9), "1h2m3s")
        self.assertEqual(iso_utc(1500), "1970-01-01T00:00:01Z")

    def test_find_vod_and_delay(self):
        vods = [{"id": "a", "start_ms": 0, "duration_s": 3600, "viewable": "public"},
                {"id": "b", "start_ms": 7_200_000, "duration_s": 3600, "viewable": "public"}]
        self.assertEqual(matcher.find_vod(vods, 600_000, 2_400_000)["id"], "a")
        self.assertEqual(matcher.find_vod(vods, 7_500_000, 9_000_000)["id"], "b")
        self.assertIsNone(matcher.find_vod(vods, 4_000_000, 6_000_000))
        # a 5 min stream delay shifts what real-world time the VOD covers
        self.assertEqual(matcher.find_vod(vods, 6_950_000, 7_150_000, delay_s=300)["id"], "b")


# ------------------------------------------------------------------ fake APIs

NOW = int(time.time() * 1000)
START = NOW - 3 * H             # match started 3 h ago
VOD_START = START - 1800_000    # streamer went live 30 min before the match
ME, STREAMER, MATE, TWIN = "puuid-me", "puuid-streamer", "puuid-mate", "puuid-twin"


def raw_match():
    def player(puuid, name, tag, team, agent):
        return {"puuid": puuid, "name": name, "tag": tag, "team_id": team, "agent": {"name": agent},
                "tier": {"name": "Gold 1"}, "stats": {"kills": 10, "deaths": 10, "assists": 2}}

    def kill(t, rnd, killer, victim, weapon="Vandal"):
        return {"time_in_match_in_ms": t, "time_in_round_in_ms": 20_000, "round": rnd,
                "killer": {"puuid": killer}, "victim": {"puuid": victim}, "weapon": {"name": weapon}}

    return {
        "metadata": {"match_id": "match-1", "map": {"name": "Ascent"}, "started_at": iso(START),
                     "game_length_in_ms": 2_400_000, "queue": {"id": "competitive", "name": "Competitive"}},
        "players": [player(ME, "Me", "0001", "Blue", "Jett"),
                    player(MATE, "MateStreams", "EUW", "Blue", "Sova"),
                    player(STREAMER, "TTV NovaFlick", "TTV", "Red", "Reyna"),
                    player(TWIN, "Lukey", "1234", "Red", "Omen")],
        "kills": [kill(300_000, 2, ME, STREAMER),
                  kill(900_000, 8, STREAMER, ME, "Sheriff"),
                  kill(1_200_000, 11, ME, TWIN),
                  kill(1_500_000, 14, TWIN, MATE)],
        "teams": [{"team_id": "Blue", "won": True, "rounds": {"won": 13, "lost": 7}},
                  {"team_id": "Red", "won": False, "rounds": {"won": 7, "lost": 13}}],
    }


# The teammate streams every evening and plays Valorant on stream: their history lines up.
MATE_VODS = [{"id": "v2", "title": "chill games", "start_ms": START - 600_000, "duration_s": 2 * 3600,
              "viewable": "public", "muted": [[1790, 60]]}]
MATE_VODS += [{"id": f"old{d}", "title": "", "start_ms": START - d * 24 * H, "duration_s": 3 * 3600,
               "viewable": "public", "muted": []} for d in (1, 2)]
MATE_HISTORY = [{"metadata": {"match_id": f"h{d}{i}", "started_at": iso(START - d * 24 * H + i * 50 * 60_000),
                              "game_length_in_ms": 35 * 60_000}} for d in (1, 2) for i in range(3)]


class FakeHenrik:
    def __init__(self):
        self.history_calls = []

    def account(self, name, tag):
        return {"puuid": ME, "region": "eu", "name": name, "tag": tag}

    def matches(self, region, platform, puuid, start=0, size=10, mode=None):
        if puuid == ME:
            if start > 0:
                raise HttpError(404, "no more")
            return [raw_match()]
        self.history_calls.append(puuid)
        return MATE_HISTORY + [raw_match()] if puuid == MATE else []


class FakeTwitch:
    USERS = {
        "novaflick": {"id": "1", "login": "novaflick", "display_name": "NovaFlick", "type": "affiliate", "image": ""},
        "matestreams": {"id": "2", "login": "matestreams", "display_name": "MateStreams", "type": "", "image": ""},
        "lukey": {"id": "3", "login": "lukey", "display_name": "Lukey", "type": "partner", "image": ""},
    }
    VODS = {
        "1": [{"id": "v1", "title": "valorant ranked", "start_ms": VOD_START, "duration_s": 4 * 3600,
               "viewable": "public", "muted": []}],
        "2": MATE_VODS,
        # Same-named big channel that was live during the match... playing GTA.
        "3": [{"id": "v3", "title": "🚨REACTS INTO MORE GTA 6🚨", "start_ms": START - H, "duration_s": 6 * 3600,
               "viewable": "public", "muted": []}],
    }
    CLIPS = {"1": [{"game_id": "516575"}], "2": [], "3": [{"game_id": "1234567"}, {"game_id": "509658"}]}

    def __init__(self):
        self.calls = []

    def users(self, logins):
        self.calls.append(("users", len(logins)))
        return {l: self.USERS[l] for l in logins if l in self.USERS}

    def channels(self, ids):
        games = {"1": "VALORANT", "2": "VALORANT", "3": "Just Chatting"}
        return {i: {"game": games.get(i, ""), "title": ""} for i in ids}

    def search(self, query, first=20):
        self.calls.append(("search", query))
        return []

    def clips(self, broadcaster_id, start_ms, end_ms):
        self.calls.append(("clips", broadcaster_id))
        assert start_ms < START < end_ms <= NOW + 1000
        return self.CLIPS.get(broadcaster_id, [])

    def archives(self, user_id, since_ms):
        self.calls.append(("videos", user_id))
        return self.VODS.get(user_id, [])


def run_scan(mappings=None, **overrides):
    cfg = dict(DEFAULTS, riot_id="Me#0001", henrik_api_key="x", twitch_client_id="x",
               twitch_client_secret="x", **overrides)
    maps = {"links": {}, "rejected": {}, "delays": {}}
    maps.update(mappings or {})
    twitch, henrik = FakeTwitch(), FakeHenrik()
    res = scanner.scan(cfg, henrik, twitch, scanner.Caches(persist=False), maps)
    return res, twitch, henrik, cfg


def by_login(res):
    return {s["login"]: s for s in res["matches"][0]["streamers"]}


class Pipeline(unittest.TestCase):
    def test_normalize(self):
        m = normalize_match(raw_match())
        self.assertEqual(m["start_ms"], START)
        self.assertEqual(m["teams"]["Blue"]["rounds_won"], 13)
        self.assertEqual(len(m["kills"]), 4)

    def test_enemy_streamer_verified_by_clips_with_correct_vod_time(self):
        res, _, henrik, cfg = run_scan()
        match = res["matches"][0]
        self.assertEqual((match["result"], match["score"]), ("win", "13-7"))
        enemy = by_login(res)["novaflick"]
        self.assertTrue(enemy["verified"])
        self.assertGreaterEqual(enemy["confidence"], 90)
        self.assertEqual([(e["kind"], e["round"]) for e in enemy["events"]], [("you_killed", 3), ("killed_you", 9)])
        # kill at match time 300 s, VOD started 1800 s before the match -> 2100 s into the VOD
        self.assertAlmostEqual(enemy["events"][0]["raw_s"], 2100, delta=1)
        self.assertAlmostEqual(enemy["match_raw_s"], 1800, delta=1)
        self.assertEqual(scanner.clip_url(enemy, enemy["events"][0], cfg, {}),
                         "https://www.twitch.tv/videos/v1?t=0h34m52s")  # 2100 - 8 s pre-roll
        self.assertNotIn(STREAMER, henrik.history_calls)  # clips settled it, no extra API call

    def test_gta_name_twin_is_buried(self):
        res, _, _, cfg = run_scan()
        twin = by_login(res)["lukey"]
        self.assertFalse(twin["verified"])
        self.assertLess(twin["confidence"], cfg["min_confidence"])  # hidden in the UI by default

    def test_teammate_verified_by_match_history(self):
        res, _, henrik, cfg = run_scan()
        mate = by_login(res)["matestreams"]
        self.assertIn(MATE, henrik.history_calls)
        self.assertTrue(mate["verified"])
        self.assertGreaterEqual(mate["confidence"], cfg["min_confidence"])
        self.assertEqual([e["kind"] for e in mate["events"]], ["team_view", "team_view"])
        self.assertFalse(mate["events"][0]["muted"])
        self.assertTrue(mate["events"][1]["muted"])  # 600 + 1200 = 1800 s falls in the 1790-1850 s mute

    def test_options_and_links(self):
        res, _, _, _ = run_scan(include_teammates=False, include_deaths=False)
        self.assertEqual({s["rel"] for s in res["matches"][0]["streamers"]}, {"enemy"})
        self.assertEqual([e["kind"] for e in by_login(res)["novaflick"]["events"]], ["you_killed"])

        res, _, _, _ = run_scan(mappings={"links": {TWIN: {"login": "lukey"}}})
        self.assertEqual(by_login(res)["lukey"]["confidence"], 100)  # your link overrides the evidence

        res, _, _, _ = run_scan(mappings={"rejected": {STREAMER: ["novaflick"]}})
        self.assertNotIn("novaflick", by_login(res))

    def test_new_events_diff(self):
        res, _, _, _ = run_scan()
        total = sum(len(s["events"]) for s in res["matches"][0]["streamers"])
        self.assertEqual(scanner.new_events(res, res), [])
        empty = dict(res, matches=[dict(m, streamers=[]) for m in res["matches"]])
        self.assertEqual(len(scanner.new_events(empty, res)), total)
        self.assertFalse(scanner.valid_webhook("https://evil.example/api/webhooks/1"))
        self.assertTrue(scanner.valid_webhook("https://discord.com/api/webhooks/1/abc"))


if __name__ == "__main__":
    unittest.main()
