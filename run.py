"""POV Finder launcher.

    python run.py            start the app (opens http://localhost:8765)
    python run.py --demo     try the UI with made-up data, no keys needed
    python run.py --scan     one scan in the terminal, prints clip links
    python run.py --server   server mode for friends (see deploy/README-server.md)
"""
import argparse
import sys


def cli_scan():
    from povfinder import scanner
    from povfinder.config import RESULTS_PATH, load_config, load_mappings
    from povfinder.henrik import HenrikClient
    from povfinder.twitch import TwitchClient
    from povfinder.util import ConfigError, HttpError, write_json

    cfg, maps, caches = load_config(), load_mappings(), scanner.Caches()
    try:
        henrik = HenrikClient(cfg["henrik_api_key"], print)
        twitch = TwitchClient(cfg["twitch_client_id"], cfg["twitch_client_secret"], print)
        res = scanner.scan(cfg, henrik, twitch, caches, maps, log=print)
    except (ConfigError, HttpError) as e:
        sys.exit(f"Error: {e}")
    finally:
        caches.save()
    write_json(RESULTS_PATH, res)
    for m in res["matches"]:
        for s in m["streamers"]:
            if s["confidence"] < cfg["min_confidence"]:
                continue
            print(f'\n{m["map"]} {m["mode"]} - twitch.tv/{s["login"]} = {s["riot"]} '
                  f'({s["rel"]}, {s["confidence"]}% sure)')
            for e in s["events"]:
                text = scanner.KIND_TEXT[e["kind"]].format(riot=s["riot"], victim=e["victim"])
                print(f'   R{e["round"]:<2} {text:<45} {scanner.clip_url(s, e, cfg, maps["delays"])}')
    print(f'\n{res["stats"]}')


def load_env_file(path):
    import os
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def server_mode(args):
    from povfinder.multi import load_settings, new_admin_link, serve_multi

    if args.env_file:
        load_env_file(args.env_file)
    settings, missing = load_settings()
    if args.new_admin_link:
        print(new_admin_link(settings))
        return
    if missing:
        sys.exit("Missing settings: " + ", ".join(missing) + " (see deploy/povfinder.env.example)")
    try:
        serve_multi(settings)
    except OSError as e:
        sys.exit(f"Couldn't start on port {settings['port']} ({e}).")


def main():
    if sys.version_info < (3, 9):
        sys.exit("POV Finder needs Python 3.9 or newer.")
    try:
        sys.stdout.reconfigure(errors="replace")
    except AttributeError:
        pass
    ap = argparse.ArgumentParser(description="Watch your Valorant kills from the streamer's side.")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true", help="don't open the browser automatically")
    ap.add_argument("--demo", action="store_true", help="show the UI with made-up data")
    ap.add_argument("--scan", action="store_true", help="run one scan in the terminal")
    ap.add_argument("--server", action="store_true",
                    help="server mode for friends (settings from POV_* environment variables)")
    ap.add_argument("--env-file", help="load POV_* variables from this KEY=VALUE file (server mode)")
    ap.add_argument("--new-admin-link", action="store_true",
                    help="server mode: print a fresh one-time admin login link and exit")
    args = ap.parse_args()
    if args.scan:
        return cli_scan()
    if args.server or args.new_admin_link:
        return server_mode(args)
    from povfinder.server import serve
    try:
        serve(args.port, not args.no_browser, args.demo)
    except OSError as e:
        sys.exit(f"Couldn't start on port {args.port} ({e}). Is it already running? Try --port 8766")


if __name__ == "__main__":
    main()
