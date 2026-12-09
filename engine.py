"""Local observations and age-matched reporting for the X Growth Agent."""

import re
import engagement
import insights
import sqlite3
import statistics
import time
import unicodedata
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
from itertools import groupby
from math import isclose
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


# Minutes after publication, with an explicit tolerance for delayed or offline collection.
WINDOWS = {0: (0, 90), 5: (300, 420), 15: (900, 1080),
           30: (1800, 2100), 1440: (86400, 93600)}
PREVIOUS = {5: 0, 15: 5, 30: 15}
MIN_HISTORY = 5
OWN_METRICS = ("impressions", "engagements", "profile_clicks", "link_clicks")
OWN_TYPES = ("post", "quote", "reply", "repost")
WEEK = 7 * 86400


def _ts(value=None):
    if value is None:
        return time.time()
    if isinstance(value, datetime):
        value = value if value.tzinfo else value.replace(tzinfo=timezone.utc)
        return value.timestamp()
    if isinstance(value, str):
        return _ts(datetime.fromisoformat(value.replace("Z", "+00:00")))
    return float(value)


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _count(value):
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


@contextmanager
def _db(path):
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def init(db_path):
    with _db(db_path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
        CREATE TABLE IF NOT EXISTS posts (
            id TEXT PRIMARY KEY, author TEXT NOT NULL, handle TEXT NOT NULL COLLATE NOCASE,
            name TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL,
            created REAL NOT NULL, seen REAL NOT NULL, category TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS posts_created ON posts (created);
        CREATE TABLE IF NOT EXISTS refs (
            post TEXT NOT NULL REFERENCES posts(id), ref TEXT NOT NULL,
            PRIMARY KEY(post,ref)
        );
        CREATE TABLE IF NOT EXISTS samples (
            post TEXT NOT NULL REFERENCES posts(id), stage INTEGER NOT NULL,
            observed REAL NOT NULL, impressions INTEGER, reposts INTEGER, quotes INTEGER,
            PRIMARY KEY(post,stage)
        );
        CREATE TABLE IF NOT EXISTS own_posts (
            id TEXT PRIMARY KEY, text TEXT NOT NULL, created REAL NOT NULL
        );
        CREATE INDEX IF NOT EXISTS own_created ON own_posts(created);
        CREATE TABLE IF NOT EXISTS own_samples (
            post TEXT NOT NULL REFERENCES own_posts(id), observed REAL NOT NULL,
            impressions INTEGER, engagements INTEGER, profile_clicks INTEGER, link_clicks INTEGER,
            PRIMARY KEY(post,observed)
        );
        CREATE TABLE IF NOT EXISTS own_source_refs (
            post TEXT NOT NULL REFERENCES own_posts(id), ref TEXT NOT NULL, PRIMARY KEY(post,ref)
        );
        CREATE TABLE IF NOT EXISTS followers (observed REAL PRIMARY KEY, count INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS engine_flags (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """)
        insights.prepare(db)
        engagement.prepare(db)
        db.execute("BEGIN IMMEDIATE")
        if "post_type" not in {r["name"] for r in db.execute("PRAGMA table_info(own_posts)")}:
            db.execute("""ALTER TABLE own_posts ADD COLUMN post_type TEXT
                          CHECK(post_type IN ('post','quote','reply','repost'))""")
            # The six synthetic originals are known by construction. All old live rows await X metadata.
            if db.execute("SELECT 1 FROM engine_flags WHERE key='demo_started'").fetchone():
                db.executemany("UPDATE own_posts SET post_type='post' WHERE id=?",
                               [(str(940000 + i),) for i in range(6)])


def _category(text):
    # Intentionally transparent lexical categories; ambiguous posts remain "其他".
    groups = [
        ("观点", r"我认为|我觉得|我的看法|我看好|我不看好|我的观点|\bi (?:think|believe|suspect)\b|\bmy (?:take|view|opinion)\b|\bin my (?:view|opinion)\b"),
        ("科普", r"教程|原理|入门|科普|如何|为什么|图解|手把手|\b(?:tutorial|explainer|walkthrough|step.by.step|how (?:to|does|it works)|why (?:does|is))\b"),
        ("新闻", r"发布|宣布|上线|开源|公测|推出|更新|\b(?:released?|launch(?:ed|ing)?|announc\w*|introduc\w*|unveil\w*|roll(?:ed|ing)? out|now available)\b"),
    ]
    return next((name for name, pattern in groups if re.search(pattern, text, re.I)), "其他")


def _url_ref(url):
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower().removeprefix("www.")
        if parts.scheme not in ("http", "https") or not host or parts.username or parts.password:
            return None
        if host in ("twitter.com", "x.com", "mobile.twitter.com"):
            status = re.search(r"/status/(\d+)(?:/|$)", parts.path)
            return "x:" + status.group(1) if status else None
        if host in ("t.co", "pic.twitter.com") or not parts.path.strip("/"):
            return None
        query = [(k, v) for k, v in parse_qsl(parts.query)
                 if not k.lower().startswith("utm_") and k.lower() not in ("fbclid", "gclid")]
        port = parts.port
        netloc = host if not port or port in (80, 443) else "{}:{}".format(host, port)
        return "url:" + urlunsplit(("", netloc, parts.path.rstrip("/"), urlencode(sorted(query)), ""))
    except (TypeError, ValueError):
        return None


def _refs(post):
    keys = {"x:" + str(post["id"])}
    anchors = set()
    for item in post.get("referenced_tweets") or []:
        if item.get("type") in ("quoted", "retweeted") and item.get("id"):
            anchors.add("x:" + str(item["id"]))
    text = unicodedata.normalize("NFKC", post["text"])
    for entity in (post.get("entities") or {}).get("urls", []):
        url = entity.get("unwound_url") or entity.get("expanded_url") or entity.get("url")
        ref = _url_ref(url)
        if ref:
            anchors.add(ref)
    for url in re.findall(r"https?://[^\s<>，。；）]+", text):
        ref = _url_ref(url.rstrip(".,!?)"))
        if ref:
            anchors.add(ref)
    # A roundup linking two stories must not merge them into a single alert.
    if len(anchors) == 1:
        keys.update(anchors)
    # Keep full normalized content for exact repeats, including case-sensitive URLs.
    normalized = " ".join(text.split())
    if len(normalized) >= 18:
        keys.add("text:" + normalized)
    return keys


def _stage(age):
    return next((stage for stage, (lo, hi) in WINDOWS.items() if lo <= age <= hi), None)


def _sample(db, post_id, created, metrics, observed):
    stage = _stage(observed - created)
    if stage is None:
        return False
    values = [_count(metrics.get(key)) for key in ("impression_count", "retweet_count", "quote_count")]
    row = db.execute("""
        INSERT INTO samples(post,stage,observed,impressions,reposts,quotes) VALUES (?,?,?,?,?,?)
        ON CONFLICT(post,stage) DO NOTHING
    """, (post_id, stage, observed, *values))
    return row.rowcount > 0


def _full_post(post):
    note = post.get("note_tweet") or {}
    if note.get("text"):
        return dict(post, text=note["text"], entities=note.get("entities") or post.get("entities"))
    return post


def ingest(db_path, post, source, observed_at=None):
    post = _full_post(post)
    post_id = str(post["id"])
    handle = source["handle"].lstrip("@")
    observed = _ts(observed_at)
    created = _ts(post["created_at"])
    with _db(db_path) as db:
        row = db.execute("""
            INSERT INTO posts (id,author,handle,name,kind,text,created,seen,category)
            VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING
        """, (post_id, str(post.get("author_id") or handle.casefold()), handle,
              source.get("name") or handle, source["kind"], post["text"], created, observed,
              _category(post["text"])))
        if row.rowcount:
            db.executemany("INSERT OR IGNORE INTO refs(post,ref) VALUES (?,?)",
                           [(post_id, ref) for ref in _refs(post)])
        _sample(db, post_id, created, post.get("public_metrics") or {}, observed)
        return bool(row.rowcount)


def due(db_path, now=None, limit=100):
    now = _ts(now)
    if limit <= 0:
        return []
    # Serve soon-expiring opportunities first; old posts never catch up by filling missed slots.
    with _db(db_path) as db:
        jobs = []
        for stage, (lo, hi) in WINDOWS.items():
            if stage == 0:
                continue
            rows = db.execute("""
                SELECT p.id,p.created FROM posts p
                WHERE created BETWEEN ? AND ? AND NOT EXISTS (
                    SELECT 1 FROM samples s WHERE s.post=p.id AND s.stage=?
                ) ORDER BY created,id LIMIT ?
            """, (now - hi, now - lo, stage, limit))
            jobs.extend((row["created"] + hi, row["id"]) for row in rows)
        return [post for _, post in sorted(jobs)[:limit]]


def sample(db_path, post_id, metrics, observed_at=None):
    observed = _ts(observed_at)
    with _db(db_path) as db:
        row = db.execute("SELECT created FROM posts WHERE id=?", (str(post_id),)).fetchone()
        if row is None:
            raise KeyError("没有此帖子的采集记录: " + str(post_id))
        return _sample(db, str(post_id), row["created"], metrics, observed)


def classify_own(post):
    references = post.get("referenced_tweets", [])
    if not isinstance(references, list):
        return "unknown"
    types = {r.get("type") if isinstance(r, dict) else None for r in references}
    if "retweeted" in types:
        return "repost"
    if post.get("in_reply_to_user_id") or "replied_to" in types:
        return "reply"
    post_id, root = post.get("id"), post.get("conversation_id")
    if not post_id or not root:
        return "unknown"
    if str(post_id) != str(root):
        return "reply"
    if types - {"quoted"}:
        return "unknown"
    return "quote" if "quoted" in types else "post"


def pending_own_ids(db_path, limit=100):
    with _db(db_path) as db:
        return [r["id"] for r in db.execute("""SELECT id FROM own_posts WHERE post_type IS NULL
                         ORDER BY created DESC,id LIMIT ?""", (max(0, limit),))]


def apply_own_types(db_path, classifications):
    """Attach verified relationship metadata without changing archived observations."""
    updates = []
    for post_id, kind in classifications.items():
        if kind == "unknown":
            continue
        if kind not in OWN_TYPES:
            raise ValueError("未知帖子类型: " + str(kind))
        updates.append((kind, str(post_id)))
    with _db(db_path) as db:
        return db.executemany("UPDATE own_posts SET post_type=? WHERE id=? AND post_type IS NULL",
                              updates).rowcount


def save_own(db_path, post, observed_at=None, *, format_requested=False):
    kind = classify_own(post)
    if kind not in ("post", "quote"):
        if kind=="reply" and post.get("author_id"):
            with _db(db_path) as db:
                engagement.continuation(db,post,post["author_id"],_ts(observed_at))
        apply_own_types(db_path, {post["id"]: kind})
        return False
    with _db(db_path) as db:
        store_own(db, post, kind, observed_at, format_requested=format_requested)
    return True


def store_own(db, post, kind, observed_at, *, format_requested=False):
    post = _full_post(post)
    observed = _ts(observed_at)
    public = post.get("public_metrics") or {}
    private = post.get("non_public_metrics") or {}
    values = [_count(public.get("impression_count")), _count(private.get("engagements")),
              _count(private.get("user_profile_clicks")), _count(private.get("url_link_clicks"))]
    db.execute("""
        INSERT INTO own_posts(id,text,created,post_type) VALUES(?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET text=excluded.text,post_type=excluded.post_type
    """, (str(post["id"]), post["text"], _ts(post["created_at"]), kind))
    db.execute("""
        INSERT INTO own_samples VALUES(?,?,?,?,?,?) ON CONFLICT(post,observed) DO UPDATE SET
            impressions=coalesce(excluded.impressions,own_samples.impressions),
            engagements=coalesce(excluded.engagements,own_samples.engagements),
            profile_clicks=coalesce(excluded.profile_clicks,own_samples.profile_clicks),
            link_clicks=coalesce(excluded.link_clicks,own_samples.link_clicks)
    """, (str(post["id"]), observed, *values))
    db.executemany("INSERT OR IGNORE INTO own_source_refs VALUES(?,?)",
                   [(str(post["id"]), ref) for ref in _refs(post) if ref.startswith(("url:", "x:"))])
    insights.record_actions(db, str(post["id"]), observed, public)
    if "_media" in post or "context_annotations" in post:
        engagement.capture(db,post,observed)
    if format_requested or "attachments" in post:
        insights.api_format(db, post)


def save_followers(db_path, count, observed_at=None):
    if _count(count) is None:
        raise ValueError("粉丝总数需要非负整数")
    with _db(db_path) as db:
        db.execute("INSERT OR REPLACE INTO followers VALUES(?,?)", (_ts(observed_at), count))


def _permalink(post_id):
    return "https://x.com/i/web/status/" + str(post_id)


def _news(db):
    # Group the last 500 candidates by shared original or exact text, retaining every attributed claim.
    rows = db.execute("SELECT * FROM posts ORDER BY created DESC,id DESC LIMIT 500").fetchall()
    if not rows:
        return []
    roots = {r["id"]: r["id"] for r in rows}

    def root(post):
        while post != roots[post]:
            roots[post] = roots[roots[post]]
            post = roots[post]
        return post

    links = {}
    for pair in db.execute("""
        SELECT post,ref FROM refs WHERE post IN (
            SELECT id FROM posts ORDER BY created DESC,id DESC LIMIT 500
        ) ORDER BY post,ref
    """):
        post, ref = pair
        roots[root(post)] = root(links.setdefault(ref, post))
    groups = defaultdict(list)
    for row in rows:
        groups[root(row["id"])].append(row)
    result = []
    for group in groups.values():
        # Lead with the original official post when it is present. Keep other claims separately.
        lead = min(group, key=lambda r: (r["kind"] != "official", r["created"], r["id"]))
        item = {k: lead[k] for k in ("id", "handle", "name", "kind", "text", "category")}
        seen_sources = {r["handle"].casefold() for r in group}
        item.update(url=_permalink(lead["id"]), created_at=_iso(lead["created"]),
                    source_count=len(seen_sources), sources=[
                        {"id": r["id"], "handle": r["handle"], "kind": r["kind"], "text": r["text"],
                         "url": _permalink(r["id"]), "created_at": _iso(r["created"])}
                        for r in group])
        result.append(item)
    return result[:100]


def _signals(db, now):
    records = db.execute("""
        SELECT p.id,p.handle,p.author,p.text,p.created,s.stage,s.observed,
               s.reposts+s.quotes AS total,a.reposts+a.quotes AS initial,a.observed AS previous_time
        FROM samples s JOIN posts p ON p.id=s.post
        LEFT JOIN samples a ON a.post=s.post AND a.stage=CASE s.stage WHEN 5 THEN 0
                                                           WHEN 15 THEN 5 WHEN 30 THEN 15 END
        WHERE s.stage IN (5,15,30) AND s.observed>=? AND s.observed<=?
        ORDER BY s.observed,p.created,p.id
    """, (now - 35 * 86400, now))
    histories = defaultdict(list)
    latest = {}
    for row in records:
        rate = None
        if row["total"] is not None and row["initial"] is not None:
            delta = row["total"] - row["initial"]
            elapsed = row["observed"] - row["previous_time"]
            if elapsed > 0 and delta >= 0:
                rate = delta * 60 / elapsed
        history = histories[row["author"], row["stage"]]
        # Only observations already available when this post was sampled can inform the alert.
        prior = [v for ts, created, v in history if ts < row["observed"] and created < row["created"]]
        baseline = statistics.median(prior) if len(prior) >= MIN_HISTORY else None
        ratio = rate / baseline if rate is not None and baseline else None
        state = "warming"
        if rate is not None and baseline is not None:
            state = "hot" if delta >= 5 and rate >= max(1, 3 * baseline) else "normal"
        if row["observed"] >= now - WEEK:
            signal = {"id": row["id"], "handle": row["handle"], "text": row["text"],
                      "url": _permalink(row["id"]), "stage": row["stage"], "rate": rate,
                      "baseline": baseline, "baseline_n": len(prior), "ratio": ratio,
                      "state": state, "observed_at": _iso(row["observed"])}
            previous = latest.get(row["id"])
            if not previous or previous["state"] != "hot" or state == "hot":
                latest[row["id"]] = signal
        if rate is not None:
            history.append((row["observed"], row["created"], rate))
            # Bound baseline to the 50 most recent same-author, same-window observations.
            del history[:-50]
    return sorted(latest.values(), key=lambda x: (x["state"] == "hot", x["observed_at"]), reverse=True)[:100]


def _sample_time(ts):
    # Retain sub-second resolution when adjacent manual reads land in one clock second.
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


def _exposure_window(first, second):
    start, end = first["observed"], second["observed"]
    before, after = first["impressions"], second["impressions"]
    duration = end - start  # (post, observed) is unique in own_samples.
    return {"start": _sample_time(start), "end": _sample_time(end),
            "before": before, "after": after, "duration_seconds": duration,
            "rate": (after - before) * 60 / duration}


def _own_posts(db, now, since=None):
    # A confirmed legacy post without any samples still belongs in the full archive.
    archive = since is None
    rows = db.execute("""
        SELECT p.id,p.text,p.created,p.post_type,s.observed,s.impressions,s.engagements,s.profile_clicks,s.link_clicks
        FROM own_posts p LEFT JOIN own_samples s ON s.post=p.id AND s.observed<=?
        WHERE p.post_type IN ('post','quote') AND p.created BETWEEN ? AND ?
          AND (? OR s.observed IS NOT NULL)
        ORDER BY p.created DESC,p.id,s.observed DESC
    """, (now, float("-inf") if archive else since, now, archive))
    posts = []
    for post_id, group in groupby(rows, key=lambda row: row["id"]):
        observations = list(group)
        head = observations[0]
        item = dict(id=post_id, text=head["text"], post_type=head["post_type"], url=_permalink(post_id),
                    created_at=_iso(head["created"]), engagement_rate=None, profile_click_rate=None, exposure_trend=None,
                    observed_at=_iso(head["observed"]) if head["observed"] is not None else None,
                    metric_observed_at=dict.fromkeys(OWN_METRICS), **dict.fromkeys(OWN_METRICS))
        exposure = []
        if archive:
            item["samples"] = []
        for row in observations:
            if row["observed"] is None:
                continue
            observed = _iso(row["observed"])
            impressions, engagements = row["impressions"], row["engagements"]
            if archive:
                item["samples"].append({"observed_at": _sample_time(row["observed"]),
                                        **{k: row[k] for k in OWN_METRICS}})
            if impressions is not None and len(exposure) < 3:
                exposure.append(row)
            if impressions is not None and impressions > 0:
                if item["engagement_rate"] is None and engagements is not None:
                    item["engagement_rate"] = {"ratio": engagements / impressions, "engagements": engagements,
                                               "impressions": impressions, "observed_at": observed}
                clicks = row["profile_clicks"]
                if item["profile_click_rate"] is None and clicks is not None:
                    item["profile_click_rate"] = {"per_thousand": clicks * 1000 / impressions, "clicks": clicks,
                                                  "impressions": impressions, "observed_at": observed}
            # Preserve the observation time of each metric, including carried private counts.
            for key in OWN_METRICS:
                if item[key] is None and row[key] is not None:
                    item[key] = row[key]
                    item["metric_observed_at"][key] = observed
        if len(exposure) >= 2:
            latest = _exposure_window(exposure[1], exposure[0])
            item["exposure_window"] = latest
            if len(exposure) == 3:
                previous = _exposure_window(exposure[2], exposure[1])
                a, b = previous["rate"], latest["rate"]
                direction = "flat" if isclose(a, b) else ("up" if b > a else "down")
                item["exposure_trend"] = {"previous": previous, "latest": latest, "direction": direction}
        if archive:
            item["samples"].reverse()
        posts.append(item)
    engagement.depths(db,posts,now)
    return posts


def archived_own_posts(db_path, now=None):
    """All known standalone posts and quotes, with chronological original measurements."""
    with _db(db_path) as db:
        return _own_posts(db, _ts(now))


def _own(db, now):
    posts = _own_posts(db, now, now - WEEK)
    result = {"post_count": len(posts), "coverage": {}, "posts": posts,
              "days": 7, "metric_oldest_at": {}, "metric_newest_at": {}, "carried_coverage": {}}
    paired = [p["engagement_rate"] for p in posts if p["engagement_rate"] is not None]
    impressions = sum(pair["impressions"] for pair in paired)
    engagements = sum(pair["engagements"] for pair in paired)
    result["engagement_rate"] = {"ratio": engagements / impressions if impressions else None,
                                 "impressions": impressions, "engagements": engagements, "post_count": len(paired)}
    for key in OWN_METRICS:
        known = [r for r in posts if r[key] is not None]
        dates = [r["metric_observed_at"][key] for r in known]
        result["coverage"][key] = len(known)
        result[key] = sum(r[key] for r in known) if known else None
        result["metric_oldest_at"][key] = min(dates, default=None)
        result["metric_newest_at"][key] = max(dates, default=None)
        result["carried_coverage"][key] = sum(r["metric_observed_at"][key] != r["observed_at"] for r in known)
    followers = db.execute("SELECT * FROM followers WHERE observed BETWEEN ? AND ? ORDER BY observed",
                           (now - WEEK, now)).fetchall()
    result.update(followers=followers[-1]["count"] if followers else None,
                  net_followers=followers[-1]["count"] - followers[0]["count"] if len(followers) >= 2 else None,
                  follower_from=_iso(followers[0]["observed"]) if followers else None,
                  follower_to=_iso(followers[-1]["observed"]) if followers else None)
    result["insights"] = insights.build(db, _own_posts(db, now), now)
    return result


def _peers(db, now):
    rows = db.execute("""
        SELECT p.handle,p.category,s.observed,s.impressions,s.reposts,s.quotes
        FROM posts p LEFT JOIN samples s ON s.post=p.id AND s.stage=1440 AND s.observed<=?
        WHERE p.kind='peer' AND p.created<=? AND p.seen<=?
        ORDER BY p.handle,p.category,p.created
    """, (now, now, now))
    grouped = defaultdict(list)
    for r in rows:
        grouped[(r["handle"], r["category"])].append(r)
    peers = []
    for (handle, category), members in grouped.items():
        item = {"handle": handle, "category": category, "posts": len(members),
                "mature": sum(r["observed"] is not None for r in members), "coverage": {}}
        for key in ("impressions", "reposts", "quotes"):
            values = [r[key] for r in members if r[key] is not None]
            item[key] = statistics.median(values) if values else None
            item["coverage"][key] = len(values)
        peers.append(item)
    return peers


def dashboard(db_path, now=None, *, include_public=True):
    with _db(db_path) as db:
        db.execute("BEGIN")
        # Example data retains its original observation period even months later.
        if now is None:
            demo = db.execute("SELECT value FROM engine_flags WHERE key='demo_started'").fetchone()
            now = float(demo["value"]) if demo else None
        now = _ts(now)
        if not include_public:
            return {"news": [], "signals": [], "own": _own(db, now), "peers": []}
        return {"news": _news(db), "signals": _signals(db, now), "own": _own(db, now), "peers": _peers(db, now)}


def seed_demo(db_path):
    """Seed an isolated demonstration DB. Times are relative to the first launch."""
    init(db_path)
    with _db(db_path) as db:
        if db.execute("SELECT 1 FROM engine_flags WHERE key='demo_complete'").fetchone():
            return
        if not db.execute("SELECT 1 FROM engine_flags WHERE key='demo_started'").fetchone():
            if any(db.execute("SELECT 1 FROM " + table + " LIMIT 1").fetchone()
                   for table in ("posts", "own_posts", "followers")):
                raise ValueError("请选择单独的演示数据库")
            db.execute("INSERT INTO engine_flags VALUES('demo_started',?)", (str(int(time.time())),))
        anchor = float(db.execute("SELECT value FROM engine_flags WHERE key='demo_started'").fetchone()[0])
    sources = {kind: {"kind": kind, "handle": handle, "name": name} for kind, handle, name in (
        ("official", "DemoLab", "示例研究院"), ("insider", "DemoWire", "示例情报站"),
        ("peer", "DemoEngineer", "示例技术作者"))}
    second_peer = {"kind": "peer", "handle": "DemoNotes", "name": "示例技术笔记"}

    def add(i, text, source, created, strength=1, link=None):
        post = {"id": str(i), "author_id": source["handle"], "text": text, "created_at": _iso(created)}
        if link:
            post["entities"] = {"urls": [{"expanded_url": link}]}
        for stage, base in [(0, 0), (5, 2), (15, 6), (30, 10), (1440, 45)]:
            observed = created + stage * 60
            if observed > anchor:
                continue
            metrics = {"retweet_count": base * strength, "quote_count": base * strength // 3,
                       "impression_count": (base * 61 + 3) * strength + i % 100}
            if stage == 0:
                post["public_metrics"] = metrics
                ingest(db_path, post, source, observed)
            else:
                sample(db_path, str(i), metrics, observed)

    for i in range(7):
        created = anchor - (8 - i) * 86400
        add(900000 + i, "{}：第 {} 期推理模型观察".format(["最新发布", "技术原理", "我的观点"][i % 3], i + 1),
            sources["insider"], created)
        add(910000 + i, "{}：第 {} 期端侧推理实验".format(["如何复现", "我认为", "发布记录"][i % 3], i + 1),
            sources["peer"], created + 1200, 1 + i % 3)
        add(920000 + i, "{}：第 {} 期评测笔记".format(["我认为", "开源发布", "入门教程"][i % 3], i + 1),
            second_peer, created + 1800, 2 + i % 2)
    add(930001, "示例研究院发布推理模型评测工具，公开测试集和运行说明。", sources["official"], anchor - 780,
        link="https://example.org/releases/eval")
    add(930002, "示例研究院的评测工具已上线，原始公告和测试集见链接。", sources["peer"], anchor - 725,
        link="https://example.org/releases/eval?utm_source=demo")
    add(930003, "有开发者报告上下文缓存策略更新，影响范围仍待官方确认。", sources["insider"], anchor - 1020, 10)
    add(930004, "如何阅读推理模型评测结果：先看样本分布，再看平均分。", second_peer, anchor - 2400)
    for i in range(6):
        created = anchor - (6 - i) * 86400 + 120
        post = {"id": str(940000 + i), "conversation_id": str(940000 + i), "text": ["我用一个小实验拆解了批量推理的成本。",
                "新模型发布后，哪些指标值得跟进？", "为什么两张评测榜单会给出相反结论？"][i % 3],
                "created_at": _iso(created), "public_metrics": {"impression_count": 1600 + 420 * i},
                "non_public_metrics": {"engagements": 70 + 15 * i, "user_profile_clicks": 8 + i,
                                       "url_link_clicks": 5 + i}}
        save_own(db_path, post, anchor - 100)
    save_followers(db_path, 2100, anchor - 6 * 86400)
    save_followers(db_path, 2148, anchor - 80)
    with _db(db_path) as db:
        db.execute("INSERT OR IGNORE INTO engine_flags VALUES('demo_complete','1')")
