"""Deep post observations and the local follow-up inbox. No network calls here."""
import json
from datetime import datetime

DAY = 86400
FIELDS = "context_annotations,note_tweet,conversation_id,referenced_tweets,attachments"
MEDIA_FIELDS = "type,duration_ms,public_metrics"
PRIVATE_MEDIA = MEDIA_FIELDS + ",non_public_metrics,organic_metrics"


def prepare(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS own_depth(post TEXT PRIMARY KEY, tags TEXT, videos TEXT, observed REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS own_continuations(id TEXT PRIMARY KEY, root TEXT NOT NULL, created REAL NOT NULL,
            views INTEGER, observed REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS continued_root ON own_continuations(root,created);
        CREATE TABLE IF NOT EXISTS engage_items(owner TEXT NOT NULL, kind TEXT NOT NULL, target TEXT NOT NULL,
            id TEXT NOT NULL, author TEXT NOT NULL, payload TEXT NOT NULL, done INTEGER DEFAULT 0, saved INTEGER DEFAULT 0,
            PRIMARY KEY(owner,kind,target,id));
        CREATE TABLE IF NOT EXISTS engage_checks(owner TEXT, kind TEXT, target TEXT, at REAL NOT NULL,
            status TEXT NOT NULL, payload TEXT, PRIMARY KEY(owner,kind,target));
        CREATE TABLE IF NOT EXISTS engage_reads(owner TEXT, day INTEGER, kind TEXT, id TEXT,
            PRIMARY KEY(owner,day,kind,id));
    """)
    columns={r[1] for r in db.execute("PRAGMA table_info(own_depth)")}
    for name in ("conversation","refs"):
        if name not in columns:
            db.execute(f"ALTER TABLE own_depth ADD COLUMN {name} TEXT")


def enriched(params, private):
    fields = list(dict.fromkeys((params["tweet.fields"]+","+FIELDS).split(",")))
    return dict(params, **{"tweet.fields":",".join(fields), "expansions":"attachments.media_keys",
                           "media.fields":PRIVATE_MEDIA if private else MEDIA_FIELDS})


def attach_media(response):
    media = {m["media_key"]:m for m in (response.get("includes") or {}).get("media",[]) if "media_key" in m}
    posts = response.get("data") or []
    if not isinstance(posts,list) or any(not isinstance(p,dict) for p in posts):
        raise ValueError("X 返回的帖子列表格式无效")
    for p in posts:
        keys = (p.get("attachments") or {}).get("media_keys",[])
        p["_media"] = [media[k] for k in keys if k in media]
    return posts


def capture(db,p,at):
    tags = list(dict.fromkeys(v["name"] for pair in p.get("context_annotations",[])
                              for v in (pair.get("domain") or {},pair.get("entity") or {}) if v.get("name")))
    note=(p.get("note_tweet") or {}).get("text")
    if note:
        db.execute("UPDATE own_posts SET text=? WHERE id=? AND text<>?",(note,p["id"],note))
    previous=db.execute("SELECT videos FROM own_depth WHERE post=?",(p["id"],)).fetchone()
    previous_videos={v["key"]:v for v in json.loads(previous[0])} if previous and previous[0] else {}
    videos=[]
    for m in p.get("_media",[]):
        if m.get("type")!="video":
            continue
        video=dict(key=m["media_key"],duration_ms=m.get("duration_ms"),at=at)
        for source in ("non_public_metrics","organic_metrics","public_metrics"):
            metrics=m.get(source) or {}
            if metrics.get("playback_0_count") is not None:
                video.update(source=source,counts=[metrics.get(f"playback_{q}_count") for q in (0,25,50,75,100)])
                break
        else:
            video=previous_videos.get(video["key"],dict(video,source=None,counts=[None]*5))
        videos.append(video)
    db.execute("""INSERT INTO own_depth(post,tags,videos,observed,conversation,refs) VALUES(?,?,?,?,?,?)
        ON CONFLICT(post) DO UPDATE SET tags=excluded.tags,videos=coalesce(excluded.videos,own_depth.videos),
        conversation=coalesce(excluded.conversation,own_depth.conversation),refs=coalesce(excluded.refs,own_depth.refs),
        observed=excluded.observed WHERE excluded.observed>=own_depth.observed""",
        (p["id"],json.dumps(tags,ensure_ascii=False),json.dumps(videos) if videos else None,at,
         p.get("conversation_id"),json.dumps(p.get("referenced_tweets",[])) if "conversation_id" in p else None))


def continuation(db,p,owner,at):
    root=p.get("conversation_id")
    parents=[r.get("id") for r in p.get("referenced_tweets",[]) if r.get("type")=="replied_to"]
    if (not root or p.get("author_id")!=owner or p.get("in_reply_to_user_id")!=owner or root not in parents
            or not p.get("created_at")):
        return
    created=datetime.fromisoformat(p["created_at"].replace("Z","+00:00")).timestamp()
    db.execute("""INSERT INTO own_continuations VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
        views=coalesce(excluded.views,own_continuations.views),observed=excluded.observed
        WHERE excluded.observed>=own_continuations.observed""",
        (p["id"],root,created,(p.get("public_metrics") or {}).get("impression_count"),at))


def depths(db,posts,now):
    lookup={p["id"]:p for p in posts}
    for pid,quotes in db.execute("""SELECT post,quotes FROM own_actions WHERE quotes IS NOT NULL
            AND (post,observed) IN (SELECT post,max(observed) FROM own_actions WHERE quotes IS NOT NULL AND observed<=? GROUP BY post)""",(now,)):
        if pid in lookup: lookup[pid]["quote_count"]=quotes
    for pid,tags,videos,at,root,refs in db.execute("SELECT post,tags,videos,observed,conversation,refs FROM own_depth WHERE observed<=?",(now,)):
        if pid in lookup:
            lookup[pid]["depth"]=dict(tags=json.loads(tags),videos=json.loads(videos or "[]"),at=at,
                                     conversation_id=root,referenced_tweets=json.loads(refs or "[]"))
    for pid,root,created,views,at in db.execute("SELECT * FROM own_continuations WHERE observed<=? ORDER BY created,id",(now,)):
        if root in lookup:
            lookup[root].setdefault("continuation", dict(id=pid,views=views,at=at))


def interaction_rows(db,owner,kind,target,resp,at):
    authors={u["id"]:u for u in (resp.get("includes") or {}).get("users",[])}
    for p in resp.get("data") or []:
        author=p.get("author_id")
        if not author or not p.get("id"): continue
        if author==owner:
            continuation(db,p,owner,at)
            continue
        u=authors.get(author,{})
        refs=p.get("referenced_tweets") or []
        parent=next((r.get("id") for r in refs if r.get("type")=="replied_to"),None)
        root=target if kind=="quotes" else p.get("conversation_id") if parent else None
        metrics=p.get("public_metrics") or {}
        item=dict(id=p["id"],author=author,name=u.get("name"),handle=u.get("username"),avatar=u.get("profile_image_url"),
                  followers=(u.get("public_metrics") or {}).get("followers_count"),blue=u.get("verified_type")=="blue",
                  text=(p.get("note_tweet") or {}).get("text") or p.get("text",""), created=p.get("created_at"),
                  views=metrics.get("impression_count"),likes=metrics.get("like_count"),root=root,parent=parent)
        db.execute("""INSERT INTO engage_items(owner,kind,target,id,author,payload) VALUES(?,?,?,?,?,?)
            ON CONFLICT(owner,kind,target,id) DO UPDATE SET payload=excluded.payload""",
            (owner,kind,target,p["id"],author,json.dumps(item,ensure_ascii=False)))


def analytics_values(response,pid):
    row=next((r for r in response.get("data") or [] if r.get("id")==pid),{})
    buckets=row.get("timestamped_metrics") or []
    result={}
    for key in ("follows","detail_expands","impressions"):
        value=row.get(key)
        if value is None and len(buckets)==1:
            value=(buckets[0].get("metrics") or {}).get(key)
        result[key]=value if type(value) is int and value>=0 else None
    return result


def read(db,owner,include_items=True):
    checks={}
    for kind,target,at,status,payload in db.execute("SELECT kind,target,at,status,payload FROM engage_checks WHERE owner=?",(owner,)):
        checks[kind+":"+target]=dict(at=at,status=status,data=json.loads(payload) if payload else None)
    items=[]
    if not include_items:
        return dict(checks=checks,items=items)
    for row in db.execute("""SELECT e.kind,e.target,e.payload,e.done,e.saved,p.text AS original,p.created AS published
            FROM engage_items e LEFT JOIN own_posts p ON p.id=json_extract(e.payload,'$.root') AND p.post_type IN ('post','quote')
            WHERE owner=? ORDER BY e.id DESC""",(owner,)):
        items.append(dict(json.loads(row["payload"]),kind=row["kind"],target=row["target"],done=bool(row["done"]),
                          saved=bool(row["saved"]),original=row["original"],published=row["published"]))
    return dict(checks=checks,items=items)


def mark(db,owner,body):
    column={"handled":"done","topic":"saved"}.get(body.get("action"))
    if not column or type(body.get("value")) is not bool: raise ValueError("无效的跟进状态")
    changed=db.execute(f"UPDATE engage_items SET {column}=? WHERE owner=? AND kind='mentions' AND target='' AND id=?",
                       (body["value"],owner,body.get("id")))
    if not changed.rowcount: raise ValueError("未找到该条提及")


def record_check(db,owner,kind,target,at,status,data=None):
    db.execute("INSERT OR REPLACE INTO engage_checks VALUES(?,?,?,?,?,?)",
               (owner,kind,target,at,status,json.dumps(data) if data is not None else None))


def billable(db,owner,day,posts,users,post_unit,user_unit):
    cost=0
    for kind,rows,unit in (("post",posts,post_unit),("user",users,user_unit)):
        for r in rows:
            if not r.get("id"): continue
            added=db.execute("INSERT OR IGNORE INTO engage_reads VALUES(?,?,?,?)",(owner,day,kind,r["id"]))
            cost+=added.rowcount*unit
    return cost
