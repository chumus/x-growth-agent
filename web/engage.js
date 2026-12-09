"use strict";
const GrowthEngage = (() => {
    let tab="mentions", target="", busy=false;
    const messages=new Map();
    const state=()=>app.state.engage || {checks:{},items:[]};
    const check=(kind,id="")=>state().checks?.[kind+":"+id];
    const today=at=>Math.floor(at/86400)===Math.floor(Date.now()/86400000);
    const denied=(kind,id)=>[check(kind,"*"),check(kind,id)].some(c=>c?.status==="denied" && today(c.at));
    const muted=text=>'<p class="eng-hint">'+safe(text)+'</p>';
    const rate=(a,b)=>Number.isFinite(a)&&b>0?percentFormat.format(a/b):"—";
    const tool=(action,label,id="",primary=false,disabled=false)=>'<button type="button" data-engage="'+action+'" data-id="'+safe(id)+'" class="'+(primary?'eng-primary':'eng-link')+'"'+(busy||disabled?' disabled':'')+'>'+safe(label)+'</button>';
    const xurl=(id,label)=>/^\d+$/.test(id)?'<a class="eng-link" href="https://x.com/i/web/status/'+id+'" target="_blank" rel="noopener noreferrer">'+label+' ↗</a>':'';
    function route(hash) {
        const parts=hash.split("/");
        tab=parts[1]==="quotes"?"quotes":"mentions";
        target=tab==="quotes" && /^\d+$/.test(parts[2]||"")?parts[2]:"";
    }
    function capability() {
        const last=Object.entries(state().checks||{}).filter(([k])=>k.startsWith("analytics:")).sort((a,b)=>b[1].at-a[1].at)[0];
        const msg=!last?"单帖涨粉字段尚未检测":denied("analytics",last[0].slice("analytics:".length))?"当前授权暂未开放单帖涨粉字段，或该帖暂不可用":
            last[1].status==="ok"?"已取得单帖涨粉字段":"当前查询未返回完整单帖涨粉字段";
        return muted(msg);
    }
    function depth(p,info) {
        const report=check("analytics",p.id), data=report?.data;
        const status=messages.get("analytics:"+p.id);
        const blocked=denied("analytics",p.id);
        let html='<section><h4>单帖转化</h4>';
        if(data) html+='<p>钩子展开率 <b>'+rate(data.detail_expands,data.impressions)+'</b> · 单帖直接涨粉 <b>'+number(data.follows)+'</b></p>'+
            muted('详情展开 '+number(data.detail_expands)+' 次 ÷ 同期曝光 '+number(data.impressions)+' 次；涨粉为 X 归到本帖的新增关注。'+stamp(data.start)+' 至 '+stamp(data.end));
        else html+=muted('查询所选主帖的详情展开、同期曝光与直接关注数。');
        html+=tool("analytics","检测单帖深度指标",p.id,false,blocked)+muted(blocked?"当前授权暂未开放此帖深度指标，当日不重复探测。":status||'仅查此帖，按 1 条帖子读取约 $0.005 预估；同一 UTC 日复用结果。')+'</section>';
        const tags=p.depth?.tags||[];
        html+='<section><h4>算法识别标签</h4>'+(tags.length?'<div class="eng-tags">'+tags.map(t=>'<span>'+safe(t)+'</span>').join("")+'</div>'+muted("X 返回的领域和实体标注，用于复盘选题。"):
            muted(p.depth?"X 算法未识别出明确实体标签（建议正文点明核心产品/公司全称）":"暂无标签采样；下次手动更新此帖时一并读取。"))+'</section>';
        for(const [i,v] of (p.depth?.videos||[]).entries()) {
            const base=v.counts[0];
            html+='<section><h4>视频留存'+(p.depth.videos.length>1?' · 视频 '+(i+1):'')+'</h4>'+muted('各播放进度次数 ÷ 同次起播次数。'+(v.source==="organic_metrics"?"此组为自然流量。":"")+(v.at?'采样于 '+stamp(v.at):''))+
                (base>0?[25,50,75,100].map((q,j)=>'<div class="eng-funnel"><span>'+q+'%</span><i><i style="width:'+Math.min(100,100*(v.counts[j+1]||0)/base)+'%"></i></i><b>'+rate(v.counts[j+1],base)+'</b></div>').join(""):muted('暂缺有效起播分母。'))+'</section>';
        }
        if(p.continuation) html+='<section><h4>长串续帖留存</h4><p>主帖 '+number(p.impressions)+' → 第 2 条 '+number(p.continuation.views)+' · '+rate(p.continuation.views,p.impressions)+'</p>'+muted('取归档中最早直接回复主帖的本人续帖。两帖累计曝光之比，不代表同一批观众。')+'</section>';
        if((p.quote_count??info?.actions?.counts?.[3])>0) html+='<section><a class="eng-link" href="#engage/quotes/'+safe(p.id)+'">查看引用我的帖子 ↗</a></section>';
        return html;
    }
    function leaders(posts) {
        const rows=posts.map(p=>[p,check("analytics",p.id)?.data]).filter(([,d])=>Number.isFinite(d?.follows)).sort((a,b)=>b[1].follows-a[1].follows);
        return '<section class="insight-section"><h3>最涨粉的帖子 Top 5</h3>'+muted("按近 7 天主帖已检测的直接关注数排序；各帖截至上次手动检测。")+
            (rows.length?'<ol class="eng-leaders">'+rows.slice(0,5).map(([p,d])=>'<li>'+xurl(p.id,safe(p.text.slice(0,58)))+' <b>'+number(d.follows)+' 人</b></li>').join("")+'</ol>':muted("暂无可比较的实测值，可从主帖复盘详情手动检测。"))+'</section>';
    }
    const age=(item)=>item.published==null?Infinity:(Date.now()/1000-item.published)/3600;
    function score(item) {
        const hours=age(item);
        return (hours>=0 && hours<1?8:hours>=1 && hours<2?4:0)+(item.blue?2:0)+Math.log10(1+(item.followers||0));
    }
    function author(item) {
        const avatar=String(item.avatar||"").startsWith("https://pbs.twimg.com/")?'<img src="'+safe(item.avatar)+'" width="34" height="34" loading="lazy" referrerpolicy="no-referrer" alt="">':'<span class="eng-avatar" aria-hidden="true">'+safe((item.name||"人").slice(0,1))+'</span>';
        const minutes=Math.floor((Date.now()-Date.parse(item.created))/60000);
        const ago=Number.isFinite(minutes)&&minutes>=0?(minutes<60?minutes+' 分钟前':minutes<1440?Math.floor(minutes/60)+' 小时前':Math.floor(minutes/1440)+' 天前'):"";
        return '<header>'+avatar+'<div><b>'+safe(item.name||item.handle||"作者资料未返回")+'</b> <small>'+safe(item.handle?'@'+item.handle:'')+'</small><div class="eng-meta">'+number(item.followers)+' 粉丝'+(item.blue?' · 蓝 V':'')+' · <time title="'+safe(stamp(item.created))+'">'+ago+'</time></div></div></header>';
    }
    function article(item) {
        const mention=item.kind==="mentions";
        const hours=age(item);
        const windowLabel=hours>=0 && hours<1?"首小时 · ":hours>=1 && hours<2?"第二小时 · ":"";
        const context=item.original?windowLabel+(item.parent===item.root?"回复主帖":"参与主帖讨论")+' · '+item.original.slice(0,72):"普通提及 · 尚未关联归档主帖";
        return '<article class="eng-item'+(item.done?' handled':'')+'">'+author(item)+'<p>'+safe(item.text)+'</p>'+
            muted(mention?context:'引用帖曝光 '+number(item.views)+' · 点赞 '+number(item.likes))+
            '<footer>'+xurl(item.id,mention?"去 X 回复":"去他评论区接梗")+(mention?tool("handled",item.done?"撤销已处理":"标记已处理",item.id)+tool("topic",item.saved?"已存选题 · 取消":"转成下条选题",item.id):'')+'</footer></article>';
    }
    function mentions(items) {
        const sorted=items.filter(x=>x.kind==="mentions").sort((a,b)=>Number(Boolean(a.done))-Number(Boolean(b.done))||score(b)-score(a)||Date.parse(b.created)-Date.parse(a.created));
        const high=sorted.filter(x=>!x.done && age(x)>=0 && age(x)<1 && x.followers>=10000).length;
        const people=new Map(sorted.filter(x=>x.original && Number.isFinite(x.followers)).map(x=>[x.author,x.followers]));
        const mean=people.size?[...people.values()].reduce((a,b)=>a+b,0)/people.size:null;
        const cost=state().owned_verified?"约 $0.03":"按普通帖读约 $0.15";
        const blocked=denied("mentions","");
        return [tool("mentions","拉取最新提及","",true,blocked)+muted('最多 30 条，帖子'+cost+'；展开作者资料另按最多 $0.30 预估。重复资源以 X 实际扣费为准。')+
            muted(blocked?"当前授权暂未开放提及读取。":messages.get("mentions:")||(check("mentions")?'最近查询 '+stamp(check("mentions").at):''))+
            (sorted.map(article).join("")||muted("暂无已归档提及，手动拉取后会显示在这里。")),
            '<h2>回复优先级</h2><dl><dt>首小时待回高粉评论</dt><dd>'+high+'</dd><dt>评论对象平均粉丝量</dt><dd>'+number(mean==null?null:Math.round(mean))+'</dd></dl>'+
            muted('以主帖发布时间计，首小时加 8 分，第二小时加 4 分；蓝 V 加 2 分，再加 log₁₀(1 + 粉丝数)。高粉指至少 1 万粉丝。')+
            muted('均值按已关联评论的作者去重。优先级用于安排人工回复，不代表 X 承诺的推荐加权。')];
    }
    function quotes(items) {
        const own=app.state.data.own;
        const candidates=own.posts.filter(p=>(p.quote_count??own.insights?.per_post[p.id]?.actions?.counts?.[3])>0)
            .sort((a,b)=>Number(b.exposure_trend?.direction==="up")-Number(a.exposure_trend?.direction==="up")||(b.impressions||0)-(a.impressions||0));
        const rows=items.filter(x=>x.kind==="quotes");
        const focused=rows.filter(x=>!target||x.target===target).sort((a,b)=>(b.followers??-1)-(a.followers??-1));
        const authors=new Map();
        for(const r of rows) {
            const person=authors.get(r.author)||{name:r.name||r.handle||r.author,followers:r.followers,ids:new Set()};
            person.ids.add(r.id);authors.set(r.author,person);
        }
        const people=[...authors.values()].sort((a,b)=>b.ids.size-a.ids.size||(b.followers||0)-(a.followers||0));
        const query=p=>tool("quotes","查谁引用了我",p.id,false,denied("quotes",p.id));
        let source=candidates.map(p=>'<div class="eng-source"><div>'+xurl(p.id,safe(p.text.slice(0,66)))+'<small>曝光 '+number(p.impressions)+' · 引用 '+number(p.quote_count??own.insights?.per_post[p.id]?.actions?.counts?.[3])+'</small></div>'+query(p)+'</div>').join("");
        const selected=candidates.find(p=>p.id===target);
        if(target && !selected) source='<div class="eng-source">'+xurl(target,"所选归档主帖")+query({id:target})+'</div>'+source;
        return ['<h2>近 7 天有引用的主帖</h2>'+muted('加速中的主帖优先，其余按曝光排序。每次仅查询选中原帖，最多 20 条；含作者资料按最高约 $0.30 预估。')+
            (source||muted("当前归档尚无引用数大于零的主帖。"))+'<h2 class="eng-subhead">'+(target?'所选主帖的引用':'已归档引用')+'</h2>'+
            (target?'<a class="eng-link" href="#engage/quotes">查看全部已归档引用</a>':'')+
            muted(denied("quotes",target)?"当前授权暂未开放引用查询，或原帖暂不可用。":messages.get("quotes:"+target)||'')+
            (focused.map(article).join("")||muted("暂无已归档引用。查询只在点击按钮后执行。")),
            '<h2>推我出圈贵人榜</h2>'+muted("按归档中的不同引用帖计次，同次数按粉丝量排序。引用记录不能单独证明曝光增长来自该作者。")+
            (people.length?'<ol class="eng-leaders">'+people.map(p=>'<li>'+safe(p.name)+' · '+number(p.followers)+' 粉丝 · '+p.ids.size+' 次引用</li>').join("")+'</ol>':muted("查询引用后在这里汇总。"))];
    }
    function renderPage() {
        const parts=tab==="quotes"?quotes(state().items||[]):mentions(state().items||[]);
        return '<nav class="timeline-tabs eng-tabs" aria-label="互动跟进视图">'+[['mentions','高价值评论（黄金 1 小时）'],['quotes','爆款引用与贵人榜']].map(([k,t])=>'<a href="#engage/'+k+'" '+(k===tab?'aria-current="page"':'')+'>'+t+'</a>').join("")+'</nav>'+
            '<div class="columns eng-layout"><section class="eng-main">'+parts[0]+'</section><aside class="eng-side">'+parts[1]+'</aside></div>';
    }
    async function act(el) {
        if(busy) return;
        const action=el.dataset.engage,id=el.dataset.id;
        const body={action,id};
        if(action==="handled"||action==="topic") {
            const row=state().items.find(r=>r.kind==="mentions"&&r.id===id);
            if(!row) return;
            body.value=!(action==="handled"?row.done:row.saved);
        }
        if(action==="quotes") {
            target=id;
            history.replaceState(null,"","#engage/quotes/"+id);
        }
        busy=true;app.fingerprint="";render();
        try {
            const result=await post("/api/engage",body);
            messages.set(action+":"+id,result.message||"");
            if(action==="analytics") app.archivePosts=null;
            await refresh();
            if(action==="analytics"&&needsArchive(app.hours))await loadOwnArchive();
        } catch(e) {messages.set(action+":"+id,e.message);if(action==="handled"||action==="topic")notice(e.message);}
        finally {busy=false;app.fingerprint="";render();}
    }
    return {route,render:renderPage,act,depth,leaders,capability};
})();
