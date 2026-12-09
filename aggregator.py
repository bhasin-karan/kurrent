"""
The Consensus: news aggregator.

Pulls headlines from vetted outlets (direct RSS + Google News, filtered to the
allowlist), Reddit, and optionally X. Groups articles about the same story,
then keeps only stories that several independent newsrooms are reporting.

Standard library only. No pip installs needed.
"""

import concurrent.futures as cf
import hashlib
import html
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

HERE = os.path.dirname(os.path.abspath(__file__))
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) TheConsensus/1.0 (personal news dashboard)"

STOPWORDS = set("""
a an the and or but if of on in to for from by with at as is are was were be been being it its this that these those
he she they them his her their we you your our i me my not no yes do does did done has have had will would can could
should may might must shall into over under after before about against between during without within up down out off
new news says said say tells told amid after first last more most less least just than then there here what which who
whom whose when where why how all any both each few other some such only own same so too very also yet still one two
three four five six seven eight nine ten year years day days week weeks month months today tonight live update updates
latest report reports reported video photos watch analysis opinion explainer key takeaways us u.s uk via per vs
""".split())

TIER_WEIGHT = {1: 1.6, 2: 1.0, 3: 0.7}
REDDIT_HINTS = {"sports": "Sports", "soccer": "Sports", "nba": "Sports", "nfl": "Sports",
                "economics": "Finance", "business": "Finance", "technology": "Tech", "science": "Science",
                "geopolitics": "Geopolitics", "politics": "Politics"}


# ---------------------------------------------------------------- helpers

def load_config(path=None):
    with open(path or os.path.join(HERE, "sources.json")) as f:
        return json.load(f)


import threading
_google_gate = threading.Semaphore(2)  # Google News rate-limits bursts


def _get(url, timeout, headers):
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def http_get(url, timeout=12, headers=None):
    gate = _google_gate if "news.google.com" in url else None
    for attempt in range(3):
        try:
            if gate:
                with gate:
                    data = _get(url, timeout, headers)
                    time.sleep(0.8)
                    return data
            return _get(url, timeout, headers)
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < 2:
                time.sleep(4 * (attempt + 1))
                continue
            raise


TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")


def clean(s):
    if not s:
        return ""
    s = html.unescape(TAG_RE.sub(" ", s))
    return WS_RE.sub(" ", s).strip()


def lname(tag):
    return tag.rsplit("}", 1)[-1] if isinstance(tag, str) else ""


def parse_date(s):
    if not s:
        return None
    s = s.strip()
    d = None
    try:
        d = parsedate_to_datetime(s)
    except Exception:
        try:
            d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        except Exception:
            return None
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.timestamp()


def domain_of(url):
    try:
        host = urllib.parse.urlparse(url).hostname or ""
    except Exception:
        return ""
    return host.lower().removeprefix("www.")


class OutletIndex:
    """Maps domains and names to outlet keys from the allowlist."""

    def __init__(self, outlets):
        self.outlets = outlets
        self.by_domain = {}
        self.by_name = {}
        for key, o in outlets.items():
            for d in o["domains"]:
                self.by_domain[d] = key
            self.by_name[o["name"].lower()] = key
        # common name variants seen in Google News <source> tags
        extra = {"associated press": "ap", "the associated press": "ap", "ap news": "ap",
                 "bbc news": "bbc", "the new york times": "nyt", "the washington post": "wapo",
                 "the wall street journal": "wsj", "financial times": "ft", "guardian": "guardian",
                 "npr news": "npr", "cbs news": "cbs", "nbc news": "nbc", "abc news": "abc",
                 "al jazeera english": "aljazeera", "deutsche welle": "dw", "pbs": "pbs",
                 "south china morning post": "scmp", "reuters.com": "reuters"}
        for name, key in extra.items():
            if key in outlets:
                self.by_name.setdefault(name, key)

    def from_domain(self, dom):
        dom = (dom or "").lower().removeprefix("www.")
        while dom:
            if dom in self.by_domain:
                return self.by_domain[dom]
            if "." not in dom:
                break
            dom = dom.split(".", 1)[1]
        return None

    def from_name(self, name):
        return self.by_name.get((name or "").strip().lower())


