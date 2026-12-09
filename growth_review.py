"""Local editorial review. Every rate uses counts captured together on a single post."""
import bisect
import hashlib
import json
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from statistics import median

import engine
from insights import CN, DAY, quantile, rewrite_screen
from series import AGE_WINDOWS

TOPICS = {
    "DeepSeek": r"deepseek|深度求索", "Claude / Opus": r"claude|anthropic|(?<![a-z])(?:opus|sonnet)(?![a-z])|克劳德",
    "MiniMax": r"minimax|稀宇", "Qwen": r"qwen|千问", "开源": r"开源|open[- ]source|open weights",
    "马斯克 / xAI": r"马斯克|elon musk|(?<![a-z])(?:grok|xai)(?![a-z])", "大厂动态": r"高管|裁员|内网|内部信|人事变动|离职|收购",
    "AI 编程": r"codex|claude\s*code|cursor|antigravity|vibe.?coding|ai\s*编程",
    "Google / Gemini": r"gemini|deepmind|google|谷歌", "OpenAI / GPT": r"openai|chatgpt|(?<![a-z])gpt[-\s]?\d",
    "字节 / 豆包": r"字节|豆包|bytedance|seedance",
}
ENTITY = [(name, re.compile(pattern, re.I)) for name, pattern in TOPICS.items()]
MODEL = re.compile(r"(?<![A-Za-z0-9])(?:MiniMax\s*[- ]?M\d+(?:\.\d+)*|DeepSeek\s*[- ]?[VR]\d+(?:\.\d+)*|(?:Opus|Sonnet|Gemini|Qwen|GPT)\s*[- ]?\d+(?:\.\d+)*(?:[- ]\d+B)?)",re.I)
WINDOWS = ((.5, .125), (1, .25), (3, .5), (12, 2))
MATCH_WINDOWS = (*WINDOWS, *[w for w in AGE_WINDOWS if w[0] not in (1,3,12)])
RATIOS = ("engagement", "profile", "bookmark", "save_like", "share_like", "profile_eng")
KPI = ("posts","views","median","viral","profile","engagement")
MIN_SIGNAL = 20


def hook(text):
    first = " ".join([line.strip() for line in text.splitlines() if line.strip()][:2])[:150]
    if re.search(r"完蛋|卧槽|我[去靠]|炸裂|真别睡|离谱|惊了|疯了|笑死", first[:25]):
        return "强情绪开场"
    if re.search(r"\d+(?:\.\d+)?\s*(?:%|倍|GB|万|亿|秒)|对比|相比|从.{1,12}到", first, re.I):
        return "数据或对比"
    if re.search(r"[?？]|为什么|能不能", first):
        return "提问"
    if re.search(r"发布|上线|开放|宣布|实测|发现|结论|确认|推出|开源", first):
        return "直给消息或结论"
    return "其他开头"


def load_posts(db, end):
    posts = {}
    for row in db.execute("""SELECT p.id,p.text,p.created,p.post_type,f.media FROM own_posts p
        LEFT JOIN own_formats f ON f.post=p.id WHERE p.post_type IN ('post','quote') AND p.created<=?
        ORDER BY p.created,p.id""",(end,)):
        p = dict(row)
        clean = re.sub(r"https?://\S+", " ", p["text"])
        p.update(topics=[name for name, pattern in ENTITY if pattern.search(clean)], hook=hook(clean),
                 samples=[], events=[re.sub(r"\s+", "", m).upper() for m in MODEL.findall(clean)])
        posts[p["id"]] = p
    for row in db.execute("""SELECT s.*,a.likes,a.replies,a.reposts,a.quotes,a.bookmarks FROM own_samples s
        LEFT JOIN own_actions a USING(post,observed) WHERE s.observed<=? ORDER BY s.post,s.observed""",(end,)):
        p = posts.get(row["post"])
        if p and row["observed"] >= p["created"]:
            p["samples"].append(dict(row))
    return list(posts.values())


