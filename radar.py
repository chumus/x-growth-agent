"""Manual news and signal queries. Page reads use only the local archive."""
import json
import math
import re
import time

import account
import budget
import engagement
import engine


TERMS = ["DeepSeek", "Anthropic OR Claude", "OpenAI OR GPT", "MiniMax", "Qwen", "xAI OR Grok", "Gemini", "Cursor"]
GROUPS = {
    "官方与产品": "OpenAI AnthropicAI GoogleDeepMind GoogleAI xai deepseek_ai Qwen_LM MistralAI huggingface cursor_ai AIatMeta NVIDIAAI",
    "研究员与创始人": "sama karpathy demishassabis jeffdean ylecun AndrewYNg fchollet gdb",
}
SOURCES = [dict(handle=h, group=g, enabled=True) for g, handles in GROUPS.items() for h in handles.split()]
USER_FIELDS = "name,username,profile_image_url,public_metrics"
NEWS_UNIT_ESTIMATE = 5  # The public rate card does not separately list news search.
COUNT_UNIT = 5
PREFIX = "radar/"


def read(db, key, default=None):
    row = db.execute("SELECT value FROM engine_flags WHERE key=?", (PREFIX+key,)).fetchone()
    return json.loads(row[0]) if row else default


def write(db, key, value):
    db.execute("INSERT OR REPLACE INTO engine_flags VALUES(?,?)", (PREFIX+key,json.dumps(value,ensure_ascii=False)))


def config(db):
    return read(db,"config",dict(terms=TERMS, sources=SOURCES))


def state(path):
    with engine._db(path) as db:
        cfg = config(db)
        result = {key[len(PREFIX):]:json.loads(value) for key,value in db.execute(
            "SELECT key,value FROM engine_flags WHERE key LIKE 'radar/%' AND key NOT IN ('radar/config','radar/profiles')")}
    return dict(config=cfg, results=result)


def configure(db, body):
    cfg = config(db)
    key = body.get("key")
    rows = body.get("rows")
    if not isinstance(rows,list) or len(rows)>32:
        raise ValueError("每个监控池最多 32 项。")
    if key=="terms":
        if any(not isinstance(t,str) or not re.fullmatch(r'[\w#+. -]{1,80}',t) or not t.strip() for t in rows):
            raise ValueError("词组可填写产品名或用 OR 连接的关键词，最长 80 字。")
        values = [" ".join(t.split()) for t in rows]
        names = [s.casefold() for s in values]
    elif key=="sources":
        values=[]
        for row in rows:
            if not isinstance(row,dict):
                raise ValueError("信源格式无效。")
            handle=str(row.get("handle","")).strip().lstrip("@")
            group=str(row.get("group","")).strip()
            if not re.fullmatch(r"[A-Za-z0-9_]{1,15}",handle) or not group or len(group)>30 or type(row.get("enabled")) is not bool:
                raise ValueError("请检查账号、分组和开关。")
            values.append(dict(handle=handle,group=group,enabled=row["enabled"]))
        names = [r["handle"].lower() for r in values]
        source_query(values)  # reject an overlong query before any paid request
    else:
        raise ValueError("未知的监控池。")
    if len(set(names))!=len(names):
        raise ValueError("监控池中有重复项。")
    if body.get("previous") != cfg[key]:
        raise ValueError("监控池已在其他页面更新，请重新打开编辑。")
    if key=="terms":
        for removed in set(cfg[key])-set(values):
            for prefix in ("count:", "origin:"):
                db.execute("DELETE FROM engine_flags WHERE key=?", (PREFIX+prefix+removed,))
    if key=="sources" and source_query(values)!=source_query(cfg[key]):
        db.execute("DELETE FROM engine_flags WHERE key LIKE 'radar/catch:%'")
    cfg[key]=values
    write(db,"config",cfg)


def source_query(rows):
    froms = ["from:"+r["handle"] for r in rows if r["enabled"]]
    query = "("+" OR ".join(froms)+") lang:en -is:retweet -is:reply" if froms else ""
    if len(query)>512:
        raise ValueError("启用的账号组合超过搜索长度，请关闭部分信源。")
    return query


