"""
Non-news data for Current: market quotes, team scores/fixtures, F1, and a daily fun fact.
Every fetcher fails soft: errors land in the status list and the page hides that part.
"""

import json
import time
import urllib.parse
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from aggregator import http_get

LA = ZoneInfo("America/Los_Angeles")


def _json(url, headers=None, timeout=15):
    return json.loads(http_get(url, timeout=timeout, headers=headers))


def _status(name, ok, count=0, error=""):
    return {"url": name, "outlet": "data", "ok": ok, "count": count, "error": error[:200]}


# ---------------------------------------------------------------- markets

def fetch_quote(sym):
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?range=1d&interval=15m"
    res = _json(url, headers={"Accept": "application/json"})["chart"]["result"][0]
    m = res["meta"]
    closes = [c for c in (res.get("indicators", {}).get("quote", [{}])[0].get("close") or []) if c is not None]
    price = m.get("regularMarketPrice") or (closes[-1] if closes else None)
    prev = m.get("previousClose") or m.get("chartPreviousClose")
    period = (m.get("currentTradingPeriod") or {}).get("regular") or {}
    now = time.time()
    is_open = bool(period) and period.get("start", 0) <= now <= period.get("end", 0)
    return {
        "price": price,
        "prev_close": prev,
        "change": (price - prev) if price is not None and prev else None,
        "change_pct": ((price - prev) / prev * 100) if price is not None and prev else None,
        "currency": m.get("currency", ""),
        "day_high": m.get("regularMarketDayHigh"),
        "day_low": m.get("regularMarketDayLow"),
        "high_52w": m.get("fiftyTwoWeekHigh"),
        "low_52w": m.get("fiftyTwoWeekLow"),
        "as_of": m.get("regularMarketTime"),
        "exchange": m.get("fullExchangeName") or m.get("exchangeName", ""),
        "is_open": is_open,
        "spark": [round(c, 2) for c in closes][-40:],
    }


def fetch_markets(cfg, status):
    out = []
    for q in cfg.get("markets", []):
        try:
            data = fetch_quote(q["symbol"])
            out.append({**q, **data})
            status.append(_status(f"quote {q['symbol']}", True, 1))
        except Exception as e:
            out.append({**q, "price": None})
            status.append(_status(f"quote {q['symbol']}", False, 0, f"{type(e).__name__}: {e}"))
    return out


# ---------------------------------------------------------------- team sports (ESPN public JSON)

def _score(v):
    if isinstance(v, dict):
        return v.get("displayValue") or (str(int(v["value"])) if v.get("value") is not None else None)
    return str(v) if v not in (None, "") else None


def _parse_events(data, team_id):
    games = []
    for ev in data.get("events", []):
        comp = (ev.get("competitions") or [{}])[0]
        st = (comp.get("status") or ev.get("status") or {}).get("type", {})
        comps = comp.get("competitors", [])
        me = next((c for c in comps if str(c.get("id") or c.get("team", {}).get("id")) == str(team_id)), None)
        opp = next((c for c in comps if c is not me), None)
        if not me or not opp:
            continue
        league = (ev.get("league") or {}).get("abbreviation") or (comp.get("type") or {}).get("abbreviation") or ""
        games.append({
            "date": ev.get("date"),
            "name": ev.get("shortName") or ev.get("name"),
            "home": me.get("homeAway") == "home",
            "opponent": opp.get("team", {}).get("displayName") or opp.get("team", {}).get("name"),
            "opponent_short": opp.get("team", {}).get("abbreviation") or opp.get("team", {}).get("shortDisplayName"),
            "score_us": _score(me.get("score")),
            "score_them": _score(opp.get("score")),
            "winner": me.get("winner"),
            "state": st.get("state"),  # pre / in / post
            "completed": st.get("completed"),
            "detail": st.get("shortDetail") or st.get("detail"),
            "venue": (comp.get("venue") or {}).get("fullName"),
            "competition": (ev.get("seasonType") or {}).get("name") or league,
        })
    return games