def pairs(s):
    shares = s["reposts"] + s["quotes"] if s["reposts"] is not None and s["quotes"] is not None else None
    return {"engagement":(s["engagements"],s["impressions"]), "profile":(s["profile_clicks"],s["impressions"]),
            "bookmark":(s["bookmarks"],s["impressions"]), "save_like":(s["bookmarks"],s["likes"]),
            "share_like":(shares,s["likes"]), "profile_eng":(s["profile_clicks"],s["engagements"])}


def facts(p, end):
    observed = [s for s in p["samples"] if s["observed"]<=end]
    views = next((s["impressions"] for s in reversed(observed) if s["impressions"] is not None),None)
    matched = {}
    for s in reversed(observed):
        for key,(num,den) in pairs(s).items():
            if key not in matched and num is not None and den is not None and den>0:
                matched[key] = (num,den)
        if len(matched)==len(RATIOS):
            break
    return dict(id=p["id"], excerpt=" ".join(p["text"].split())[:100], created=p["created"], topics=p["topics"],
                hook=p["hook"], form=("引用帖" if p["post_type"]=="quote" else "独立主帖")+" · "+(p["media"] or "附件未知"),
                views=views, pairs=matched, ratios={k:v[0]/v[1] for k,v in matched.items()})


def summarize(rows):
    views = [r["views"] for r in rows if r["views"] is not None]
    result = dict(posts=len(rows),views=sum(views) if views else None,median=median(views) if views else None,
                  viral=sum(v>10000 for v in views)/len(views) if views else None)
    coverage = dict(posts=len(rows),views=len(views),median=len(views),viral=len(views))
    for key in RATIOS:
        valid = [r["pairs"][key] for r in rows if key in r["pairs"]]
        result[key] = sum(a for a,b in valid)/sum(b for a,b in valid) if valid else None
        coverage[key] = len(valid)
    result["coverage"] = coverage
    return result