def volume(response,end):
    start=end-25*3600
    bins=[0]*25
    seen=set()
    meta=response.get("meta") or {}
    rows=response.get("data") or []
    if not isinstance(meta,dict) or not isinstance(rows,list):
        raise ValueError("X 返回的计数格式无效。")
    if response.get("errors"):
        upstream = next((e.get("status") for e in response["errors"]
                         if isinstance(e,dict) and type(e.get("status")) is int), 200)
        raise account.XError(upstream, account.count_error_detail(response) or "X 返回了不完整的计数。")
    if meta.get("next_token") or type(meta.get("total_tweet_count")) is not int:
        raise ValueError("计数未完整返回，已保留上次扫描。")
    for row in rows:
        if not isinstance(row,dict) or not row.get("start") or not row.get("end"):
            raise ValueError("X 返回的时间桶缺少起止时间。")
        a,b=engine._ts(row["start"]),engine._ts(row["end"])
        count=row["tweet_count"]
        if a in seen or not start<=a<b<=end or (a-start)%60 or b-a!=60 or type(count) is not int or count<0:
            raise ValueError("计数时间桶不完整。")
        seen.add(a)
        bins[int(a-start)//3600]+=count
    if sum(bins)!=meta["total_tweet_count"]:
        raise ValueError("计数汇总不一致。")
    mean=sum(bins[:-1])/24
    return dict(at=end, latest=bins[-1], mean=mean, ratio=bins[-1]/mean if mean else None, trend=bins[1:])


def paid(path,token,endpoint,params,maximum,cost,*,tickets=None):
    ticket=budget.reserve(path,maximum,"手动新闻 "+endpoint,manual=True)
    if tickets is not None:
        tickets.append(ticket)
    try:
        response=account._request(account.API+endpoint,params=params,headers={"Authorization":"Bearer "+token})
    except account.XError as exc:
        if exc.status in (400,401,402,403,404,429):
            budget.settle(path,ticket,0)
        raise
    with engine._db(path) as db:
        estimate=cost(db,response)
        budget.settle_in(db,ticket,estimate)
    return response


def resources(path,token,endpoint,params,limit,owner_id,users=False,expanded=False):
    maximum=limit*(budget.USER_READ_MILLS if users else budget.POST_READ_MILLS+(budget.USER_READ_MILLS if expanded else 0))
    def cost(db,response):
        rows=response.get("data",[])
        authors=(response.get("includes") or {}).get("users",[])
        if not isinstance(rows,list) or not isinstance(authors,list) or len(rows)>limit or len(authors)>(limit if expanded else 0):
            raise ValueError("返回资源超过预留范围。")
        if any(not isinstance(r,dict) or not str(r.get("id","")).isascii() or not str(r.get("id","")).isdigit() for r in rows+authors):
            raise ValueError("返回的资源标识无效。")
        if not rows and response.get("errors"):
            raise ValueError("X 未返回可用资源。")
        return engagement.billable(db,owner_id,int(time.time()//86400),[] if users else rows,rows if users else authors,
                                   budget.POST_READ_MILLS,budget.USER_READ_MILLS)
    return paid(path,token,endpoint,params,maximum,cost)


def search(path,token,query,minutes,full,now,catcher,owner_id):
    end=int(now)-15
    limit=20 if full else 10
    params={"query":query,"start_time":engine._iso(end-minutes*60),"end_time":engine._iso(end),"max_results":limit,
            "tweet.fields":"author_id,created_at,public_metrics,note_tweet","sort_order":"recency" if catcher else "relevancy"}
    expanded=catcher and full
    if expanded:
        params.update(expansions="author_id",**{"user.fields":USER_FIELDS})
    result=resources(path,token,"/tweets/search/recent",params,limit,owner_id,expanded=expanded)
    posts=[]
    for r in result.get("data",[]):
        m=r.get("public_metrics") or {}
        likes,reposts,replies=[m.get(k) for k in ("like_count","retweet_count","reply_count")]
        age=max(1,(now-engine._ts(r["created_at"]))/60)
        total=sum((likes,reposts,replies)) if all(type(v) is int for v in (likes,reposts,replies)) else None
        posts.append(dict(id=r["id"],author=r["author_id"],created=r["created_at"],text=(r.get("note_tweet") or {}).get("text") or r.get("text",""),
                          likes=likes,reposts=reposts,replies=replies,total=total,rate=total/age if total is not None else None))
    posts.sort(key=lambda r: (r["rate" if catcher else "total"] or 0),reverse=True)
    warning=""
    if not catcher:
        qualifying=[r for r in posts if r["total"] is not None and r["total"]>=10]
        ranked=[r for r in posts if r["total"] is not None]
        if qualifying:
            posts=qualifying
        elif ranked:
            posts=ranked[:1]
            warning="近 30 分钟暂无互动 ≥ 10 的帖子，已展示当前最高互动样本。"
        elif posts:
            posts=posts[:1]
            warning="本次样本缺少完整互动数，展示一条原帖供查看。"
    with engine._db(path) as db:
        profiles={k:v for k,v in read(db,"profiles",{}).items() if now-v["at"]<7*86400}
    authors=(result.get("includes") or {}).get("users",[])
    if catcher and not full:
        missing=list(dict.fromkeys(r["author"] for r in posts if r["author"] not in profiles))[:4]
        if missing:
            try:
                authors=resources(path,token,"/users",{"ids":",".join(missing),"user.fields":USER_FIELDS},len(missing),owner_id,users=True).get("data",[])
            except (ValueError,OSError):
                warning="作者资料暂不可用，原帖与互动数据已保存。"
    for u in authors:
        profiles[u["id"]]=dict(name=u.get("name"),handle=u.get("username"),avatar=u.get("profile_image_url"),
                               followers=(u.get("public_metrics") or {}).get("followers_count"),at=now)
    with engine._db(path) as db:
        write(db,"profiles",profiles)
    for r in posts:
        r["profile"]=profiles.get(r["author"],{})
    return dict(at=now,minutes=minutes,full=full,query=query,posts=posts,warning=warning,received=len(result.get("data",[])))


def entities(value):
    if isinstance(value,str):
        return [value]
    if isinstance(value,list):
        return [s for v in value for s in entities(v)]
    if isinstance(value,dict):
        for key in ("name","label","text","keyword"):
            if isinstance(value.get(key),str):
                return [value[key]]
        return [s for v in value.values() for s in entities(v)]
    return []


def scan_terms(path, db, token, terms, now):
    end = int((now - 15) // 60) * 60
    summary = dict(total=len(terms), succeeded=[], failed=[], cached=[], empty=[], scanned_at=now,
                   complete=False, cost=0, pending_cost=0)
    tickets = []
    made_request = False
    for term in terms:
        key = "count:" + term
        counts = read(db, key) or {}
        if counts.get("at") == end:
            summary["cached"].append(term)
        else:
            if made_request:
                time.sleep(.3)
            made_request = True
            params = {"query": "(" + term + ")", "granularity": "minute",
                      "start_time": engine._iso(end - 25 * 3600), "end_time": engine._iso(end)}
            try:
                response = paid(path, token, "/tweets/counts/recent", params, COUNT_UNIT,
                                lambda *_: COUNT_UNIT, tickets=tickets)
                counts = volume(response, end)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                status = getattr(exc, "status", None)
                reason = str(exc) if isinstance(exc, (ValueError, OSError)) else "X 返回的时间桶格式无效。"
                if status is not None:
                    reason = "X 未返回有效计数。"
                if status == 429:
                    reason = "请求受限，请稍后重试。"
                summary["failed"].append(dict(term=term, status=status, reason=reason,
                                              detail=getattr(exc, "detail", "")))
                counts = None
            else:
                write(db, key, counts)
        if counts is not None:
            summary["succeeded"].append(term)
            if counts["latest"] == 0:
                summary["empty"].append(term)
        if tickets:
            placeholders = ",".join("?" for _ in tickets)
            settled, pending = db.execute(f"""SELECT
                sum(CASE WHEN settled=1 THEN mills ELSE 0 END),
                sum(CASE WHEN settled=0 THEN mills ELSE 0 END)
                FROM api_spending WHERE id IN ({placeholders})""", tickets).fetchone()
            summary.update(cost=settled/1000, pending_cost=pending/1000)
        summary["scanned_at"] = time.time()
        write(db, "scan", summary)
        db.commit()
    summary["complete"] = True
    write(db, "scan", summary)
    return summary


def run(owner, body):
    action=body.get("action")
    path=owner.db
    now=time.time()
    with owner._operation(),engine._db(path) as db:
        if action=="configure":
            configure(db,body)
            return {}
        cfg=config(db)
        tokens=owner._load()
        user_auth=owner._mode(tokens)=="private"
        token=owner.config.get("bearer")
        if user_auth and (action=="stories" or not token):
            token=owner._access(tokens)
        owner_id=str(owner.config.get("expected_user_id") or tokens.get("user_id") or "radar")
        if not token:
            raise ValueError("请先配置 X 应用或连接只读账号。")
        if action=="scan":
            if body.get("terms") != cfg["terms"]:
                raise ValueError("词组已更新，请查看最新预估后重新扫描。")
            return scan_terms(path,db,token,cfg["terms"],now)
        if action=="stories":
            key="stories"
            last=read(db,key,{})
            if last.get("retry_after",0)>now or now-last.get("at",0)<60:
                return {}
            params={"query":"AI OR technology OR OpenAI OR Anthropic","max_results":5,"max_age_hours":24,
                    "news.fields":"id,name,hook,summary,keywords,contexts,updated_at"}
            def cost(_db,resp):
                rows=resp.get("data",[])
                if not isinstance(rows,list) or len(rows)>5:
                    raise ValueError("新闻条数超出预期。")
                return len(rows)*NEWS_UNIT_ESTIMATE
            try:
                resp=paid(path,token,"/news/search",params,5*NEWS_UNIT_ESTIMATE,cost)
                for e in resp.get("errors",[]):
                    if not resp.get("data") and e.get("status") in (401,403,404):
                        raise account.XError(e["status"])
                if resp.get("errors") and not resp.get("data"):
                    raise ValueError("官方新闻暂未返回，请稍后手动重试。")
            except account.XError as exc:
                if exc.status not in (401,403,404):
                    raise
                write(db,key,dict(last,retry_after=(math.floor(now/86400)+1)*86400))
                return {}
            stories=[dict(title=r.get("name") or r.get("hook"),summary=r.get("summary"),updated=r.get("updated_at"),
                          tags=list(dict.fromkeys(entities(r.get("keywords"))+entities(r.get("contexts"))))[:10])
                     for r in resp.get("data",[]) if r.get("name") or r.get("hook")]
            write(db,key,dict(at=now,stories=stories))
            return {}
        if action not in ("origin","catch"):
            raise ValueError("未知的监控操作。")
        minutes=body.get("minutes",30)
        full=body.get("full",False)
        if type(minutes) is not int or minutes not in (30,120,360) or type(full) is not bool:
            raise ValueError("时间窗或条数模式无效。")
        if action=="origin":
            term=body.get("term")
            if term not in cfg["terms"]:
                raise ValueError("请选择已配置的词组。")
            minutes=30
            query="("+term+") -is:retweet -is:reply"
            key="origin:"+term
        else:
            query=source_query(cfg["sources"])
            if not query:
                raise ValueError("请先启用至少一个英文信源。")
            key="catch:"+str(minutes)
        last=read(db,key,{})
        if now-last.get("at",0)<60 and last.get("query")==query and last.get("full")==full:
            return {"result":last}
        batch=search(path,token,query,minutes,full,now,action=="catch",owner_id)
        write(db,key,batch)
        return {"result":batch}