def fetch_team(team, status):
    base = f"https://site.api.espn.com/apis/site/v2/sports/{team['sport']}/{team['league']}/teams/{team['espn_id']}"
    games, errors = [], []
    urls = [f"{base}/schedule"]
    if team["sport"] == "soccer":
        urls.append(f"{base}/schedule?fixture=true")
    year = datetime.now(LA).year
    for u in urls:
        try:
            games += _parse_events(_json(u), team["espn_id"])
        except Exception as e:
            errors.append(f"{type(e).__name__}: {e}")
    if team["sport"] == "baseball":
        if not any(g["state"] in ("pre", "in") for g in games):
            try:  # offseason: next year's schedule
                games += _parse_events(_json(f"{base}/schedule?season={year + 1}"), team["espn_id"])
            except Exception:
                pass
        if not any(g["state"] == "post" for g in games):
            for q in (f"season={year}&seasontype=3", f"season={year}&seasontype=2"):
                try:  # last results from this season (postseason first)
                    games += _parse_events(_json(f"{base}/schedule?{q}"), team["espn_id"])
                except Exception:
                    pass
    # dedupe by date+opponent, sort
    seen, uniq = set(), []
    for g in sorted(games, key=lambda g: g["date"] or ""):
        k = (g["date"], g["opponent"])
        if k not in seen:
            seen.add(k)
            uniq.append(g)
    live = [g for g in uniq if g["state"] == "in"]
    past = [g for g in uniq if g["state"] == "post"]
    nxt = [g for g in uniq if g["state"] == "pre"]
    out = {"id": team["id"], "name": team["name"], "short": team["short"], "color": team["color"],
           "keywords": team["keywords"], "kind": "team",
           "live": live[0] if live else None,
           "recent": past[-5:][::-1],
           "upcoming": nxt[:5],
           "standings": None}
    if team["sport"] == "soccer":
        try:
            st = _json(f"https://site.api.espn.com/apis/v2/sports/soccer/{team['league']}/standings")
            entries = (st.get("children") or [{}])[0].get("standings", {}).get("entries", [])
            rows = []
            for e in entries:
                stats = {s.get("name"): s.get("displayValue", s.get("value")) for s in e.get("stats", [])}
                rows.append({"team": e.get("team", {}).get("displayName"), "id": str(e.get("team", {}).get("id")),
                             "rank": int(float(stats.get("rank") or 0)) or None,
                             "points": stats.get("points"), "played": stats.get("gamesPlayed"),
                             "gd": stats.get("pointDifferential")})
            rows.sort(key=lambda r: r["rank"] or 99)
            out["standings"] = {"title": "Premier League", "rows": rows}
        except Exception as e:
            errors.append(f"standings {type(e).__name__}: {e}")
    ok = bool(uniq)
    status.append(_status(f"scores {team['short']}", ok, len(uniq), "; ".join(errors)))
    return out


# ---------------------------------------------------------------- F1 (Jolpica, the Ergast successor)

def _espn_f1(team):
    E = "https://site.api.espn.com/apis/site/v2/sports/racing/f1"
    out = {"id": team["id"], "name": team["name"], "short": team["short"], "color": team["color"],
           "keywords": team["keywords"], "kind": "f1", "next": None, "last": None, "standings": None, "season_over": False}
    sb = _json(f"{E}/scoreboard")
    now = datetime.now(timezone.utc).isoformat()[:16]
    cal = (sb.get("leagues") or [{}])[0].get("calendar", [])
    clean = lambda n: (n or "").replace("Qatar Airways ", "").replace("Etihad Airways ", "").replace("Formula 1 ", "")
    upcoming = [c for c in cal if (c.get("endDate") or "") > now]
    if upcoming:
        c = upcoming[0]
        out["next"] = {"name": clean(c.get("label")), "date": c.get("startDate"), "circuit": None, "place": ""}
    else:
        out["season_over"] = True
        try:
            nxt = (_json(f"{E}/scoreboard?dates={datetime.now(LA).year + 1}").get("leagues") or [{}])[0].get("calendar", [])
            fut = [c for c in nxt if (c.get("endDate") or "") > now]
            if fut:
                out["next"] = {"name": clean(fut[0].get("label")), "date": fut[0].get("startDate"), "circuit": None, "place": ""}
        except Exception:
            pass
    for ev in sb.get("events", []):
        race = next((c for c in ev.get("competitions", []) if (c.get("type") or {}).get("abbreviation") == "Race"), None)
        circ = ev.get("circuit") or {}
        place = ", ".join(x for x in [(circ.get("address") or {}).get("city"), (circ.get("address") or {}).get("country")] if x)
        if race and ((race.get("status") or {}).get("type") or {}).get("completed"):
            comps = sorted(race.get("competitors", []), key=lambda c: c.get("order") or 99)
            out["last"] = {"name": clean(ev.get("name")), "date": race.get("date"), "circuit": circ.get("fullName"), "place": place,
                           "podium": [{"pos": str(c.get("order")), "driver": (c.get("athlete") or {}).get("displayName"),
                                       "team": (c.get("vehicle") or {}).get("manufacturer") or ""} for c in comps[:3]]}
        elif race and out["next"] and clean(ev.get("name")) == out["next"]["name"]:
            out["next"].update({"date": race.get("date") or out["next"]["date"], "circuit": circ.get("fullName"), "place": place})
    try:
        st = _json("https://site.api.espn.com/apis/v2/sports/racing/f1/standings")
        kids = st.get("children") or [st]
        drivers = next((k for k in kids if "driver" in (k.get("name") or k.get("abbreviation") or "").lower()), kids[0])
        rows = []
        for e in drivers.get("standings", {}).get("entries", [])[:10]:
            stats = {x.get("name"): x.get("displayValue", x.get("value")) for x in e.get("stats", [])}
            who = e.get("athlete") or e.get("team") or {}
            rows.append({"rank": int(float(stats.get("rank") or len(rows) + 1)), "team": who.get("displayName") or who.get("name"),
                         "points": stats.get("championshipPts") or stats.get("points"), "sub": None})
        if rows:
            out["standings"] = {"title": f'{datetime.now(LA).year} Drivers', "rows": rows}
    except Exception:
        pass
    return out