def period(posts, start, end):
    rows = [facts(p,end) for p in posts if start <= p["created"] < end]
    metrics = summarize(rows)
    days = {}
    for k in KPI:
        valid = [r for r in rows if k=="posts" or (r["views"] is not None if k in ("median","views","viral") else k in r["pairs"])]
        days[k] = len({int((r["created"]-start)//DAY) for r in valid})
    metrics["days"] = days
    return rows, metrics


def comparison(posts,start,end,db):
    current, cur = period(posts,start,end)
    previous, prev = period(posts,start-7*DAY,end-7*DAY)
    changes = {}
    for k in KPI:
        a,b = prev[k],cur[k]
        changes[k] = (b/a-1 if min(prev["days"][k],cur["days"][k])==7 and a and b is not None else None)
    complete=[]
    for stats,lo,hi in ((cur,start,end),(prev,start-7*DAY,end-7*DAY)):
        data=list(db.execute("SELECT observed,count FROM followers WHERE observed>=? AND observed<? ORDER BY observed",(lo,hi)))
        stats["net"]=data[-1][1]-data[0][1] if len(data)>1 else None
        stats["days"]["net"]=len({int((r[0]-lo)//DAY) for r in data})
        stats["coverage"]["net"]=len(data)
        complete.append(len(data)>1 and data[0][0]-lo<=DAY and hi-data[-1][0]<=DAY)
    changes["net"]=cur["net"]-prev["net"] if all(complete) else None
    return current, previous, dict(current=cur,previous=prev,changes=changes)


def groups(rows,key):
    grouped = defaultdict(list)
    for r in rows:
        names = (r["topics"] or ["未识别实体"]) if key=="topics" else [r["hook"]]
        for name in names:
            grouped[name].append(r)
    return {name:summarize(group) for name,group in grouped.items()}


def hook_trends(current,previous,periods):
    a,b = groups(current,"hook"),groups(previous,"hook")
    result = []
    for label in sorted(a.keys()|b.keys()):
        new,old = a.get(label,summarize([])),b.get(label,summarize([]))
        change = None
        if (min(new["coverage"]["median"],old["coverage"]["median"])>=4 and old["median"]
                and min(periods[p]["days"]["median"] for p in ("current","previous"))==7):
            change = new["median"]/old["median"]-1
        result.append(dict(label=label,current=new,previous=old,change=change))
    return result


def nearest(p,hour,tolerance,paired=False):
    target = p["created"]+hour*3600
    return min((s for s in p["samples"] if s["impressions"] is not None and abs(s["observed"]-target)<=tolerance*3600
                and (not paired or (s["profile_clicks"] is not None and s["impressions"]>0))),
               key=lambda s:abs(s["observed"]-target),default=None)


def age_analysis(posts):
    baselines, signals = [],defaultdict(list)
    for hour,tol in WINDOWS:
        history = []
        matched = [(p,nearest(p,hour,tol)) for p in posts]
        observed = sorted((s["observed"],p["created"],s["impressions"]) for p,s in matched if s)
        cursor = 0
        for p,s in matched:
            if not s:
                continue
            while cursor < len(observed) and observed[cursor][0] < p["created"]:
                bisect.insort(history, observed[cursor][2])
                cursor += 1
            v=s["impressions"]
            p50,p90=quantile(history,.5),quantile(history,.9)
            status="历史样本不足"
            if len(history)>=MIN_SIGNAL:
                status="超过同期 P90" if v>p90 else "低于同期中位" if v<p50 else "同期常规区间"
            signals[p["id"]].append(dict(hour=hour,views=v,n=len(history),p50=p50,p90=p90,status=status))
        all_values=sorted(v for _,_,v in observed)
        baselines.append(dict(hour=hour,n=len(all_values),p50=quantile(all_values,.5),p90=quantile(all_values,.9)))
    return baselines,signals


def takeoff(p, signals):
    labels=[]
    if any(s["hour"]<=1 and s["status"]=="超过同期 P90" for s in signals):
        labels.append("首小时高位")
    points=[s for s in p["samples"] if s["impressions"] is not None]
    spans=[(b["observed"],(b["impressions"]-a["impressions"])/(b["observed"]-a["observed"]))
           for a,b in zip(points,points[1:]) if b["observed"]>a["observed"]]
    if any(b[0]>=p["created"]+7200 and 0<=b[1]<a[1] and c[1]>b[1] for a,b,c in zip(spans,spans[1:],spans[2:])):
        labels.append("两小时后再次加速")
    return labels


def shortlist(rows, screen):
    result=[]
    for row in rows:
        hit = screen["matches"].get(row["id"])
        if hit:
            ratios = {**row["ratios"], **{key: item["value"] for key,item in hit.items()}}
            paired = {**row["pairs"], **{key:(item["count"],item["views"]) for key,item in hit.items()}}
            result.append(dict(row, ratios=ratios, pairs=paired, reasons=list(hit), baseline=screen["median"],
                               relative=row["views"]/screen["median"]))
    return sorted(result,key=lambda r:(-sum(k in r["reasons"] for k in ("bookmark","engagement")), -len(r["reasons"]),r["relative"],r["id"]))


def clusters(posts):
    buckets=defaultdict(list)
    for p in posts:
        labels=set(p["events"]) if p["events"] else set(p["topics"])-{"开源","大厂动态"}
        for label in labels:
            buckets[label].append(p)
    candidates=[]
    for label, rows in buckets.items():
        run=[]
        for p in rows+[None]:
            if run and (not p or p["created"]-run[-1]["created"]>3*DAY or p["created"]-run[0]["created"]>7*DAY):
                if len(run)>=2:
                    day=datetime.fromtimestamp(run[0]["created"],CN).date().isoformat()
                    candidates.append(dict(name=label+" · "+day,ids=[r["id"] for r in run]))
                run=[]
            if p:
                run.append(p)
    return sorted(candidates,key=lambda g:(-len(g["ids"]),g["name"]))


def response_times(db,posts,rows,annotations,end):
    sources={r["id"]:dict(r) for r in db.execute("SELECT id,text,created,handle FROM posts WHERE seen<=? AND created<=?",(end,end))}
    by_ref=defaultdict(set)
    for pid,ref in db.execute("SELECT post,ref FROM refs"):
        if pid in sources:
            by_ref[ref].add(pid)
    own_refs=defaultdict(set)
    for pid,ref in db.execute("SELECT post,ref FROM own_source_refs"):
        own_refs[pid].add(ref)
    groups=[[],[],[]]
    matched=[]
    by_id={r["id"]:r for r in rows}
    for p in posts:
        if p["id"] not in by_id:
            continue
        chosen=annotations.get(p["id"],{}).get("news")
        ids={chosen} if chosen else set().union(*(by_ref.get(k,set()) for k in (engine._refs(p)|own_refs[p["id"]])))
        valid=[sources[k] for k in ids if k in sources and sources[k]["created"]<=p["created"] and k!=p["id"]]
        if not valid:
            continue
        src=min(valid,key=lambda r:r["created"])
        minutes=(p["created"]-src["created"])/60
        groups[0 if minutes<=30 else 1 if minutes<120 else 2].append(by_id[p["id"]])
        matched.append(dict(id=p["id"],source=src["id"],handle=src["handle"],minutes=minutes,manual=bool(chosen)))
    return dict(bands=[summarize(g) for g in groups],matched=matched,available=len(sources),
                sources=[dict(id=s["id"],text=s["text"][:70],created=s["created"]) for s in sources.values()])


def init(path):
    with engine._db(path) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS review_notes (
            post TEXT PRIMARY KEY REFERENCES own_posts(id), note TEXT NOT NULL, tags TEXT NOT NULL,
            news TEXT REFERENCES posts(id), follows INTEGER, follows_hours INTEGER
        );
        CREATE TABLE IF NOT EXISTS review_queue (
            post TEXT PRIMARY KEY REFERENCES own_posts(id), status TEXT NOT NULL
                CHECK(status IN ('pending','rewritten','ignored')), newer TEXT REFERENCES own_posts(id)
        );
        CREATE TABLE IF NOT EXISTS review_reports (
            id INTEGER PRIMARY KEY, end_date TEXT NOT NULL, generated REAL NOT NULL,
            digest TEXT NOT NULL, document TEXT NOT NULL, UNIQUE(end_date,digest)
        );
        """)


def notes(db):
    return {r["post"]:dict(r) for r in db.execute("SELECT * FROM review_notes")}


def compare_rewrite(old,new,annotations):
    # Prefer a mature common checkpoint; both posts must have actually been sampled there.
    options=[]
    for h,tol in sorted(MATCH_WINDOWS,key=lambda w:(abs(w[0]-24),w[0])):
        a,b=nearest(old,h,tol),nearest(new,h,tol)
        if a and b:
            options.append((h,tol,a,b))
    result=dict(hour=None,views=None,profile=None,follow_delta=None,follow_hour=None)
    result["latest"]=[]
    for post in (old,new):
        last=next((s for s in reversed(post["samples"]) if s["impressions"] is not None),None)
        result["latest"].append(dict(views=last["impressions"],age=(last["observed"]-post["created"])/3600) if last else None)
    if options:
        h,tol,a,b=options[0]
        result.update(hour=h,views=[a["impressions"],b["impressions"]],
                      ages=[(s["observed"]-p["created"])/3600 for s,p in ((a,old),(b,new))])
        x,y=nearest(old,h,tol,True),nearest(new,h,tol,True)
        if x and y:
            result["profile"]=[1000*s["profile_clicks"]/s["impressions"] for s in (x,y)]
    x,y=(annotations.get(p["id"],{}) for p in (old,new))
    if x.get("follows") is not None and y.get("follows") is not None and x["follows_hours"]==y["follows_hours"]:
        result.update(follow_delta=y["follows"]-x["follows"], follow_hour=x["follows_hours"],
                      follows=[x["follows"],y["follows"]])
    return result


def current(path,now=None):
    end=time.time() if now is None else now
    with engine._db(path) as db:
        db.execute("BEGIN")
        posts=load_posts(db,end)
        by_id={p["id"]:p for p in posts}
        annotations=notes(db)
        cur,prev,periods=comparison(posts,end-7*DAY,end,db)
        queue={}
        for row in db.execute("SELECT * FROM review_queue ORDER BY rowid DESC"):
            pid=row["post"]
            if pid not in by_id:
                continue
            entry=dict(row)
            if row["newer"] in by_id:
                entry["compare"]=compare_rewrite(by_id[pid],by_id[row["newer"]],annotations)
            queue[pid]=entry
        old=[facts(p,end) for p in posts if 7*DAY<=end-p["created"]<=14*DAY]
        screen=rewrite_screen(db,end,oldest=end-14*DAY)
        ready=[r for r in shortlist(old,screen) if queue.get(r["id"],{}).get("status","pending")=="pending"]
        age,signals=age_analysis(posts)
        facts_by_id={p["id"]:facts(p,end) for p in posts}
        meta={pid:dict(ratios=r["ratios"],pairs=r["pairs"],views=r["views"],signals=signals[pid],pattern=takeoff(by_id[pid],signals[pid]),
                       topics=r["topics"],hook=r["hook"]) for pid,r in facts_by_id.items()}
        candidates=clusters(posts)
        tags=defaultdict(list)
        for pid,tag in db.execute("SELECT post,tag FROM own_series_tags"):
            if pid in by_id:
                tags[tag].append(pid)
        suggestions=[g for g in candidates if not set(g["ids"]).issubset(tags.get(g["name"],[]))]
        curves={}
        for tag,ids in tags.items():
            group=sorted((by_id[k] for k in ids),key=lambda p:p["created"])
            curves[tag]={str(h):[(s["impressions"] if s else None) for s in (nearest(p,h,tol) for p in group)]
                         for h,tol in AGE_WINDOWS}
        news=response_times(db,posts,cur,annotations,end)
        reports=[dict(r) for r in db.execute("SELECT id,end_date,generated FROM review_reports ORDER BY end_date DESC,id DESC")]
    return dict(periods=periods,entities=groups(cur,"topics"),hooks=hook_trends(cur,prev,periods),age=age,
                meta=meta,annotations=annotations,queue=queue,priority=ready[:5],pool=len(old),
                index=[dict(id=p["id"],text=facts_by_id[p["id"]]["excerpt"],created=p["created"]) for p in reversed(posts)],
                suggestions=suggestions,curves=curves,news=news,reports=reports)


def own_post(db,pid):
    if not isinstance(pid,str):
        raise ValueError("请选择归档中的主帖。")
    row=db.execute("SELECT id,created FROM own_posts WHERE id=? AND post_type IN ('post','quote')",(pid,)).fetchone()
    if row is None:
        raise ValueError("找不到这条归档主帖。")
    return row


def change(path,body):
    with engine._db(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if body.get("action")=="confirm":
            selected=next((g for g in clusters(load_posts(db,time.time())) if g["name"]==body.get("name")),None)
            if not selected or selected["ids"]!=body.get("ids"):
                raise ValueError("系列候选已变化，请刷新后再确认。")
            db.executemany("INSERT OR IGNORE INTO own_series_tags(post,tag) VALUES(?,?)",
                           [(pid,selected["name"]) for pid in selected["ids"]])
            return {"saved":True}
        post=own_post(db,body.get("id"))
        pid=post["id"]
        if body.get("action") in ("note","queue") and "base" in body:
            table="review_notes" if body["action"]=="note" else "review_queue"
            existing=db.execute("SELECT * FROM "+table+" WHERE post=?",(pid,)).fetchone()
            if body["base"] != (dict(existing) if existing else None):
                raise ValueError("这条记录已在其他页面更新。请关闭编辑框、刷新后再保存。")
        if body.get("action")=="note":
            note,tags=body.get("note",""),body.get("tags","")
            if not isinstance(note,str) or len(note)>500 or not isinstance(tags,str) or len(tags)>120:
                raise ValueError("短评最多 500 字，标签最多 120 字。")
            news=body.get("news") or None
            if news is not None and (not isinstance(news,str) or not db.execute(
                    "SELECT 1 FROM posts WHERE id=? AND id<>? AND created<=?",(news,pid,post["created"])).fetchone()):
                raise ValueError("请选择发布于这条主帖之前的本地新闻。")
            count,hour=body.get("follows"),body.get("follows_hours")
            if count is not None or hour is not None:
                if (type(count) is not int or not 0<=count<=2**53-1 or type(hour) is not int or not 1<=hour<=8760):
                    raise ValueError("手工帖级关注数须为非负整数，同时填写 1–8760 小时的实测帖龄。")
            db.execute("INSERT OR REPLACE INTO review_notes VALUES(?,?,?,?,?,?)",(pid,note.strip(),tags.strip(),news,count,hour))
        elif body.get("action")=="queue":
            status=body.get("status")
            if status not in ("pending","rewritten","ignored"):
                raise ValueError("重写状态无效。")
            newer=body.get("newer") if status=="rewritten" else None
            if status=="rewritten" and own_post(db,newer)["created"]<=post["created"]:
                raise ValueError("请关联发布于原帖之后的主帖。")
            db.execute("INSERT OR REPLACE INTO review_queue VALUES(?,?,?)",(pid,status,newer))
        else:
            raise ValueError("未知的复盘操作。")
    return {"saved":True}


def angle(r):
    topic=" / ".join(r["topics"][:2]) or "原帖"
    if r["hook"]=="强情绪开场":
        return "把「"+topic+"」最具体的变化提到首句，第二句给原文或实测证据。"
    if "bookmark" in r.get("reasons",[]):
        return "把「"+topic+"」的操作步骤整理成可直接照做的清单，首句写明适用场景。"
    if "profile" in r.get("reasons",[]):
        return "围绕「"+topic+"」补一个自己的使用案例，结尾接上原帖未回答的问题。"
    return "把「"+topic+"」改成单一发现，首句写结果，第二句给一个可核对的细节。"


def report_document(db,last_day,now):
    tomorrow=datetime.combine(last_day+timedelta(days=1),datetime.min.time(),CN).timestamp()
    start=tomorrow-7*DAY
    end=min(tomorrow,now)
    posts=load_posts(db,end)
    cur,prev,periods=comparison(posts,start,end,db)
    if not cur:
        raise ValueError("所选七天没有归档主帖，请选择有记录的日期。")
    topics=groups(cur,"topics")
    hooks=hook_trends(cur,prev,periods)
    # Do not put ignored or already rewritten posts back into a new writing plan.
    inactive={r[0] for r in db.execute("SELECT post FROM review_queue WHERE status!='pending'")}
    overlooked=[dict(r,angle=angle(r)) for r in shortlist(cur,rewrite_screen(db,end)) if r["id"] not in inactive][:3]
    known=[r for r in cur if r["views"] is not None and r["views"]>0]
    floor=median([r["views"] for r in known]) if known else 0
    selections=[]
    for key,label in (("views","最高曝光"),("profile","主页点击效率"),("bookmark","收藏效率"),("engagement","互动效率"),("views","曝光样本")):
        pool=[r for r in known if r["id"] not in {v["id"] for v in selections} and
              (key=="views" or (r["views"]>=floor and r["ratios"].get(key,0)>0))]
        if pool:
            pick=max(pool,key=lambda r:r["views"] if key=="views" else r["ratios"][key])
            selections.append(dict(pick,why=label))
        if len(selections)==3:
            break
    selected_ids={r["id"] for r in selections}
    rest=sorted((r for r in known if r["id"] not in selected_ids),key=lambda r:-r["views"])
    selections.extend(dict(r,why="曝光样本") for r in rest[:3-len(selections)])
    freq=defaultdict(int)
    for r in selections:
        for word in [*r["topics"],r["hook"],r["form"]]:
            freq[word]+=1
    common=[k for k in sorted(freq,key=freq.get,reverse=True) if freq[k]>1]
    entities=[(m["profile"],k,m) for k,m in topics.items() if k!="未识别实体" and m["coverage"]["profile"]>=3 and m["profile"]]
    strategies=[]
    if entities:
        value,topic,m=max(entities,key=lambda a:a[0])
        strategies.append(f"再做一条{topic}的实测或跟进。该话题 {m['coverage']['profile']} 条有效样本每千次曝光有 {value*1000:.2f} 次主页点击，下周用同口径检验。")
    else:
        strategies.append("选两个已写过的话题各发一条同形态主帖，记录同帖龄主页点击，建立选题对照。")
    if overlooked:
        strategies.append("重写「"+overlooked[0]["excerpt"][:30]+"」："+overlooked[0]["angle"])
    else:
        strategies.append("选一条曝光低于中位数的候选，先补同次互动数据，再决定是否改写。")
    fatigue=[h for h in hooks if h["change"] is not None and h["change"]<0]
    if fatigue:
        low=min(fatigue,key=lambda h:h["change"])
        strategies.append("为一次「"+low["label"]+"」开头换成另一种写法，保留题材和帖龄做对比，该组中位曝光环比下降 "+f"{-low['change']:.0%}。")
    else:
        strategies.append("下一组同题帖分别用直给结论和数据对比开头，在发布后约 1 小时手动留样，比较起量差距。")
    return dict(start=datetime.fromtimestamp(start,CN).date().isoformat(),end=last_day.isoformat(),
                periods=periods,replicate=selections,common=common,rewrite=overlooked,strategies=strategies)


def save_report(path,body,now=None):
    now=time.time() if now is None else now
    try:
        day=date.fromisoformat(body.get("end",""))
    except (TypeError,ValueError):
        raise ValueError("请选择七天周期的结束日期。") from None
    if day.year<1970:
        raise ValueError("所选日期没有归档主帖。")
    if day>datetime.fromtimestamp(now,CN).date():
        raise ValueError("周期结束日期不能晚于今天。")
    with engine._db(path) as db:
        db.execute("BEGIN IMMEDIATE")
        doc=report_document(db,day,now)
        data=json.dumps(doc,ensure_ascii=False,allow_nan=False,sort_keys=True)
        digest=hashlib.sha256(data.encode()).hexdigest()
        db.execute("INSERT OR IGNORE INTO review_reports(end_date,generated,digest,document) VALUES(?,?,?,?)",
                   (day.isoformat(),now,digest,data))
        row=db.execute("SELECT id,generated FROM review_reports WHERE end_date=? AND digest=?",(day.isoformat(),digest)).fetchone()
    return dict(id=row["id"],generated=row["generated"],document=doc)


def get_report(path,raw):
    if not raw.isascii() or not raw.isdigit() or len(raw)>18:
        raise ValueError("纪要编号无效。")
    with engine._db(path) as db:
        row=db.execute("SELECT id,generated,document FROM review_reports WHERE id=?",(int(raw),)).fetchone()
    if not row:
        raise ValueError("未找到这份本地纪要。")
    return dict(id=row["id"],generated=row["generated"],document=json.loads(row["document"]))