# ---------------------------------------------------------------- feed parsing

def parse_feed(raw):
    """Parse RSS 2.0, Atom, or RDF into a list of dicts."""
    root = ET.fromstring(raw)
    items = []
    for el in root.iter():
        if lname(el.tag) not in ("item", "entry"):
            continue
        it = {"title": "", "link": "", "desc": "", "date": None, "source_name": "", "source_url": ""}
        for c in el:
            n = lname(c.tag)
            text = (c.text or "").strip()
            if n == "title":
                it["title"] = clean(text)
            elif n == "link":
                href = c.attrib.get("href")
                rel = c.attrib.get("rel", "alternate")
                if href and rel == "alternate":
                    it["link"] = href
                elif text and not it["link"]:
                    it["link"] = text
            elif n in ("description", "summary") and not it["desc"]:
                it["desc"] = clean(text)
            elif n == "content" and not it["desc"]:
                it["desc"] = clean(text)
            elif n in ("pubDate", "published", "updated", "date") and not it["date"]:
                it["date"] = parse_date(text)
            elif n == "source":
                it["source_name"] = text
                it["source_url"] = c.attrib.get("url", "")
        if it["title"] and it["link"]:
            items.append(it)
    return items


def fetch_feed(feed, idx, max_age):
    """Returns (articles, status)."""
    url = feed["url"]
    status = {"url": url, "outlet": feed["outlet"], "ok": False, "count": 0, "error": ""}
    try:
        raw = http_get(url)
        items = parse_feed(raw)
    except Exception as e:
        status["error"] = f"{type(e).__name__}: {e}"[:200]
        return [], status

    now = time.time()
    out = []
    is_google = "news.google.com" in url
    for it in items:
        key = feed["outlet"]
        title = it["title"]
        if is_google:
            # Google News titles look like "Headline - Outlet"; source tag names the outlet
            gkey = idx.from_domain(domain_of(it["source_url"])) or idx.from_name(it["source_name"])
            if key == "*":
                key = gkey
            if it["source_name"] and title.endswith(" - " + it["source_name"]):
                title = title[: -(len(it["source_name"]) + 3)]
            else:
                title = re.sub(r"\s+-\s+[^-]{2,40}$", "", title)
            # Google descriptions are just a link list; not useful
            it["desc"] = ""
        if not key or key == "*" or key not in idx.outlets:
            continue  # not on the allowlist: drop
        ts = it["date"] or now
        if now - ts > max_age * 3600:
            continue
        out.append({
            "outlet": key,
            "title": title.strip(),
            "url": it["link"],
            "desc": it["desc"][:400],
            "ts": ts,
            "via": "rss",
            "hint": feed.get("category"),
            "region": feed.get("region"),
        })
    status["ok"] = True
    status["count"] = len(out)
    return out, status


# ---------------------------------------------------------------- reddit

def fetch_reddit(sub, idx, max_age):
    status = {"url": f"reddit.com/r/{sub}", "outlet": "reddit", "ok": False, "count": 0, "error": ""}
    posts, articles = [], []
    try:
        raw = http_get(f"https://www.reddit.com/r/{sub}/top.json?t=day&limit=50", headers={"Accept": "application/json"})
        data = json.loads(raw)
    except Exception as e:
        status["error"] = f"{type(e).__name__}: {e}"[:200]
        return posts, articles, status
    now = time.time()
    for ch in data.get("data", {}).get("children", []):
        d = ch.get("data", {})
        ts = d.get("created_utc") or now
        if now - ts > max_age * 3600 or d.get("over_18"):
            continue
        post = {
            "sub": sub,
            "title": clean(d.get("title", "")),
            "score": int(d.get("score", 0)),
            "comments": int(d.get("num_comments", 0)),
            "permalink": "https://www.reddit.com" + d.get("permalink", ""),
            "link": d.get("url_overridden_by_dest") or d.get("url") or "",
            "ts": ts,
        }
        posts.append(post)
        # A Reddit post linking to an allowlisted outlet is also evidence that outlet ran the story
        okey = idx.from_domain(domain_of(post["link"]))
        if okey:
            articles.append({"outlet": okey, "title": post["title"], "url": post["link"],
                             "desc": "", "ts": ts, "via": "reddit", "hint": REDDIT_HINTS.get(sub)})
    status["ok"] = True
    status["count"] = len(posts)
    return posts, articles, status


