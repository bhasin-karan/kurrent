# Kurrent

A dark, phone-first news dashboard that only shows stories several independent, established newsrooms are all reporting.

## Run it

On your Mac:
```
cd ~/Downloads/current
python3 server.py
```
It prints two addresses. Open the **iPhone / iPad** one (something like `http://192.168.1.23:8787`) in Safari on a device that's on the same Wi-Fi, then tap **Share > Add to Home Screen**. It opens full screen like an app, with its own icon.

The Mac has to be awake with `server.py` running for the phone to load it. The first load takes 10 to 20 seconds while it pulls feeds, then it refreshes every 10 minutes. No installs needed (standard-library Python 3.9+). Use `python3 server.py --local` to keep it on the Mac only.

## What's on it

- **Top line:** date, Santa Monica weather (or your location) and clocks for Santa Monica, Delhi and London, with +1 or −1 when a city is on another day. Tap the weather for the 6-day forecast.
- **Markets:** S&P 500, Apple, Reliance, Sensex with today's move. Tap for day and 52-week ranges plus market headlines. Quotes come from Yahoo Finance and can be up to 15 minutes old.
- **Sports:** Dodgers and Man United (last result, next game, Premier League table) and F1 (next race, last winner, standings). Scores from ESPN.
- **News:** Top Global, India, Delhi, USA, California, Los Angeles. Local tiles need 2+ outlets, everything else 3+ (adjustable).
- **Your interests:** Geopolitics, Science & Tech, Climate & Disasters.
- **Fun fact:** "On this day" from Wikipedia.

Change markets or teams in `sources.json` (`markets`, `teams`), push, and the next build picks them up.

## Using it

- **Ticker** along the top shows the highest-ranked confirmed stories. Tap one to open it; touch to pause.
- **Tiles** each follow one interest and rotate through its latest stories. Swipe sideways to flip, tap to open the full coverage list with links to every outlet. A tile pauses for a few seconds after you touch it, and a NEW tag marks stories that showed up since you opened the page.
- **Customize** (sliders icon): turn interests on or off, reorder them, size each tile S/M/L, set the minimum number of outlets, require a wire service, and set rotation speed. Settings are saved on each device.

If you see SSL certificate errors and installed Python from python.org, run `/Applications/Python\ 3.*/Install\ Certificates.command` once.

## How it decides what to show

1. **Allowlist only.** Articles come from the outlets in `sources.json` (AP, Reuters, BBC, NPR, NYT, Guardian, and so on). Google News feeds are used for extra coverage, but anything from an outlet that isn't on the list gets dropped.
2. **Group by event.** Headlines are grouped when they share enough weighted key terms (for example "Fed holds rates" and "Federal Reserve leaves rates unchanged").
3. **Corroboration filter.** A story shows only when N or more *different* outlets have reported it (default 3, adjustable in the page). "Wire confirmed" means AP, Reuters or AFP is among them.
4. **Ranking.** More outlets, wire coverage and recency rank higher. Reddit upvotes give a small boost. Social posts never count toward confirmation.

## Optional add-ons

| Env var | What it adds |
|---|---|
| `ANTHROPIC_API_KEY` | 2-sentence neutral summaries for each story, written only from the headlines and snippets collected, plus a 3-line daily brief. Uses `claude-haiku-5-5` (override with `CONSENSUS_MODEL`). |
| `X_BEARER_TOKEN` | Post counts on X for the top 15 stories. Requires a paid X API tier. Without a token this is skipped. |

Example: `ANTHROPIC_API_KEY=sk-... python3 server.py`

## Customizing

Everything lives in `sources.json`:
- `outlets` is the allowlist. `tier` 1 = wire services, 2 = major newsrooms, 3 = specialist/tech press. Removing an outlet removes it everywhere.
- `feeds` holds RSS URLs. An optional `"category"` (Sports, Finance, Tech...) tells it which tile a feed's stories belong to. `"outlet": "*"` means a mixed feed (Google News) that gets filtered against the allowlist.
- `reddit` lists the subreddits whose top posts feed the sidebar and buzz score.
- `settings.similarity_threshold`: raise it (0.30) if unrelated stories merge, lower it (0.20) if one story splits into several cards.

## Known limits

- AP and Reuters don't offer public RSS anymore, so they come through Google News searches. Their links go through a Google redirect, then land on the article.
- Feeds move or break over time. The "Source health" panel at the bottom right shows which ones failed.
- Reddit sometimes rate-limits anonymous requests. The page still works without it.
- Grouping uses keyword overlap, not full language understanding, so an odd merge or split can happen.
