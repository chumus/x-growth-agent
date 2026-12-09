"""Account-only analytics derived from dated, locally archived observations."""
import math
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from statistics import median
from urllib.parse import urlsplit

CN = timezone(timedelta(hours=8))
DAY = 86400
ACTIONS = ("like_count", "reply_count", "retweet_count", "quote_count", "bookmark_count")


def prepare(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS own_actions (
            post TEXT NOT NULL, observed REAL NOT NULL,
            likes INTEGER, replies INTEGER, reposts INTEGER, quotes INTEGER, bookmarks INTEGER,
            PRIMARY KEY(post,observed),
            FOREIGN KEY(post,observed) REFERENCES own_samples(post,observed)
        );
        CREATE TABLE IF NOT EXISTS own_export_actions (
            post TEXT PRIMARY KEY REFERENCES own_posts(id), exported REAL NOT NULL, likes INTEGER, reposts INTEGER
        );
        CREATE TABLE IF NOT EXISTS own_formats (
            post TEXT PRIMARY KEY REFERENCES own_posts(id), media TEXT, external INTEGER
        );
    """)


def record_actions(db, pid, observed, public):
    counts = [public.get(k) for k in ACTIONS]
    counts = [v if type(v) is int and v >= 0 else None for v in counts]
    if any(v is not None for v in counts):
        db.execute("""INSERT INTO own_actions VALUES(?,?,?,?,?,?,?) ON CONFLICT(post,observed)
            DO UPDATE SET likes=coalesce(excluded.likes,likes),replies=coalesce(excluded.replies,replies),
            reposts=coalesce(excluded.reposts,reposts),quotes=coalesce(excluded.quotes,quotes),
            bookmarks=coalesce(excluded.bookmarks,bookmarks)""", (pid, observed, *counts))


def external_links(text, entities, media_urls=()):
    urls = set(re.findall(r"https?://[^\s<>\u3000-\u303f\u4e00-\u9fff，。！？]+", text))
    for short in media_urls:
        urls.discard(short)
    for entry in entities.get("urls", []):
        expanded = entry.get("unwound_url") or entry.get("expanded_url")
        if expanded:
            urls.discard(entry.get("url"))
            urls.add(expanded)
    unresolved = False
    for url in urls:
        try:
            host = (urlsplit(url).hostname or "").lower()
        except ValueError:
            unresolved = True
            continue
        if host == "t.co" or not host:
            unresolved = True
        elif not any(host == h or host.endswith("." + h) for h in ("x.com", "twitter.com", "twimg.com")):
            return 1
    return None if unresolved else 0


def record_format(db, pid, media, external):
    db.execute("""INSERT INTO own_formats VALUES(?,?,?) ON CONFLICT(post) DO UPDATE SET
        media=CASE WHEN excluded.media='含媒体' AND own_formats.media IN ('图片','视频','图文混合媒体')
                   THEN own_formats.media ELSE coalesce(excluded.media,own_formats.media) END,
        external=coalesce(excluded.external,own_formats.external)""", (pid, media, external))


def api_format(db, post):
    attached = post.get("attachments") or {}
    media = "含媒体" if attached.get("media_keys") else ("投票" if attached.get("poll_ids") else "无附件")
    record_format(db, str(post["id"]), media, external_links(post["text"], post.get("entities") or {}))


def ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()


def mid(values):
    known = [v for v in values if v is not None]
    return median(known) if known else None


def profile(rows):
    views = [p["impressions"] for p in rows if p["impressions"] is not None]
    rates = [p["engagement_rate"]["ratio"] for p in rows if p["engagement_rate"]]
    return dict(posts=len(rows), n=len(views), views=sum(views) if views else None,
                median=mid(views), rate=mid(rates), paired=len(rates))


def day_series(posts, now):
    today = datetime.fromtimestamp(now, CN).date()
    groups = defaultdict(list)
    for p in posts:
        groups[datetime.fromtimestamp(ts(p["created_at"]), CN).date()].append(p)
    dates = [today - timedelta(days=i) for i in reversed(range(14))]
    days = [dict(date=d.isoformat(), **profile(groups[d])) for d in dates]
    periods = [profile([p for d in block for p in groups[d]]) for block in (dates[:7], dates[7:])]
    # Archive coverage cannot establish silent days. Suppress changes for visibly missing days.
    enough = all(d["n"] and d["n"] == d["posts"] for d in days)
    old, new = periods
    changes = {k: (new[k] / old[k] - 1 if enough and old[k] else None) for k in ("posts","views","median")}
    return dict(days=days[-7:], changes=changes, periods=periods, covered=[sum(bool(d["n"]) for d in block)
                for block in (days[:7], days[7:])])


def hour_stats(posts, week_ids):
    hours = [[] for _ in range(24)]
    gaps = [[] for _ in range(3)]
    previous = None
    for p in sorted(posts, key=lambda p: (p["created_at"], p["id"])):
        created = ts(p["created_at"])
        gap = created - previous if previous is not None else None
        previous = created
        if p["id"] not in week_ids:
            continue
        options = [(ts(s["observed_at"]) - created, s["impressions"]) for s in p["samples"]
                   if s["impressions"] is not None]
        match = min((v for v in options if 2700 <= v[0] <= 4500),
                    key=lambda v: abs(v[0] - 3600), default=None)
        hour = datetime.fromtimestamp(created, CN).hour
        speed = match[1] * 60 / match[0] if match else None
        hours[hour].append(speed)
        if gap is not None:
            gaps[0 if gap < 900 else 1 if gap < 3600 else 2].append(speed)
    def describe(groups):
        return [dict(rate=mid(g), n=sum(v is not None for v in g), posts=len(g)) for g in groups]
    return dict(hours=describe(hours), gaps=describe(gaps))


def trajectory(samples, created):
    points = [[ts(s["observed_at"]), s["impressions"]] for s in samples if s["impressions"] is not None]
    return dict(points=points, stage=lifecycle_stage(points, created))


def lifecycle_stage(points, created):
    rates = [(b[1]-a[1])*60/(b[0]-a[0]) for a,b in zip(points, points[1:]) if b[0]>a[0]]
    if any(v < 0 for v in rates[-3:]):
        stage = "曝光读数回调"
    elif len(rates) >= 3 and rates[-1] > rates[-2] < rates[-3]:
        stage = "二次加速"
    elif len(rates) >= 2 and points[-1][0] - created >= DAY and max(rates[-2:]) <= 1:
        stage = "长尾趋稳"
    elif len(rates) >= 2:
        stage = "加速" if rates[-1] > rates[-2] else "放缓" if rates[-1] < rates[-2] else "速度持平"
    elif points and points[-1][0] - created <= 3600:
        stage = "冷启动"
    else:
        stage = "首段增速" if rates else "仅一次读数" if points else "尚无读数"
    return stage


def quantile(ordered,q):
    if not ordered:
        return None
    pos=(len(ordered)-1)*q
    lo=math.floor(pos)
    return ordered[lo]+(ordered[math.ceil(pos)]-ordered[lo])*(pos-lo)


# The bookmark denominator is distinct posts with both bookmarks and views recorded.
REWRITE_MIN_COUNTS = {"engagement": 20, "profile": 3, "bookmark": 3}
BOOKMARK_MIN_POSTS = 20
REWRITE_EXCLUDED_STAGES = {"冷启动", "加速", "二次加速", "仅一次读数"}


def rewrite_screen(db, now, oldest=None):
    """Benchmark against the last seven days, even when screening older queue entries."""
    start = now - 7*DAY
    records = {}
    for pid,created,at,views,engagement,profile_clicks,bookmark in db.execute("""
        SELECT p.id,p.created,s.observed,s.impressions,s.engagements,s.profile_clicks,a.bookmarks
        FROM own_posts p JOIN own_samples s ON s.post=p.id
        LEFT JOIN own_actions a ON a.post=s.post AND a.observed=s.observed
        WHERE p.post_type IN ('post','quote') AND p.created BETWEEN ? AND ?
          AND s.observed BETWEEN p.created AND ? AND s.impressions IS NOT NULL
        ORDER BY p.id,s.observed
    """,(min(oldest,start) if oldest is not None else start,now-DAY,now)):
        if pid not in records:
            records[pid] = {"created": created, "points": [], "pairs": {}}
        post = records[pid]
        post["points"].append((at, views))
        if at-created >= 6*3600 and views >= 200:
            for key,count in (("engagement",engagement),("profile",profile_clicks),("bookmark",bookmark)):
                if count is not None:
                    post["pairs"][key] = (count, views)

    mature = {pid:p for pid,p in records.items() if p["points"][-1][1] >= 200}
    pool = [p for p in mature.values() if p["created"] >= start]
    baseline = mid(p["points"][-1][1] for p in pool)
    limits, coverage = {}, {}
    for key in REWRITE_MIN_COUNTS:
        rates = sorted(p["pairs"][key][0]/p["pairs"][key][1] for p in pool if key in p["pairs"])
        coverage[key] = len(rates)
        limits[key] = quantile(rates,.75) if key != "bookmark" or len(rates)>=BOOKMARK_MIN_POSTS else None

    matches = {}
    for pid,p in mature.items():
        if baseline is None or p["points"][-1][1] >= baseline:
            continue
        if lifecycle_stage(p["points"],p["created"]) in REWRITE_EXCLUDED_STAGES:
            continue
        hits = {}
        for key,(count,views) in p["pairs"].items():
            limit = limits[key]
            if limit is not None and count >= REWRITE_MIN_COUNTS[key] and count/views >= limit:
                hits[key] = dict(value=count/views, cutoff=limit, count=count, views=views)
        if hits:
            matches[pid] = hits
    return dict(size=len(pool), median=baseline, coverage=coverage, matches=matches)


def funnel(posts, observations):
    def measured(start, end):
        pairs = []
        for p in posts:
            created = ts(p["created_at"])
            samples = [s for s in p["samples"] if s["profile_clicks"] is not None
                       and s["impressions"] is not None and start <= ts(s["observed_at"]) <= end]
            if not samples or (created < start and len(samples) < 2):
                continue
            first = samples[0] if created < start else {"impressions":0, "profile_clicks":0}
            views = samples[-1]["impressions"] - first["impressions"]
            clicks = samples[-1]["profile_clicks"] - first["profile_clicks"]
            if views >= 0 and clicks >= 0:
                pairs.append(dict(id=p["id"], text=p["text"][:74], views=views, clicks=clicks,
                                  rate=1000*clicks/views if views else None))
        return pairs
    if len(observations) < 2:
        return None
    start, end = observations[0], observations[-1]
    rows = measured(start[0], end[0])
    result = dict(start=start[0], end=end[0], net=end[1]-start[1], n=len(rows),
                  views=sum(p["views"] for p in rows) if rows else None,
                  clicks=sum(p["clicks"] for p in rows) if rows else None, peak=None)
    intervals = [(b[1]-a[1], a[0], b[0]) for a,b in zip(observations,observations[1:]) if b[1]>a[1]]
    if intervals:
        delta, lo, hi = max(intervals)
        peak = measured(lo, hi)
        links = sorted((p for p in peak if p["rate"] and p["clicks"]),key=lambda p:(p["rate"],p["clicks"]),reverse=True)
        result["peak"] = dict(start=lo, end=hi, net=delta, n=len(peak), posts=links[:3])
    return result


def weekly_actions(ids, actions):
    rows = [actions[pid] for pid in ids if pid in actions]
    complete = [r["counts"] for r in rows if all(v is not None for v in r["counts"])]
    totals = [sum(r[i] for r in complete) for i in range(len(ACTIONS))]
    total = sum(totals)
    fields = []
    for i in range(len(ACTIONS)):
        values = [r["counts"][i] for r in rows if r["counts"][i] is not None]
        fields.append(dict(count=sum(values) if values else None, n=len(values),
                           share=totals[i]/total if total else None))
    return dict(fields=fields, complete=len(complete),
                exports=sum(r.get("source") == "export" for r in rows))


def content_forms(post, media, external):
    text = post["text"]
    length = len(re.sub(r"https?://\S+", "", text).strip())
    if length <= 140:
        size = "短帖 ≤140 字"
    elif length <= 500:
        size = "中帖 141–500 字"
    else:
        size = "长帖 >500 字"
    yield "附件", media or "附件未知"
    yield "外链", {0:"无外链", 1:"有外链", None:"短链未解析"}[external]
    yield "帖子类型", "引用帖" if post["post_type"] == "quote" else "独立主帖"
    yield "正文长度", size
    if (media in ("无附件", "无图片或视频") and external == 0 and post["post_type"] == "post"
            and not re.search(r"https?://", text)):
        yield "写法特征", "纯文字（归档未见链接或媒体）"
    if length <= 140 and re.search(r"我(?:认为|觉得|看好|不看好|怀疑)|我的(?:判断|观点|看法)", text):
        yield "写法特征", "短观点（明确表达判断）"
    if length > 500 and re.search(r"教程|步骤|第一步|手把手|亲测|实测|跑分|测试结果|实操", text):
        yield "写法特征", "长教程或实测"


def build(db, posts, now):
    weekly = [p for p in posts if ts(p["created_at"]) >= now - 7*DAY and p["samples"]]
    ids = {p["id"] for p in weekly}
    views = sorted((p["impressions"] for p in weekly if p["impressions"] is not None), reverse=True)
    baseline = mid(views)
    top = math.ceil(len(views)*.1)
    bins = [sum(lo <= v < hi for v in views) for lo,hi in ((0,1000),(1000,3000),(3000,10000),(10000,math.inf))]
    actions = {}
    weekly_bookmark_pairs = set()
    for row in db.execute("""SELECT a.post,a.observed,s.impressions,a.likes,a.replies,a.reposts,a.quotes,a.bookmarks
            FROM own_actions a JOIN own_samples s USING(post,observed) WHERE observed<=? ORDER BY observed""",(now,)):
        pid, observed, imp, *counts = row
        actions[pid] = dict(at=observed, counts=counts, impressions=imp)
        if pid in ids and counts[-1] is not None and imp and imp > 0:
            weekly_bookmark_pairs.add(pid)
    for pid, at, likes, reposts in db.execute("SELECT post,exported,likes,reposts FROM own_export_actions WHERE exported<=?",(now,)):
        if pid not in actions:
            actions[pid] = dict(at=at, counts=[likes,None,reposts,None,None], impressions=None, source="export")
    formats = {pid:(media,ext) for pid,media,ext in db.execute("SELECT post,media,external FROM own_formats")}
    per_post, groups = {}, defaultdict(list)
    for p in posts:
        pid = p["id"]
        per_post[pid] = dict(**trajectory(p["samples"],ts(p["created_at"])), actions=actions.get(pid),
                             baseline=p["impressions"]/baseline if baseline and p["impressions"] is not None else None,
                             reasons=[])
        if pid not in ids:
            continue
        media, ext = formats.get(pid,(None,None))
        if ext is None:
            ext = external_links(p["text"], {})
        for dimension, label in content_forms(p, media, ext):
            groups[dimension,label].append(p)
    for label in ("短观点（明确表达判断）", "长教程或实测"):
        groups.setdefault(("写法特征", label), [])
    screen = rewrite_screen(db,now)
    labels = {"engagement":"互动率", "profile":"千次曝光主页点击", "bookmark":"收藏率"}
    for pid,hits in screen.pop("matches").items():
        if pid in per_post:
            for key,hit in hits.items():
                scale = 1000 if key=="profile" else 1
                per_post[pid]["reasons"].append(dict(metric=labels[key],value=hit["value"]*scale,cutoff=hit["cutoff"]*scale))
    followers = list(db.execute("SELECT observed,count FROM followers WHERE observed BETWEEN ? AND ? ORDER BY observed",
                                (now-7*DAY,now)))
    return dict(n=len(views), median=baseline, bins=bins, top_n=top, top_share=sum(views[:top])/sum(views) if sum(views) else None,
                daily=day_series(posts,now), timing=hour_stats(posts,ids), funnel=funnel(posts,followers),
                forms=[dict(dimension=d,label=l,**profile(rows)) for (d,l),rows in sorted(groups.items())],
                actions=weekly_actions(ids,actions), action_coverage=sum(pid in actions for pid in ids), rewrite_pool=screen,
                rate_coverage=[sum(p["engagement_rate"] is not None for p in weekly), len(weekly_bookmark_pairs),
                               sum(p["profile_click_rate"] is not None for p in weekly)], per_post=per_post)