# ---------------------------------------------------------------- X (optional)

def x_mentions(query, token):
    """Tweet count for the last 24h via X API v2 counts endpoint. Needs a paid tier."""
    q = urllib.parse.quote(f"({query}) -is:retweet lang:en")
    raw = http_get(f"https://api.x.com/2/tweets/counts/recent?query={q}&granularity=hour",
                   headers={"Authorization": f"Bearer {token}"})
    data = json.loads(raw).get("data", [])
    return sum(b.get("tweet_count", 0) for b in data[-24:])


# ---------------------------------------------------------------- clustering

SYNONYMS = [
    (r"\bfederal reserve\b", "fed"), (r"\bquakes?\b", "earthquake"), (r"\bu\.?s\.?a?\b", "us"),
    (r"\bunited states\b", "us"), (r"\bunited kingdom\b", "uk"), (r"\bu\.?n\.?\b", "un"),
    (r"\bunited nations\b", "un"), (r"\bartificial intelligence\b", "ai"), (r"\bswaps?\b", "exchange"),
    (r"\bexchanges?\b", "exchange"), (r"\bcease-fire\b", "ceasefire"), (r"\btruce\b", "ceasefire"),
    (r"\binterest rates?\b", "rates"), (r"\bstocks?\b", "stocks"), (r"\bshares\b", "stocks"),
]


def tokens(text):
    t = text.lower()
    for pat, rep in SYNONYMS:
        t = re.sub(pat, rep, t)
    words = re.findall(r"\d+\.\d+|[a-z0-9][a-z0-9'\-]*", t)
    out = []
    for w in words:
        w = w.strip("'-")
        if w.endswith("'s"):
            w = w[:-2]
        if len(w) < 3 or w in STOPWORDS or w.isdigit() and len(w) < 4:
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.append(w)
    return out


def vectorize(articles):
    """L1-normalized tf-idf per article (title terms count double)."""
    docs = []
    for a in articles:
        t = tokens(a["title"])
        d = [w for w in tokens(a["desc"][:200]) if w in t or len(t) < 4]
        docs.append(t * 2 + d)
    df = {}
    for d in docs:
        for w in set(d):
            df[w] = df.get(w, 0) + 1
    n = len(docs) or 1
    vecs = []
    for d in docs:
        tf = {}
        for w in d:
            tf[w] = tf.get(w, 0) + 1
        v = {w: (1 + math.log(c)) * math.log((n + 1) / (df[w] + 0.5) + 1) for w, c in tf.items()}
        total = sum(v.values()) or 1.0
        vecs.append({w: x / total for w, x in v.items()})
    return vecs


def top_terms(vsum, k=14):
    items = sorted(vsum.items(), key=lambda kv: -kv[1])[:k]
    total = sum(x for _, x in items) or 1.0
    return {w: x / total for w, x in items}


def overlap(v, terms):
    """Share of the article's weight that sits on the cluster's key terms."""
    shared = v.keys() & terms.keys()
    return len(shared), sum(v[w] for w in shared)


def cosine(a, b):
    if len(a) > len(b):
        a, b = b, a
    return sum(x * b.get(w, 0.0) for w, x in a.items())


def add_vec(acc, v):
    for w, x in v.items():
        acc[w] = acc.get(w, 0.0) + x


