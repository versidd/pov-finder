# POV Finder

**Watch your Valorant plays from the other side.** POV Finder looks at your recent matches, figures out which players were streaming on Twitch, and opens their saved broadcast (VOD) at the moment:

- **you killed them**, so you see their reaction,
- **they killed you**, so you see their POV,
- **you got a kill while a teammate was streaming**, so you see their reaction to your play.

It runs on your own computer as a small web app in your browser. You don't need to install any packages, only Python. The clips play in Twitch's own player, and nothing is downloaded.

## Try it first (no setup needed)

```
python run.py --demo
```

This opens the interface with made-up players, so you can click around. The video player shows an error in demo mode because the demo VODs don't exist.

## Setup (once, about 5 minutes)

You need two free API keys. Each person uses their own.

1. **Python 3.9 or newer.** Check with `python --version`. You can get it from [python.org](https://www.python.org/downloads/) or the Microsoft Store.
2. **A HenrikDev API key** (for Valorant match data). Log in with Discord at <https://api.henrikdev.xyz/dashboard/>, open **API Keys**, then generate a **Basic** key.
3. **A Twitch app** (for the official Twitch API). Go to <https://dev.twitch.tv/console/apps/create>. Twitch requires 2FA on your account for this.
   - Name: anything, for example `my-pov-finder`
   - OAuth Redirect URL: `http://localhost`
   - Category: Analytics Tool
   - Client type: Confidential
   - After creating it, open **Manage**, copy the **Client ID**, press **New Secret** and copy the secret.
4. **Start it.** On Windows, double-click `start.bat`. On macOS or Linux, run `python3 run.py`. A browser tab opens at <http://localhost:8765>. Open **Settings**, paste your keys, enter your Riot ID (`Name#TAG`) and press **Scan**.

Your keys are saved only in `data/config.json` on your computer.

## How it finds streamers

Riot doesn't say who streams, so POV Finder guesses from names and then demands evidence:

1. **Name guesses.** From each player's Riot name it builds likely Twitch names. For example, `TTV Nova#TTV` gives `nova`, `ttvnova`, `nova_ttv`, and so on. For names that hint at streaming, it also uses Twitch's channel search.
2. **Was that channel live during your match?** If not, the guess is dropped. If it was, the channel is only a *suspect*, because a channel with the same name can be live with a completely different game.
3. **Evidence:**
   - **Clips.** Clips viewers made on that channel during your match show the game category. VALORANT clips confirm the streamer. Other categories rule them out.
   - **Match history.** The player's other recent matches are compared with the channel's broadcasts. A real streamer is live for far more of their matches than chance would explain.
   - **Stream title.** A title about Valorant helps a little. A title about another game counts heavily against the channel.
4. **Confidence score.** Each result gets one, and you can hover it to see the reasons. **✓ Verified** means clips or match history confirmed it. A name match alone is never shown.

You can correct it too. **✓ It's them** confirms a channel, and **✕ Not them** blocks it. Some streamers use a Twitch name unrelated to their Riot name, and name guessing can't find those. If you know who someone is, open **All players in this match**, type their Twitch name, and press **Link**.

## Timing and stream delay

The clip position is worked out from Riot's match start time, the kill's time in the match, and when the broadcast started. Clips start 8 seconds before the kill (you can change that in Settings).

Many bigger streamers delay their stream on purpose, often by 1–3 minutes, so a clip can land a round early. Each clip tells you what to look for, for example *"round 7, 4–2 on the scoreboard (their team first)"*. If the stream shows something else, use the **±1m / ±30s / ±5s** buttons until it matches, then press **Always shift <name> by Ns**. That streamer's clips stay correct from then on.

If the embedded player stays black (some VODs are subscriber-only), use **Open on Twitch ↗**.

## Good to know

- **VODs expire.** Twitch keeps past broadcasts for 7 days on most channels, 14 for affiliates and up to 60 for partners. Scan regularly.
- **Rate limits.** The free HenrikDev key is rate-limited, so a first big scan can take a minute or two. After that, results are cached.
- **Your data stays local.** Keys, results and links live in the `data/` folder. The app only listens on `127.0.0.1`, and only its own page can use its API.
- **Finished matches only.** POV Finder never reads your live game, so it can't be used for stream sniping.
- **Optional:** in Settings, POV Finder can rescan automatically and post new clips to a Discord webhook.

## Respect the streamers

The footage belongs to the streamers. Watch it in Twitch's player, clip it on Twitch if you want to keep it, and ask the streamer before using it in your own videos.

## Host it for your friends

POV Finder also has a **server mode**. You run one shared copy, for example on a home server behind Tailscale. Friends open it in their browser with a personal invite link, each with their own profile, while your API keys stay on the server. See **[deploy/README-server.md](deploy/README-server.md)** for the step-by-step guide (Proxmox LXC + Tailscale Funnel).

## Command-line options

```
python run.py                 start the app
python run.py --demo          try the interface with made-up data
python run.py --port 8766     use another port
python run.py --no-browser    don't open a browser tab
python run.py --scan          scan once and print the clip links in the terminal
python run.py --server        server mode for friends (settings from POV_* env variables)
python run.py --new-admin-link   server mode: print a fresh one-time admin login link
python -m unittest discover -s tests -v    run the offline tests
```

## Project layout

| Path | What it is |
|---|---|
| `povfinder/henrik.py` | HenrikDev API: account lookup, match history, kill timeline |
| `povfinder/twitch.py` | Twitch Helix API: users, channels, search, clips, past broadcasts |
| `povfinder/matcher.py` | Name guesses, evidence and confidence scoring, VOD overlap, kill events |
| `povfinder/scanner.py` | The scan pipeline, caching and Discord notifications |
| `povfinder/server.py` | Local web server and JSON API |
| `web/` | The interface (HTML/CSS/JS) |
| `tests/` | Offline tests with fake APIs |
| `data/` | Created on first run, never committed: your config, links, results and cache |

## Disclaimer

POV Finder isn't endorsed by Riot Games and doesn't reflect the views or opinions of Riot Games or anyone officially involved in producing or managing Riot Games properties. Riot Games and all associated properties are trademarks or registered trademarks of Riot Games, Inc.

Valorant match data comes from the unofficial [HenrikDev API](https://docs.henrikdev.xyz/). Twitch data comes from the official [Twitch API](https://dev.twitch.tv/docs/api/). POV Finder isn't affiliated with Twitch.
