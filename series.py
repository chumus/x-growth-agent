"""User-defined series over archived main posts; all reads and writes stay local."""
import statistics
import unicodedata

import engine


# The same age and tolerance apply across every series in one comparison.
AGE_WINDOWS = ((1, 0.25), (3, 0.5), (6, 1), (12, 2), (24, 4), (48, 8),
               (72, 12), (96, 12), (120, 12), (144, 12), (168, 24))


def init(db_path):
    with engine._db(db_path) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS own_series_tags (
            post TEXT NOT NULL REFERENCES own_posts(id) ON DELETE CASCADE,
            tag TEXT NOT NULL,
            PRIMARY KEY(post, tag)
        )""")


def change(db_path, body):
    action = body.get("action")
    post = body.get("post_id")
    raw = body.get("tag")
    if action not in ("add", "remove") or not isinstance(post, str) or not isinstance(raw, str):
        raise ValueError("请选择一条主帖和对应的标签操作。")
    tag = unicodedata.normalize("NFC", raw.strip())
    if not 1 <= len(tag) <= 64 or any(unicodedata.category(c) in ("Cc", "Zl", "Zp") for c in tag):
        raise ValueError("标签须为 1 至 64 个字符，且不含换行或控制字符。")
    with engine._db(db_path) as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM own_posts WHERE id=? AND post_type IN ('post','quote')",
                          (post,)).fetchone():
            raise ValueError("找不到对应的已归档主帖。")
        if action == "add":
            db.execute("INSERT OR IGNORE INTO own_series_tags(post,tag) VALUES(?,?)", (post, tag))
        else:
            db.execute("DELETE FROM own_series_tags WHERE post=? AND tag=?", (post, tag))
        tags = [r[0] for r in db.execute("SELECT tag FROM own_series_tags WHERE post=? ORDER BY tag", (post,))]
    return {"ok": True, "tags": tags}


def _metrics(ids, by_post, hour, tolerance):
    impressions, rates = [], []
    for post_id in ids:
        eligible = [s for s in by_post.get(post_id, []) if abs(s["age"] - hour) <= tolerance]
        if eligible:
            nearest = min(eligible, key=lambda s: abs(s["age"] - hour))
            impressions.append(nearest["impressions"])
        pairs = [s for s in eligible if s["impressions"] > 0 and s["engagements"] is not None]
        if pairs:
            pair = min(pairs, key=lambda s: abs(s["age"] - hour))
            rates.append(pair["engagements"] / pair["impressions"])
    return {
        "exposure_count": len(impressions), "rate_count": len(rates),
        "median_impressions": statistics.median(impressions) if impressions else None,
        "median_rate": statistics.median(rates) if rates else None,
    }


def read(db_path):
    groups, memberships, by_post = {}, {}, {}
    with engine._db(db_path) as db:
        db.execute("BEGIN")
        for row in db.execute("""SELECT t.post,t.tag,p.text,p.created FROM own_series_tags t
                JOIN own_posts p ON p.id=t.post WHERE p.post_type IN ('post','quote')
                ORDER BY t.tag,p.created DESC,p.id DESC"""):
            post = row["post"]
            memberships.setdefault(post, []).append(row["tag"])
            groups.setdefault(row["tag"], []).append({
                "id": post, "excerpt": " ".join(row["text"].split())[:100],
                "created_at": engine._iso(row["created"]),
            })
        if groups:
            for r in db.execute("""SELECT p.id,(s.observed-p.created)/3600.0 AS age,
                    s.impressions,s.engagements
                    FROM own_samples s JOIN own_posts p ON p.id=s.post
                    WHERE p.post_type IN ('post','quote') AND s.impressions IS NOT NULL
                    AND s.observed>=p.created AND EXISTS
                       (SELECT 1 FROM own_series_tags t WHERE t.post=p.id)
                    ORDER BY p.id,s.observed"""):
                by_post.setdefault(r["id"], []).append(r)
    result = []
    for name, posts in groups.items():
        ids = [p["id"] for p in posts]
        result.append({"name": name, "posts": posts,
                       "by_age": {str(h): _metrics(ids, by_post, h, margin) for h, margin in AGE_WINDOWS}})
    return {"groups": result, "memberships": memberships,
            "windows": [{"hour": h, "low": h-margin, "high": h+margin} for h, margin in AGE_WINDOWS]}