def fetch_f1(team, status):
    try:
        out = _espn_f1(team)
        if out["next"] or out["last"]:
            status.append(_status("F1 (ESPN)", True, 1))
            return out
    except Exception as e:
        status.append(_status("F1 (ESPN)", False, 0, f"{type(e).__name__}: {e}"))
    return _jolpica_f1(team, status)


def _jolpica_f1(team, status):
    J = "https://api.jolpi.ca/ergast/f1"
    out = {"id": team["id"], "name": team["name"], "short": team["short"], "color": team["color"],
           "keywords": team["keywords"], "kind": "f1", "next": None, "last": None, "standings": None, "season_over": False}
    errors = []

    def race_obj(r):
        loc = r.get("Circuit", {}).get("Location", {})
        when = r.get("date", "") + ("T" + r["time"] if r.get("time") else "T12:00:00Z")
        return {"name": r.get("raceName"), "round": r.get("round"), "season": r.get("season"), "date": when,
                "circuit": r.get("Circuit", {}).get("circuitName"),
                "place": ", ".join(x for x in [loc.get("locality"), loc.get("country")] if x)}
    try:
        races = _json(f"{J}/current/next.json")["MRData"]["RaceTable"]["Races"]
        if races:
            out["next"] = race_obj(races[0])
        else:
            out["season_over"] = True
            yr = datetime.now(LA).year + 1
            nxt = _json(f"{J}/{yr}.json")["MRData"]["RaceTable"]["Races"]
            if nxt:
                out["next"] = race_obj(nxt[0])
    except Exception as e:
        errors.append(f"next {type(e).__name__}: {e}")
    try:
        last = _json(f"{J}/current/last/results.json")["MRData"]["RaceTable"]["Races"]
        if last:
            r = last[0]
            out["last"] = {**race_obj(r), "podium": [
                {"pos": x.get("position"), "driver": f'{x["Driver"].get("givenName", "")} {x["Driver"].get("familyName", "")}'.strip(),
                 "team": x.get("Constructor", {}).get("name")} for x in r.get("Results", [])[:3]]}
    except Exception as e:
        errors.append(f"last {type(e).__name__}: {e}")
    try:
        sl = _json(f"{J}/current/driverStandings.json")["MRData"]["StandingsTable"]["StandingsLists"]
        if sl:
            out["standings"] = {"title": f'{sl[0].get("season")} Drivers', "rows": [
                {"rank": int(d.get("position", 0)), "team": f'{d["Driver"].get("givenName", "")} {d["Driver"].get("familyName", "")}'.strip(),
                 "points": d.get("points"), "sub": (d.get("Constructors") or [{}])[0].get("name")} for d in sl[0].get("DriverStandings", [])[:10]]}
    except Exception as e:
        errors.append(f"standings {type(e).__name__}: {e}")
    status.append(_status("F1", bool(out["next"] or out["last"]), 1, "; ".join(errors)))
    return out


# ---------------------------------------------------------------- fun fact (Wikipedia "On this day")

def fetch_facts(status):
    today = datetime.now(LA)
    url = f"https://api.wikimedia.org/feed/v1/wikipedia/en/onthisday/selected/{today:%m}/{today:%d}"
    try:
        data = _json(url, headers={"Accept": "application/json", "Api-User-Agent": "Current news dashboard (github.com/bhasin-karan/current)"})
        facts = []
        for item in data.get("selected", []):
            page = (item.get("pages") or [{}])[0]
            link = ((page.get("content_urls") or {}).get("mobile") or {}).get("page") or ((page.get("content_urls") or {}).get("desktop") or {}).get("page")
            facts.append({"year": item.get("year"), "text": item.get("text"),
                          "title": (page.get("titles") or {}).get("normalized"),
                          "extract": (page.get("extract") or "")[:400], "url": link})
        # mix of eras, most interesting first-ish: spread across the list
        facts = [f for f in facts if f["text"]]
        step = max(1, len(facts) // 6)
        picked = facts[::step][:6]
        status.append(_status("fun fact (Wikipedia)", True, len(picked)))
        return {"date": today.strftime("%B %-d"), "items": picked}
    except Exception as e:
        status.append(_status("fun fact (Wikipedia)", False, 0, f"{type(e).__name__}: {e}"))
        return {"date": today.strftime("%B %-d"), "items": []}


def fetch_all(cfg, log=print):
    status = []
    markets = fetch_markets(cfg, status)
    sports = []
    for t in cfg.get("teams", []):
        try:
            sports.append(fetch_f1(t, status) if t["sport"] == "f1" else fetch_team(t, status))
        except Exception as e:
            status.append(_status(f"scores {t.get('short')}", False, 0, f"{type(e).__name__}: {e}"))
    facts = fetch_facts(status)
    log(f"extras: {sum(1 for m in markets if m.get('price'))}/{len(markets)} quotes, {len(sports)} sports cards, {len(facts['items'])} facts")
    return {"markets": markets, "sports": sports, "facts": facts, "weather_place": cfg.get("weather"), "status": status}
