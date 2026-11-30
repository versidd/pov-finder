"""User settings (data/config.json) and player <-> Twitch links (data/mappings.json)."""
import os
import threading

from .util import DATA_DIR, read_json, write_json

CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
MAPPINGS_PATH = os.path.join(DATA_DIR, "mappings.json")
RESULTS_PATH = os.path.join(DATA_DIR, "results.json")

REGIONS = ("na", "eu", "ap", "kr", "latam", "br")
DEEP_SEARCH = ("off", "hinted", "all")

DEFAULTS = {
    "riot_id": "",                 # Name#TAG
    "region": "",                  # blank = taken from your Riot account
    "platform": "pc",
    "henrik_api_key": "",
    "twitch_client_id": "",
    "twitch_client_secret": "",
    "lookback_days": 14,
    "max_matches": 60,
    "modes": [],                   # [] = every mode, else e.g. ["competitive", "unrated"]
    "include_teammates": True,     # teammates' streams reacting to your kills
    "include_deaths": True,        # streamers' POV when they killed you
    "deep_search": "hinted",       # Twitch channel search: off | hinted (TTV-ish names) | all
    "min_confidence": 50,
    "preroll_seconds": 8,
    "global_offset_seconds": 0,
    "watch_interval_minutes": 0,   # 0 = off; otherwise rescan automatically
    "discord_webhook_url": "",
}
SECRETS = ("henrik_api_key", "twitch_client_secret", "discord_webhook_url")
LIMITS = {
    "lookback_days": (1, 60),
    "max_matches": (1, 300),
    "min_confidence": (0, 100),
    "preroll_seconds": (0, 120),
    "global_offset_seconds": (-600, 600),
    "watch_interval_minutes": (0, 1440),
}

_lock = threading.Lock()


def load_config():
    cfg = dict(DEFAULTS)
    saved = read_json(CONFIG_PATH, {})
    if isinstance(saved, dict):
        cfg.update({k: v for k, v in saved.items() if k in DEFAULTS})
    return cfg


def _coerce(key, value):
    default = DEFAULTS[key]
    if isinstance(default, bool):
        return value if isinstance(value, bool) else str(value).lower() in ("1", "true", "yes", "on")
    if isinstance(default, int):
        lo, hi = LIMITS.get(key, (-10 ** 9, 10 ** 9))
        return max(lo, min(hi, int(float(value))))
    if isinstance(default, list):
        items = value if isinstance(value, list) else str(value).split(",")
        return [str(x).strip().lower() for x in items if str(x).strip()]
    return str(value).strip()


def update_config(changes, clear=()):
    """Merge changes into the saved config. Empty secret fields keep the stored secret."""
    with _lock:
        cfg = load_config()
        for key, value in (changes or {}).items():
            if key not in DEFAULTS:
                continue
            if key in SECRETS and (value is None or str(value).strip() == ""):
                continue
            try:
                cfg[key] = _coerce(key, value)
            except (TypeError, ValueError):
                continue
        for key in clear or ():
            if key in SECRETS:
                cfg[key] = ""
        cfg["region"] = cfg["region"].lower() if cfg["region"].lower() in REGIONS else ""
        cfg["platform"] = "console" if cfg["platform"].lower() == "console" else "pc"
        if cfg["deep_search"] not in DEEP_SEARCH:
            cfg["deep_search"] = "hinted"
        write_json(CONFIG_PATH, cfg, pretty=True)
        return cfg


def public_config(cfg):
    """Config safe to hand to the browser: secrets replaced by 'is it set?' flags."""
    out = {k: v for k, v in cfg.items() if k not in SECRETS}
    out["secrets_set"] = {k: bool(cfg.get(k)) for k in SECRETS}
    return out


def load_mappings(path=None):
    m = read_json(path or MAPPINGS_PATH, {})
    m = m if isinstance(m, dict) else {}
    return {
        "links": m.get("links") or {},        # puuid -> {"login": ..., "riot": "Name#TAG"}
        "rejected": m.get("rejected") or {},  # puuid -> [logins that are NOT this player]
        "delays": m.get("delays") or {},      # twitch login -> stream delay in seconds
    }


def edit_mappings(fn, path=None):
    with _lock:
        m = load_mappings(path)
        fn(m)
        write_json(path or MAPPINGS_PATH, m, pretty=True)
        return m


# Settings a friend may change in server mode (API keys, webhooks and auto-scan stay server-side).
PROFILE_KEYS = ("riot_id", "region", "platform", "lookback_days", "max_matches", "modes",
                "include_teammates", "include_deaths", "deep_search", "min_confidence",
                "preroll_seconds", "global_offset_seconds")


def coerce_profile(current, changes, caps):
    """Merge allowed profile changes, clamped to the server's caps {key: max}."""
    out = dict(current)
    for key, value in (changes or {}).items():
        if key not in PROFILE_KEYS:
            continue
        try:
            out[key] = _coerce(key, value)
        except (TypeError, ValueError):
            continue
    for key, cap in caps.items():
        out[key] = min(out[key], cap)
    out["region"] = out["region"].lower() if out["region"].lower() in REGIONS else ""
    out["platform"] = "console" if out["platform"].lower() == "console" else "pc"
    if out["deep_search"] not in DEEP_SEARCH:
        out["deep_search"] = "hinted"
    return out