def cluster(articles, thr, merge_thr):
    vecs = vectorize(articles)
    order = sorted(range(len(articles)), key=lambda i: -articles[i]["ts"])
    clusters = []  # each: {"members": [idx], "sum": vec, "centroid": top terms}
    for i in order:
        v = vecs[i]
        if not v:
            continue
        best, best_s = None, 0.0
        for c in clusters:
            n_shared, s = overlap(v, c["centroid"])
            if n_shared < 2:
                continue  # need at least two shared terms, not just one big name
            if s > best_s:
                best, best_s = c, s
        if best is not None and best_s >= thr:
            best["members"].append(i)
            add_vec(best["sum"], v)
            best["centroid"] = top_terms(best["sum"])
        else:
            clusters.append({"members": [i], "sum": dict(v), "centroid": top_terms(v)})

    # merge pass for stories that split early
    merged = True
    while merged:
        merged = False
        for a in range(len(clusters)):
            for b in range(a + 1, len(clusters)):
                ca, cb = clusters[a]["centroid"], clusters[b]["centroid"]
                shared = ca.keys() & cb.keys()
                if len(shared) >= 3 and min(sum(ca[w] for w in shared), sum(cb[w] for w in shared)) >= merge_thr:
                    clusters[a]["members"] += clusters[b]["members"]
                    add_vec(clusters[a]["sum"], clusters[b]["sum"])
                    clusters[a]["centroid"] = top_terms(clusters[a]["sum"])
                    del clusters[b]
                    merged = True
                    break
            if merged:
                break
    return clusters, vecs


# ---------------------------------------------------------------- summaries (optional Claude API)

