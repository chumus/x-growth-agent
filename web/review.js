"use strict";
globalThis.GrowthReview = (() => {
    const labels = {views:"累计曝光",net:"观测净增粉丝",posts:"发帖量", median:"中位曝光", viral:"过万率", profile:"千次主页点击", engagement:"互动率",
        bookmark:"收藏率", save_like:"收藏 / 点赞", share_like:"转发及引用 / 点赞", profile_eng:"主页点击 / 总互动"};
    const kpis=["posts","views","median","viral","profile","engagement","net"];
    const quality=["save_like","share_like","profile_eng"];
    const states={pending:"待重写",rewritten:"已重写",ignored:"忽略"};
    const data=()=>app.state?.review;
    const pct=v=>Number.isFinite(v)?percentFormat.format(v):"—";
    const fmt=(key,v)=>key==="profile"?number(v==null?null:v*1000):["posts","views","median","net"].includes(key)?number(v):pct(v);
    const delta=v=>Number.isFinite(v)?(v>0?"+":"")+pct(v):"—";
    const changeFmt=(k,v)=>k==="net"&&Number.isFinite(v)?(v>0?"+":"")+number(v)+" 人":delta(v);
    let selectedEnd="", entityOrder="posts";
    const ageLabel=h=>h<1?number(h*60)+" 分钟":number(h)+" 小时";
    const today=()=>new Intl.DateTimeFormat("sv-SE",{timeZone:"Asia/Shanghai"}).format(new Date());
    const cmd=(action,text,id="")=>'<button class="text-btn" type="button" data-review="'+action+'" data-id="'+safe(id)+'">'+safe(text)+'</button>';
    const original=(id,t)=>/^\d+$/.test(id)?'<a class="article-link" target="_blank" rel="noopener noreferrer" href="https://x.com/i/web/status/'+id+'">'+safe(t)+'</a>':safe(t);
    const box=(title,caption,body)=>'<section class="insight-section review-section"><h3>'+safe(title)+'</h3><p class="insight-caption">'+safe(caption)+'</p>'+body+'</section>';
    const grid=(headers,rows)=>'<div class="insight-table review-table"><table><thead><tr>'+headers.map(h=>'<th scope="col">'+safe(h)+'</th>').join("")+'</tr></thead><tbody>'+
        rows.map(row=>'<tr>'+row.map((v,j)=>j?'<td>'+safe(v)+'</td>':'<th scope="row">'+safe(v)+'</th>').join("")+'</tr>').join("")+'</tbody></table></div>';
    function periodGrid(p) {
        return grid(["指标","本期","前期","相对变化","有效天数（本 / 前）"],kpis.map(k=>[labels[k],fmt(k,p.current[k]),fmt(k,p.previous[k]),
            changeFmt(k,p.changes[k]),p.current.days[k]+" / "+p.previous.days[k]]));
    }
    function sidebar() {
        const p=data()?.periods;
        if(!p) return "";
        return '<div class="rate-note review-side"><b>与前 7 天相比</b><dl>'+
            kpis.map(k=>'<div><dt>'+labels[k]+'</dt><dd>'+fmt(k,p.current[k])+' <small>'+changeFmt(k,p.changes[k])+'</small></dd></div>').join("")+
            '</dl><small>前期发帖覆盖 '+p.previous.days.posts+'/7 天；缺少可比读数时留空。</small></div>';
    }
    function statusFor(id) { return data()?.queue?.[id]?.status || "pending"; }
    function noteSearch(id) {
        const annotation=data()?.annotations?.[id];
        return annotation ? (annotation.note+" "+annotation.tags).toLowerCase() : "";
    }
    function noteBlock(id) {
        const n=data()?.annotations?.[id];
        if(!data()?.meta?.[id]) return "";
        return '<div class="review-note">'+(n?.note?'<span>'+safe(n.note)+'</span> ':'')+(n?.tags?'<small>'+safe(n.tags)+'</small> ':'')+
            cmd("note",n?.note||n?.tags?"编辑短评":"记一笔",id)+'</div>';
    }
    function rowInfo(id) {
        const m=data()?.meta?.[id];
        if(!m) return "";
        const signal=m.signals.at(-1);
        const highlight=signal&&signal.status!=="历史样本不足"?'<span class="review-signal">'+ageLabel(signal.hour)+' · '+safe(signal.status)+'</span> ':"";
        return '<section class="review-detail"><h4>互动质量与同帖龄对照</h4>'+highlight+
            grid(["指标","分子 / 分母","同次有效比值"],quality.map(k=>[labels[k],m.pairs[k]?.map(number).join(" / ")||"—",fmt(k,m.ratios[k])]))+
            (m.signals.length?grid(["实测帖龄窗口","曝光","历史 P50 / P90","历史帖","表现"],m.signals.map(s=>[ageLabel(s.hour),number(s.views),number(s.p50)+" / "+number(s.p90),s.n,s.status])):'<small>暂无落入四个帖龄窗口的曝光读数。</small>')+
            (m.pattern.length?'<p>'+safe(m.pattern.join(" · "))+'</p>':'')+
            (signal?.status==="超过同期 P90"?'<p>可在评论区补一条原始出处、实测结果或后续进展。</p>':'')+'</section>';
    }
    function entitySection(d) {
        const rows=Object.entries(d.entities).sort((a,b)=>(b[1][entityOrder]??-1)-(a[1][entityOrder]??-1)||b[1].posts-a[1].posts);
        const sort='<label class="review-sort">排序 <select data-entity-order>'+["posts","median","viral","profile","bookmark"].map(k=>
            '<option value="'+k+'" '+(k===entityOrder?'selected':'')+'>'+labels[k]+'</option>').join("")+'</select></label>';
        const cell=(m,k)=>fmt(k,m[k])+" ("+m.coverage[k]+")";
        return box("话题与实体表现","按归档正文匹配产品、公司和赛道，可多选。过万指曝光严格大于 10,000。括号为有效帖数，率按每帖最近一次成对读数汇总。",
            sort+grid(["实体 / 赛道","主帖","中位曝光","过万率","千次主页点击","收藏率"],rows.map(([n,m])=>[n,m.posts,cell(m,"median"),cell(m,"viral"),cell(m,"profile"),cell(m,"bookmark")]))+
            '<details data-detail="quality-ratios"><summary>三个互动质量比值</summary>'+
            grid(["话题",...quality.map(k=>labels[k])],rows.map(([name,m])=>[name,...quality.map(k=>cell(m,k))]))+
            '<p>分母为零或缺少同次数据时留空。主页点击反映访问意愿；单帖实际新增关注可在短评里单独记录。</p></details>');
    }
    function oldVsNew(c) {
        if(!c) return "";
        const values=(v)=>v?number(v[0])+' → '+number(v[1])+'（差 '+number(v[1]-v[0])+'）':'—';
        return '<p class="review-result">'+(c.hour?ageLabel(c.hour)+'窗口 · 曝光 '+values(c.views)+' · 千次主页点击 '+values(c.profile)+
            ' · 实测帖龄 '+c.ages.map(n=>number(n)+'h').join(' / '):'暂缺共同帖龄窗口。最近曝光（帖龄不同）'+(c.latest||[]).map(s=>s?number(s.views)+' / '+number(s.age)+'h':'—').join(' → '))+
            '。帖级净增关注差 '+(c.follow_delta==null?'—（需两帖手工录入同帖龄的归因关注数）':number(c.follow_delta)+' 人（'+ageLabel(c.follow_hour)+'）')+'。</p>';
    }
    function workflow(d) {
        const index=new Map(d.index.map(p=>[p.id,p]));
        const line=(r,why="")=>{
            const q=d.queue[r.id], newer=index.get(q?.newer);
            return '<li><div>'+original(r.id,r.excerpt||r.text)+'<small>'+safe(why)+(q?' · '+states[q.status]:'')+'</small>'+
                (newer?'<small>重写帖 '+original(newer.id,newer.text)+'</small>':'')+oldVsNew(q?.compare)+'</div>'+cmd("rewrite","管理",r.id)+'</li>';
        };
        const entries=Object.values(d.queue).filter(q=>index.has(q.post));
        return box("重写工作台","检查已发 7–14 天的 "+d.pool+" 条主帖，使用「值得再写的帖子」相同的近 7 天成熟池、采样门槛和质量条件。优先展示待处理的前 5 条。",
            '<h4>优先重写 · '+d.priority.length+' / 5</h4>'+(d.priority.length?'<ol class="review-list">'+d.priority.map(r=>line(r,
                '曝光为成熟池中位的 '+pct(r.relative)+' · '+r.reasons.map(k=>labels[k]+' '+fmt(k,r.ratios[k])).join('、'))).join("")+'</ol>':'<p>当前没有满足条件的待重写旧帖。</p>')+
            '<details data-detail="rewrite-tracked"><summary>已登记的重写记录（'+entries.length+'）</summary><ul class="review-list">'+entries.map(q=>line(index.get(q.post))).join("")+'</ul></details>');
    }
    function analytics(d) {
        const p=d.periods;
        const bands=["30 分钟内","超过 30 分钟至不足 2 小时","至少 2 小时"];
        const patterns=Object.entries(d.meta).filter(([,m])=>m.pattern.length);
        return '<div class="review-board">'+box("本期与前期","相邻七天，按各期截止时已归档的观测计算。两期各有七天有效读数且前期值非零才显示环比。粉丝为观测区间净增，两期首末各一天内都留有读数才比较人数差。",periodGrid(p))+
            entitySection(d)+workflow(d)+box("同帖龄基准与起量模式","每帖每窗只取最接近目标帖龄的一次曝光。窗口依次为 ±7.5 分、15 分、30 分、2 小时。单帖只比较其发布前已测得的历史帖，至少 20 条才给信号。",
            grid(["帖龄","有效主帖","P50","P90"],d.age.map(a=>[ageLabel(a.hour),a.n,number(a.p50),number(a.p90)]))+
            '<details data-detail="takeoff-pattern"><summary>已观察到的起量模式（'+patterns.length+' 条）</summary><ul class="review-list">'+patterns.map(([id,m])=>'<li>'+original(id,d.index.find(p=>p.id===id)?.text||id)+'<small>'+safe(m.pattern.join("、"))+'</small></li>').join("")+
            '</ul><small>首小时高位需超过历史 P90；两小时后再加速需实测三段速度先降再升。流量来源需另外核实。</small></details>')+
            box("开头疲劳度","按正文前两行识别开场，比本期与前期中位曝光。两期各覆盖七天且每种开头各有四条有效帖才判断变化。题材与帖龄也会影响结果。",
            grid(["开头","有效帖（本 / 前）","本期中位","前期中位","变化"],d.hooks.map(h=>[h.label,h.current.coverage.median+' / '+h.previous.coverage.median,number(h.current.median),number(h.previous.median),delta(h.change)])))+
            box("热点响应速度","使用本地新闻原帖的发布时间，按共同原链、相同原文或你在短评里确认的信源关联。本地有 "+d.news.available+" 条新闻，本期匹配 "+d.news.matched.length+" 条主帖。",
            grid(["跟进间隔","匹配主帖","中位曝光"],d.news.bands.map((m,j)=>[bands[j],m.posts,number(m.median)]))+
            '<details data-detail="response-sources"><summary>核对关联信源</summary><ul class="review-list">'+d.news.matched.map(m=>'<li>'+original(m.id,'我的主帖')+' · '+original(m.source,'@'+m.handle)+' · '+number(m.minutes)+' 分钟 · '+(m.manual?'手工确认':'归档匹配')+'</li>').join("")+'</ul></details>')+'</div>';
    }
    function toolsBar() {
        return '<div class="review-tools">'+cmd("jump","话题与增长分析")+cmd("queue-jump","重写工作台")+'<label>周期截止 <input type="date" id="review-end" value="'+safe(selectedEnd||today())+'" max="'+today()+'"></label>'+cmd("report","生成七天纪要")+cmd("history","复盘档案")+'</div>';
    }
    document.addEventListener("change",e=>{
        if(e.target.id==="review-end") selectedEnd=e.target.value;
        if(e.target.matches("[data-entity-order]")){
            entityOrder=e.target.value;
            const parent=e.target.closest(".review-section"), opened=parent.querySelector("details")?.open;
            parent.outerHTML=entitySection(data());
            const select=document.querySelector("[data-entity-order]");select.closest(".review-section").querySelector("details").open=!!opened;
            select.focus({preventScroll:true});
        }
    });
    function suggestions() {
        const d=data(); if(!d?.suggestions) return "";
        const map=new Map(d.index.map(p=>[p.id,p.text]));
        return box("待确认的系列","优先按模型版本、其次按实体聚合。相邻主帖最多间隔三天，首尾最多七天。确认后才加入你的系列。",
            d.suggestions.length?'<ul class="review-list">'+d.suggestions.map(g=>'<li><details><summary>'+safe(g.name)+' · '+g.ids.length+' 条</summary><ul>'+g.ids.map(id=>'<li>'+original(id,map.get(id))+'</li>').join("")+
                '</ul></details>'+cmd("confirm","确认系列",g.name)+'</li>').join("")+'</ul>':'<p>目前没有待确认的相近主帖。</p>');
    }
    function curve(name,hour,posts) {
        const points=data()?.curves?.[name]?.[hour];
        if(!points?.length) return "";
        const ordered=[...posts].sort((a,b)=>a.created_at.localeCompare(b.created_at)||a.id.localeCompare(b.id));
        const max=Math.max(1,...points.filter(Number.isFinite));
        let line="",dots="",last=false;
        points.forEach((v,j)=>{
            if(!Number.isFinite(v)){last=false;return;}
            const x=6+288*j/Math.max(1,points.length-1), y=49-44*v/max;
            line+=(last?' L ':' M ')+x+' '+y; last=true;
            dots+='<circle cx="'+x+'" cy="'+y+'" r="2.5"><title>第 '+(j+1)+' 帖 · '+number(v)+' 曝光</title></circle>';
        });
        return '<div class="review-curve"><b>连发顺序与曝光 · '+hour+' 小时帖龄</b>'+
            (dots?'<svg viewBox="0 0 300 54" role="img" aria-label="按发帖顺序比较同帖龄曝光"><path d="'+line+'" fill="none" stroke="currentColor" stroke-width="1.5"/>'+dots+'</svg>':'<p>此窗口还没有实测点，可以切换帖龄。</p>')+
            '<div>'+points.map((v,j)=>original(ordered[j].id,'第 '+(j+1)+' 帖 '+number(v))).join(' · ')+'</div></div>';
    }
    function modal(title,body) {
        const dialog=document.createElement("dialog"); dialog.className="review-modal"; dialog.setAttribute("aria-label",title);
        dialog.innerHTML='<div class="review-dialog-head"><h2>'+safe(title)+'</h2><button type="button" class="btn" data-close>关闭</button></div>'+
            '<div class="review-dialog-body">'+body+'</div><p role="status" class="review-status"></p>';
        dialog.querySelector("[data-close]").onclick=()=>dialog.close();
        dialog.addEventListener("close",()=>dialog.remove(),{once:true});document.body.append(dialog);dialog.showModal();return dialog;
    }
    function onSave(dialog,submit) {
        const form=dialog.querySelector("form");
        form.onsubmit=async e=>{
            e.preventDefault();
            const save=form.querySelector('[type="submit"]'); if(save.disabled)return; save.disabled=true;
            try {await submit(new FormData(form));}
            catch(err){dialog.querySelector("[role=status]").textContent=err.message;}
            finally{save.disabled=false;}
        };
    }
    function options(rows,current) {
        return '<option value="">请选择</option>'+rows.map(p=>'<option value="'+safe(p.id)+'" '+(String(p.id)===String(current)?'selected':'')+'>'+safe(p.label)+'</option>').join("");
    }
    function editor(action,id,d) {
        const own=d.index.find(p=>p.id===id); if(!own) return;
        const n=d.annotations[id]||{},q=d.queue[id]||{};
        let fields;
        if(action==="note") {
            fields='<label>归因短评<textarea name="note" rows="1" wrap="off" maxlength="500" placeholder="写一句复盘笔记…">'+safe(n.note||"")+'</textarea></label>'+
                '<details class="note-options"><summary>标签、信源和关注记录</summary><label>标签<input name="tags" maxlength="120" value="'+safe(n.tags||"")+'" placeholder="如：配图好、原作者引用"></label>'+
                '<label>关联本地新闻（可选）<select name="news">'+options(d.news.sources.filter(p=>p.created<=own.created&&p.id!==id).map(p=>({id:p.id,label:stamp(p.created)+' '+p.text})),n.news)+'</select></label>'+
                '<details '+(n.follows!=null?'open':'')+'><summary>补录有逐帖来源的新增关注</summary><p>只填能归因到本帖的数据；可与关联新帖按相同记录帖龄比较。</p>'+
                '<label>新增关注人数<input type="number" name="follows" min="0" step="1" value="'+safe(n.follows??"")+'"></label>'+
                '<label>统计到发帖后几小时<input type="number" name="hours" min="1" max="8760" step="1" value="'+safe(n.follows_hours??"")+'"></label></details></details>';
        } else {
            fields='<label>状态<select name="state">'+Object.entries(states).map(([k,v])=>'<option value="'+k+'" '+((q.status||"pending")===k?'selected':'')+'>'+v+'</option>').join("")+'</select></label>'+
            '<label>关联重写后的新帖<select name="newer">'+options(d.index.filter(p=>p.created>own.created).map(p=>({id:p.id,label:stamp(p.created)+' '+p.text})),q.newer)+'</select></label>'+oldVsNew(q.compare);
        }
        const dialog=modal(action==="note"?"单帖复盘笔记":"重写跟踪",(action==='note'?'':'<p>'+safe(own.text)+'</p>')+'<form>'+fields+'<button class="btn primary" type="submit">保存到本地</button></form>');
        if(action==="note"){
            dialog.classList.add("quick-note");
            const entry=dialog.querySelector('[name="note"]');
            entry.focus();
            entry.addEventListener("keydown",e=>{
                if(e.key==="Enter" && !e.shiftKey && !e.isComposing){
                    e.preventDefault();
                    if(!entry.form.querySelector('[type="submit"]').disabled)entry.form.requestSubmit();
                }
            });
        }
        if(action==="rewrite"){
            const form=dialog.querySelector("form");
            const sync=()=>{form.newer.disabled=form.state.value!=="rewritten";form.newer.required=!form.newer.disabled;};
            form.state.onchange=sync;sync();
        }
        onSave(dialog,async f=>{
            const body=action==="note"?{action:"note",id,note:f.get("note"),tags:f.get("tags"),news:f.get("news")||null,
                follows:f.get("follows")?Number(f.get("follows")):null,follows_hours:f.get("hours")?Number(f.get("hours")):null}
                :{action:"queue",id,status:f.get("state"),newer:f.get("newer")};
            body.base = action==="note" ? (d.annotations[id]||null) : (d.queue[id]?{post:id,status:q.status,newer:q.newer}:null);
            await post("/api/own/review",body);dialog.close();await refresh();notice("已保存到本地归档");
        });
    }
    function reportSummary(r) {
        const ratioLine=quality.map(k=>labels[k]+" "+fmt(k,r.ratios[k])).join(" · ");
        return (r.topics.join(" / ")||"未识别实体")+" · "+r.hook+" · "+r.form+" · 曝光 "+number(r.views)+" · "+ratioLine;
    }
    function reportView(record,d) {
        const r=record.document;
        const examples=(rows,rewrite)=>rows.length?'<ol>'+rows.map(p=>'<li>'+original(p.id,p.excerpt.slice(0,55))+'<small>'+
            safe(rewrite?p.angle:(p.why+" · "+reportSummary(p)))+'</small></li>').join("")+'</ol>':'<p>本期有效样本不足。</p>';
        const dialog=modal("七天复盘纪要",'<article class="review-paper"><h3>'+safe(r.start)+' 至 '+safe(r.end)+'</h3><small>北京时间 · 归档于 '+stamp(record.generated)+'</small>'+
            periodGrid(r.periods)+'<h4>最该复制的样本</h4>'+examples(r.replicate,false)+'<p>重复出现的特征：'+safe(r.common.join("、")||"尚未形成共同特征")+'</p>'+
            '<h4>值得改写的遗珠</h4>'+examples(r.rewrite,true)+'<h4>下一周期的三项行动</h4><ol>'+r.strategies.map(s=>'<li>'+safe(s)+'</li>').join("")+'</ol></article>'+
            '<div class="review-export"><button type="button" class="btn" data-print>打印 / 存为 PDF</button>'+
            '<button type="button" class="btn" data-download>导出 Markdown</button></div>'+
            '<label>对比另一份已存纪要<select data-other>'+options(d.reports.filter(p=>p.id!==record.id).map(p=>({id:p.id,label:p.end_date+" 截止 · "+stamp(p.generated)})))+'</select></label><div data-diff></div>');
        dialog.querySelector("[data-print]").onclick=()=>window.print();
        dialog.querySelector("[data-download]").onclick=()=>{
            const lines=['# 七天复盘纪要 · '+r.start+' 至 '+r.end,'','生成于 '+stamp(record.generated),'','| 指标 | 本期 | 前期 | 环比 |','|---|---:|---:|---:|',
                ...kpis.map(k=>'| '+labels[k]+' | '+fmt(k,r.periods.current[k])+' | '+fmt(k,r.periods.previous[k])+' | '+changeFmt(k,r.periods.changes[k])+' |'),
                '','## 最该复制的样本',...r.replicate.map(p=>'- '+p.excerpt+' · '+p.why+' · '+reportSummary(p)+' https://x.com/i/web/status/'+p.id),
                '共性：'+(r.common.join("、")||"样本不足"),'','## 值得改写的遗珠',...r.rewrite.map(p=>'- '+p.excerpt+' · '+p.angle+' https://x.com/i/web/status/'+p.id),
                '','## 下周行动',...r.strategies.map((s,j)=>(j+1)+'. '+s)];
            const url=URL.createObjectURL(new Blob([lines.join('\n')],{type:"text/markdown;charset=utf-8"}));
            const a=document.createElement("a");a.href=url;a.download='账号复盘-'+r.end+'.md';a.click();setTimeout(()=>URL.revokeObjectURL(url),5000);
        };
        const select=dialog.querySelector("[data-other]");
        select.onchange=async()=>{
            const id=select.value,target=dialog.querySelector("[data-diff]");target.replaceChildren();if(!id)return;
            try{const other=await readReport(id);
                if(id===select.value) target.innerHTML=grid(["指标",other.document.end,r.end],kpis.map(k=>[labels[k],fmt(k,other.document.periods.current[k]),fmt(k,r.periods.current[k])]));
            }catch(e){if(id===select.value)target.textContent=e.message;}
        };
    }
    async function readReport(id){
        const res=await fetch("/api/own/report?id="+encodeURIComponent(id),{cache:"no-store"});
        const r=await res.json();if(!res.ok)throw Error(r.error||"无法读取本地纪要");return r;
    }
    async function handle(el) {
        const action=el.dataset.review,id=el.dataset.id,d=data();if(!d?.meta)return;
        if(action==="note"||action==="rewrite"){editor(action,id,d);return;}
        if(action==="jump"||action==="queue-jump"){
            const label=action==="jump"?"本期与前期":"重写工作台";
            [...document.querySelectorAll(".review-section h3")].find(h=>h.textContent===label)?.scrollIntoView({block:"start"});return;
        }
        if(action==="confirm"){
            const g=d.suggestions.find(s=>s.name===id);if(!g)return;
            el.disabled=true;
            try{await post("/api/own/review",{action:"confirm",name:g.name,ids:g.ids});await refresh();notice("系列已加入本地复盘");}
            finally{el.disabled=false;}
            return;
        }
        if(action==="report"){
            const input=document.getElementById("review-end"); if(!input?.value||!input.reportValidity())return;
            el.disabled=true;
            try{const record=await post("/api/own/report",{end:input.value});await refresh();reportView(record,data());}
            finally{el.disabled=false;}
        }
        if(action==="history"){
            const dialog=modal("本地复盘档案",d.reports.length?'<ul class="review-list">'+d.reports.map(r=>'<li><span>'+safe(r.end_date)+' 截止 · '+stamp(r.generated)+'</span><button class="btn" data-open="'+r.id+'">阅读与对比</button></li>').join("")+'</ul>':'<p>生成第一份七天纪要后会保存在这里。</p>');
            dialog.querySelectorAll("[data-open]").forEach(b=>b.onclick=async()=>{
                try{const record=await readReport(b.dataset.open);dialog.close();reportView(record,data());}
                catch(e){dialog.querySelector("[role=status]").textContent=e.message;}
            });
        }
    }
    return {sidebar,rowInfo,noteBlock,toolsBar,analytics,suggestions,curve,handle,cmd,statusFor,noteSearch};
})();