def summarize_with_claude(stories, api_key, model="claude-haiku-5-5"):
    """One call: short neutral summary per story + a 3-line world brief. Grounded only in given headlines."""
    payload = []
    for s in stories:
        payload.append({
            "id": s["id"],
            "headlines": [f'{a["outlet_name"]}: {a["title"]}' for a in s["articles"][:8]],
            "snippets": [a["desc"][:300] for a in s["articles"] if a["desc"]][:4],
        })
    prompt = (
        "You write for a neutral news digest. For each story below, write a 2 sentence summary "
        "using ONLY facts present in its headlines and snippets. No speculation, no adjectives of judgment. "
        "If outlets disagree on a detail, say so briefly. Then write a 'brief' of 3 short lines covering the "
        "biggest themes across all stories.\n"
        'Reply with JSON only: {"summaries": {"<id>": "..."}, "brief": ["...", "...", "..."]}\n\n'
        + json.dumps(payload, ensure_ascii=False)
    )
    body = json.dumps({
        "model": model,
        "max_tokens": 4000,
        "messages": [{"role": "user", "content": prompt}],
    }).encode()
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages", data=body, method="POST",
        headers={"x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=90) as r:
        resp = json.loads(r.read())
    text = "".join(b.get("text", "") for b in resp.get("content", []) if b.get("type") == "text")
    m = re.search(r"\{.*\}", text, re.S)
    return json.loads(m.group(0)) if m else {}


# ---------------------------------------------------------------- main pipeline

def categorize(text, cats):
    t = " " + text.lower() + " "
    best, best_n = "World", 0
    for cat, kws in cats.items():
        n = sum(1 for k in kws if re.search(r"\b" + re.escape(k) + r"\b", t))
        if n > best_n:
            best, best_n = cat, n
    return best


def _kw_hit(kw, text, low):
    pat = r"(?<![A-Za-z])" + re.escape(kw) + r"(?![A-Za-z])"
    if any(ch.isupper() for ch in kw):
        return re.search(pat, text) is not None
    return re.search(pat, low) is not None


def story_regions(mem, cfg, headline=None):
    """A place tag needs the place in the lead headline or in 30%+ of the coverage, not one passing mention."""
    regions = cfg.get("regions", {})
    parents = cfg.get("region_parents", {})
    found = set()
    for r, kws in regions.items():
        hit = lambda t: any(_kw_hit(k, t, t.lower()) for k in kws)
        n = sum(1 for a in mem if hit(a["title"]))
        if (headline and hit(headline)) or n * 10 >= 3 * len(mem):
            found.add(r)
    hints = {}
    for a in mem:
        if a.get("region"):
            hints[a["region"]] = hints.get(a["region"], 0) + 1
    for r, n in hints.items():
        if n * 2 >= len(mem):
            found.add(r)
    for r in list(found):
        p = parents.get(r)
        while p:
            found.add(p)
            p = parents.get(p)
    return sorted(found)


def story_category(mem, cats):
    """Section hints from the feeds win (a story in BBC Sport is sports); otherwise keywords decide."""
    hints = {}
    for a in mem:
        if a.get("hint"):
            hints[a["hint"]] = hints.get(a["hint"], 0) + 1
    if hints and max(hints.values()) * 2 >= len(mem):
        return max(hints, key=hints.get)
    kw = categorize(" ".join(a["title"] for a in mem), cats)
    if kw == "World" and hints:
        return max(hints, key=hints.get)
    return kw


def build(config=None, log=print):
    cfg = config or load_config()
    st = cfg["settings"]
    idx = OutletIndex(cfg["outlets"])
    max_age = st["max_age_hours"]
    t0 = time.time()

    articles, statuses, reddit_posts = [], [], []
    with cf.ThreadPoolExecutor(max_workers=16) as ex:
        feed_jobs = [ex.submit(fetch_feed, f, idx, max_age) for f in cfg["feeds"]]
        red_jobs = [ex.submit(fetch_reddit, s, idx, max_age) for s in cfg.get("reddit", [])]
        for j in feed_jobs:
            arts, s = j.result()
            articles += arts
            statuses.append(s)
        for j in red_jobs:
            posts, arts, s = j.result()
            reddit_posts += posts
            articles += arts
            statuses.append(s)

    # dedupe identical URLs / identical outlet+title
    seen, uniq = set(), []
    for a in articles:
        k1 = a["url"].split("?")[0]
        k2 = (a["outlet"], a["title"].lower())
        if k1 in seen or k2 in seen:
            continue
        seen.add(k1)
        seen.add(k2)
        uniq.append(a)
    articles = uniq
    log(f"fetched {len(articles)} allowlisted articles, {len(reddit_posts)} reddit posts "
        f"in {time.time() - t0:.1f}s")

    clusters, vecs = cluster(articles, st["similarity_threshold"], st["merge_threshold"])

    # attach reddit buzz: match each post to the closest cluster
    post_vecs = vectorize([{"title": p["title"], "desc": ""} for p in reddit_posts] + articles)[: len(reddit_posts)]
    for c in clusters:
        c["reddit"] = []
    for p, pv in zip(reddit_posts, post_vecs):
        best, best_s = None, 0.0
        for c in clusters:
            n_shared, s = overlap(pv, c["centroid"])
            if n_shared >= 2 and s > best_s:
                best, best_s = c, s
        if best is not None and best_s >= st["similarity_threshold"]:
            best["reddit"].append(p)

    now = time.time()
    stories = []
    for c in clusters:
        mem = [articles[i] for i in c["members"]]
        outlets = sorted({a["outlet"] for a in mem})
        if len(outlets) < 2:
            continue
        newest = max(a["ts"] for a in mem)
        oldest = min(a["ts"] for a in mem)
        weight = sum(TIER_WEIGHT.get(cfg["outlets"][o]["tier"], 0.7) for o in outlets)
        age_h = (now - newest) / 3600
        recency = math.exp(-age_h / 18)
        buzz = sum(p["score"] for p in {p["permalink"]: p for p in c["reddit"]}.values())
        score = weight * (0.4 + 0.6 * recency) + 0.6 * math.log10(1 + buzz)

        # headline: from the highest-tier outlet, closest to the centroid
        def rank(i):
            a = articles[i]
            return (a["via"] == "rss", -cfg["outlets"][a["outlet"]]["tier"], overlap(vecs[i], c["centroid"])[1])
        lead_i = max(c["members"], key=rank)
        lead = articles[lead_i]
        desc_pool = sorted([a for a in mem if a["desc"]], key=lambda a: cfg["outlets"][a["outlet"]]["tier"])
        summary = desc_pool[0]["desc"] if desc_pool else ""
        if len(summary) > 280:
            summary = summary[:277].rsplit(" ", 1)[0] + "..."

        key_terms = sorted(c["centroid"].items(), key=lambda kv: -kv[1])[:6]
        sid = hashlib.sha1("|".join(sorted(a["url"] for a in mem)[:5]).encode()).hexdigest()[:10]
        arts_out = sorted(
            [{"outlet": a["outlet"], "outlet_name": cfg["outlets"][a["outlet"]]["name"],
              "tier": cfg["outlets"][a["outlet"]]["tier"], "title": a["title"], "url": a["url"],
              "desc": a["desc"], "ts": a["ts"], "via": a["via"]} for a in mem],
            key=lambda a: (a["tier"], -a["ts"]))
        stories.append({
            "id": sid,
            "headline": lead["title"],
            "summary": summary,
            "summary_source": cfg["outlets"][desc_pool[0]["outlet"]]["name"] if desc_pool else "",
            "category": story_category(mem, cfg["categories"]),
            "regions": story_regions(mem, cfg, lead["title"]),
            "outlets": [{"key": o, "name": cfg["outlets"][o]["name"], "tier": cfg["outlets"][o]["tier"]} for o in outlets],
            "outlet_count": len(outlets),
            "wire_confirmed": any(cfg["outlets"][o]["tier"] == 1 for o in outlets),
            "newest": newest,
            "first_seen": oldest,
            "score": round(score, 3),
            "terms": [w for w, _ in key_terms],
            "reddit": sorted({p["permalink"]: p for p in c["reddit"]}.values(), key=lambda p: -p["score"])[:5],
            "reddit_score": buzz,
            "x_count": None,
            "articles": arts_out,
        })

    stories.sort(key=lambda s: -s["score"])

    # optional X counts for the top stories
    x_token = os.environ.get("X_BEARER_TOKEN")
    if x_token:
        for s in [s for s in stories if s["outlet_count"] >= st["min_outlets_default"]][:15]:
            q = " ".join(s["terms"][:3])
            try:
                s["x_count"] = x_mentions(q, x_token)
            except Exception as e:
                log(f"X lookup failed: {e}")
                break

    # optional AI summaries
    brief = []
    api_key = os.environ.get("ANTHROPIC_API_KEY")
    ai_used = False
    if api_key:
        top = [s for s in stories if s["outlet_count"] >= st["min_outlets_default"]][:25]
        try:
            res = summarize_with_claude(top, api_key, os.environ.get("CONSENSUS_MODEL", "claude-haiku-5-5"))
            for s in top:
                if res.get("summaries", {}).get(s["id"]):
                    s["summary"] = res["summaries"][s["id"]]
                    s["summary_source"] = "AI summary of the coverage"
            brief = res.get("brief", [])[:3]
            ai_used = True
        except Exception as e:
            log(f"Claude summary failed: {e}")

    # sidebar: only posts that link out to an article (skip memes, images, self posts)
    skip = ("redd.it", "reddit.com", "imgur.com", "youtube.com", "youtu.be", "x.com", "twitter.com")
    linked = [p for p in reddit_posts if domain_of(p["link"]) and not domain_of(p["link"]).endswith(skip)]
    trending = sorted({p["permalink"]: p for p in linked}.values(), key=lambda p: -p["score"])[:12]

    try:
        import extras
        extra = extras.fetch_all(cfg, log)
    except Exception as e:
        log(f"extras failed: {e}")
        extra = {"markets": [], "sports": [], "facts": [], "status": [{"url": "extras", "outlet": "extras", "ok": False, "count": 0, "error": str(e)[:200]}]}
    statuses += extra.pop("status", [])

    return {
        **extra,
        "generated": now,
        "took_s": round(time.time() - t0, 1),
        "settings": st,
        "ai_summaries": ai_used,
        "x_enabled": bool(x_token),
        "brief": brief,
        "stories": stories,
        "reddit_trending": trending,
        "sources": statuses,
        "article_count": len(articles),
    }


if __name__ == "__main__":
    data = build()
    for s in data["stories"][:20]:
        if s["outlet_count"] >= data["settings"]["min_outlets_default"]:
            print(f'[{s["outlet_count"]}] {s["category"]:<9} {s["headline"][:90]}')
