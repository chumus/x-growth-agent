"use strict";
const GrowthRadar = (() => {
    let minutes=30, selected="", fullNews=false, fullCatch=false, pending="", editorKey="", original;
    const errors={};
    const windows=new Map([[30,"近 30 分钟"],[120,"近 2 小时"],[360,"近 6 小时"]]);
    const data=()=>app.state.radar || {};
    const cfg=()=>data().config || {terms:[],sources:[]};
    const result=key=>data().results?.[key];
    const note=text=>text?'<p class="rad-note">'+safe(text)+'</p>':'';
    const button=(action,label,style="",attrs="")=>'<button type="button" data-radar="'+action+'" class="'+style+'" '+attrs+'>'+safe(label)+'</button>';
    const paid=(action,label,disabled=false)=>button(action,pending===action?"读取中…":label,"rad-button",pending||disabled?"disabled":"");
    function spark(points) {
        if(!points?.length) return '<span class="rad-chart-empty" aria-hidden="true"></span>';
        const low=Math.min(...points),range=Math.max(1,Math.max(...points)-low);
        const coords=points.map((p,i)=>[2+i*100/(points.length-1),19-16*(p-low)/range]);
        let d="M"+coords[0].join(" ");
        for(let i=1;i<coords.length;i++){
            const [x,y]=coords[i], [prev,old]=coords[i-1], mid=(x+prev)/2;
            d+=" C"+mid+" "+old+" "+mid+" "+y+" "+x+" "+y;
        }
        return '<svg class="rad-spark" aria-hidden="true" viewBox="0 0 104 22"><path d="'+d+'" fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>';
    }
    function termCard(term, failed){
        const r=result("count:"+term);
        const hot=!failed && r?.ratio>=2.5;
        const ratio=failed?(r?"上次读数":"未取得读数"):r?.ratio!=null?(hot?"↗ ":"")+number(r.ratio)+"×"+(hot?" 异动":""):r?"基线为零":"待扫描";
        return '<button type="button" class="rad-term" data-radar="origin" aria-pressed="'+(term===selected)+'" data-term="'+safe(term)+'"'+(pending?' disabled':'')+
            ' title="'+safe('查看近 30 分钟高互动源帖 · 最多 '+(fullNews?'20 条，约 $0.10':'10 条，约 $0.05')+(r?' · 截至 '+stamp(r.at)+' · 此前小时均值 '+number(r.mean):''))+'">'+
            '<b>'+safe(term)+'</b><span><strong>'+number(r?.latest)+'</strong> 帖 / 小时</span>'+spark(r?.trend)+
            '<small class="rad-badge'+(hot?' hot':'')+'">'+safe(ratio)+'</small></button>';
    }
    function recentLinks(id,quoteLabel){
        if(!/^\d+$/.test(id))return "";
        const url="https://x.com/i/web/status/"+id;
        return '<footer><a href="'+url+'" target="_blank" rel="noopener noreferrer">查看原帖 ↗</a><a href="https://x.com/intent/tweet?url='+encodeURIComponent(url)+'" target="_blank" rel="noopener noreferrer">'+quoteLabel+' ↗</a>'+
            (quoteLabel==="去 Quote"?'<a href="https://x.com/intent/tweet?in_reply_to='+id+'" target="_blank" rel="noopener noreferrer">去抢评 ↗</a>':'')+'</footer>';
    }
    function postRow(r,at,catcher) {
        const p=r.profile||{}, name=p.name||p.handle||("作者 "+r.author);
        const age=Math.max(0,(Date.now()-Date.parse(r.created))/60000);
        const sampleAge=Math.max(1,(at-Date.parse(r.created)/1000)/60);
        const labels=[];
        if(catcher && age<=45 && r.rate>=3) labels.push("抢中文首发");
        if(catcher && age<=30 && p.followers>=100000 && r.replies>=3 && r.replies/sampleAge>=.5) labels.push("抢前排神评");
        const photo=String(p.avatar||"").startsWith("https://pbs.twimg.com/")?'<img alt="" loading="lazy" src="'+safe(p.avatar)+'">':
            '<span class="rad-avatar" aria-hidden="true">'+safe((p.name||p.handle||"X").slice(0,1))+'</span>';
        return '<article class="rad-post">'+photo+'<div><header><b>'+safe(name)+'</b> '+(p.handle?'<span>@'+safe(p.handle)+'</span> ':'')+
            (catcher?'<span>'+ (p.followers==null?'粉丝数未采样':number(p.followers)+' 粉丝')+'</span> ':'')+'<time title="'+safe(stamp(r.created))+'">'+number(Math.floor(age))+' 分钟前</time>'+
            (catcher?'<strong class="rad-badge">'+number(r.rate)+' 次/分</strong>':'')+'</header><p>'+safe(r.text)+'</p>'+
            '<div class="rad-post-metrics">赞 '+number(r.likes)+' · 转 '+number(r.reposts)+' · 评 '+number(r.replies)+
            labels.map(l=>'<span class="rad-badge hot">'+l+'</span>').join("")+'</div>'+recentLinks(r.id,catcher?"去 Quote":"去 Quote 抢首发")+'</div></article>';
    }
    function feed(r,catcher) {
        if(!r)return note(catcher?"点「抓取最新一手」，查看启用账号在所选时段发出的英文主帖。":"点上方词卡，查最近 30 分钟互动较高的原帖。");
        return note('采样于 '+stamp(r.at)+' · '+windows.get(r.minutes)+' · '+r.posts.length+' 条'+(r.warning?' · '+r.warning:''))+
            (r.posts.length?r.posts.map(row=>postRow(row,r.at,catcher)).join(""):note(catcher?"这段时间没有返回匹配的英文主帖。" : (r.received===0?"近 30 分钟未返回匹配的原帖。":"本次归档没有可展示的源帖。")));
    }
    const mode=(kind,full)=>'<label class="rad-mode"><input data-rad-mode="'+kind+'" type="checkbox"'+(full?' checked':'')+(pending?' disabled':'')+'> 读取 20 条</label>';
    function scanStatus(scan, terms) {
        if(!scan) {
            const counts=terms.map(t=>result("count:"+t)).filter(Boolean);
            return counts.length?note("已有读数 "+counts.length+"/"+terms.length+" 组 · 最近数据截至 "+stamp(Math.max(...counts.map(r=>r.at)))):"";
        }
        const completed=scan.succeeded.length+scan.failed.length;
        const label=scan.complete?"上次扫描":"最近扫描进度 "+completed+"/"+scan.total+" 组";
        return note(label+" "+stamp(scan.scanned_at)+" · 成功 "+scan.succeeded.length+"/"+scan.total+" 组"+
            (scan.cached.length?" · 缓存 "+scan.cached.length+" 组":"")+" · 估算 "+usd(scan.cost*1000)+
            (scan.pending_cost?" · 待核费用 "+usd(scan.pending_cost*1000):""));
    }
    function scanNotices(scan) {
        const groups=new Map();
        for(const failure of scan?.failed||[]){
            const reason=(failure.status?"HTTP "+failure.status+" · ":"")+failure.reason+(failure.detail?" "+failure.detail:"");
            if(!groups.has(reason))groups.set(reason,[]);
            groups.get(reason).push(failure.term);
        }
        const lines=[...groups].map(([reason,terms])=>terms.join("、")+"："+reason);
        if(scan?.empty.length)lines.push(scan.empty.join("、")+"：最近 1 小时计数为 0。");
        return lines.length?'<div class="rad-note rad-feedback" role="status">'+lines.map(line=>'<span>'+safe(line)+'</span>').join("")+'</div>':"";
    }
    function news(){
        const terms=[...cfg().terms].sort((a,b)=>(result("count:"+b)?.ratio??-1)-(result("count:"+a)?.ratio??-1));
        const scan=result("scan");
        const stories=result("stories"), denied=stories?.retry_after>Date.now()/1000;
        if(!terms.includes(selected)) {
            selected=terms.filter(t=>result("origin:"+t)).sort((a,b)=>result("origin:"+b).at-result("origin:"+a).at)[0]||"";
        }
        return '<div class="rad-page"><section class="rad-board"><div class="rad-heading"><h2>讨论量异动雷达</h2><div>'+
            button("terms","编辑词组","rad-text")+paid("scan","扫描 "+terms.length+" 组 · "+usd(5*terms.length),!terms.length)+'</div></div>'+
            note("最近 60 分钟发帖量 ÷ 此前 24 小时的小时均值。达到 2.5× 标记异动。")+
            '<div role="status">'+(pending==="scan"?note("正在逐组扫描…"):"")+scanStatus(scan,terms)+'</div>'+
            '<div class="rad-grid">'+terms.map(t=>termCard(t,scan?.failed.some(f=>f.term===t))).join("")+'</div>'+scanNotices(scan)+note(errors.scan)+
            '<div class="rad-foot">'+mode("origin",fullNews)+'<span>点词卡查源帖 · 近 30 分钟 · '+(fullNews?'最多 20 条 / $0.10':'最多 10 条 / $0.05')+' 预估</span></div></section>'+
            '<div class="rad-columns"><section id="rad-origin" aria-busy="'+(pending==="origin")+'"><div class="rad-heading"><h2>源头爆帖'+(selected?' · '+safe(selected):'')+'</h2></div>'+note(errors.origin)+(pending==="origin"?'<p class="rad-note" role="status">正在查找 '+safe(selected)+' 近 30 分钟的源帖…</p>':feed(selected?result("origin:"+selected):null,false))+'</section>'+
            '<aside class="rad-board"><div class="rad-heading"><h2>X 聚合新闻</h2>'+paid("stories","查近 24 小时",denied)+'</div>'+
            note(denied?'当前授权暂未开放新闻搜索，当日复用探测结果。':'AI 与科技 · 最多 5 则，暂估 $0.025。公开价目表未单列此接口。')+note(errors.stories)+
            (stories?.stories||[]).map(s=>'<article class="rad-story"><b>'+safe(s.title)+'</b><p>'+safe(s.summary||"")+'</p><small>'+safe(s.tags.join(" · "))+'</small><time>更新于 '+stamp(s.updated)+'</time></article>').join("")+
            (stories?.at&&!stories.stories?.length?note("本次没有返回相关故事。"):"")+'</aside></div></div>';
    }
    const arrow='<svg aria-hidden="true" width="14" height="14" viewBox="0 0 16 16"><path d="m4 6 4 4 4-4" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"/></svg>';
    function picker(){
        return '<div class="range-picker"><button type="button" id="rad-range" data-radar="range" aria-expanded="false" aria-haspopup="listbox" aria-controls="rad-options">'+windows.get(minutes)+arrow+'</button>'+
            '<div id="rad-options" hidden role="listbox" aria-label="抓取时间窗" class="rad-menu">'+[...windows].map(([v,label])=>'<button type="button" role="option" data-radar="window" data-val="'+v+'" aria-selected="'+(minutes===v)+'">'+label+(v===minutes?' <span>✓</span>':'')+'</button>').join("")+'</div></div>';
    }
    function catcher(){
        const sources=cfg().sources,enabled=sources.filter(s=>s.enabled);
        const groups=[...new Set(sources.map(s=>s.group))];
        return '<div class="rad-page rad-columns"><section><div class="rad-heading"><h2>英文一手捕手</h2></div><div class="rad-controls">'+picker()+mode("catch",fullCatch)+paid("catch","抓取最新一手",!enabled.length)+'</div>'+
            note(fullCatch?"最多 20 条帖子和 20 份作者资料，预估最高 $0.30。":"最多 10 条帖子，优先复用本地作者资料，另补最多 4 位作者。预估最高 $0.09。")+
            note(errors.catch)+feed(result("catch:"+minutes),true)+'</section><aside class="rad-board"><div class="rad-heading"><h2>英文信源池</h2>'+button("sources","编辑信源","rad-text")+'</div>'+
            '<p class="rad-source-count"><strong>'+enabled.length+'</strong> / '+sources.length+' 个已启用</p>'+
            groups.map(g=>'<div class="rad-group"><b>'+safe(g)+'</b><p>'+safe(sources.filter(s=>s.group===g&&s.enabled).map(s=>'@'+s.handle).join('　')||'该组已关闭')+'</p></div>').join("")+
            '<h3>跟进时机</h3>'+note("采样时的赞、转、评合计 ÷ 发布分钟数。45 分钟内达到 3 次/分，标记「抢中文首发」。")+
            note("10 万粉以上作者，发帖 30 分钟内有至少 3 条评论且平均每分钟达 0.5 条，标记「抢前排神评」。")+'</aside></div>';
    }
    function redraw(){app.fingerprint="";render();}
    function editRow(value){
        const source=editorKey==="sources";
        return '<div class="rad-edit-row">'+(source?'<input type="checkbox" aria-label="启用信源" '+(value.enabled?'checked':'')+'><input class="rad-value" aria-label="账号" placeholder="@账号" maxlength="16" value="'+safe(value.handle)+'"><input class="rad-group-name" aria-label="分组" placeholder="分组" maxlength="30" value="'+safe(value.group)+'">':
            '<input class="rad-value" aria-label="关键词组" placeholder="如 Anthropic OR Claude" maxlength="80" value="'+safe(value)+'">')+button("remove","移除","rad-text")+'</div>';
    }
    function openEditor(key){
        editorKey=key; original=cfg()[key];
        const dlg=document.createElement("dialog");dlg.className="rad-editor";dlg.setAttribute("aria-labelledby","rad-editor-heading");
        const groups=key==="sources"?[...new Set(original.map(r=>r.group))]:[];
        const switches=groups.map(g=>'<button type="button" data-radar="group" class="rad-text" data-group="'+safe(g)+'">'+safe(g)+' · 切换全组</button>').join("");
        dlg.innerHTML='<form><div class="rad-heading"><h2 id="rad-editor-heading">'+(key==="terms"?"编辑监测词组":"编辑英文信源")+'</h2>'+button("close","关闭","rad-text")+'</div>'+
            switches+'<div class="rad-edit-list">'+original.map(editRow).join("")+'</div>'+button("add","＋ 添加","rad-text")+'<div role="status" class="rad-note"></div><footer><button class="rad-button">保存</button></footer></form>';
        document.body.append(dlg);dlg.addEventListener("close",()=>dlg.remove(),{once:true});
        dlg.querySelector("form").onsubmit=async e=>{
            e.preventDefault();
            const rows=[...dlg.querySelectorAll(".rad-edit-row")].map(row=>key==="terms"?row.querySelector(".rad-value").value.trim():{
                handle:row.querySelector(".rad-value").value.trim(),group:row.querySelector(".rad-group-name").value.trim(),enabled:row.querySelector('[type="checkbox"]').checked});
            const submit=dlg.querySelector("footer button");submit.disabled=true;
            try {await post("/api/radar",{action:"configure",key,rows,previous:original});dlg.close();await refresh();}
            catch(err){dlg.querySelector('[role="status"]').textContent=err.message;submit.disabled=false;}
        };
        dlg.showModal();
    }
    function closeMenu(focus=false){
        const trigger=$("rad-range"), opts=$("rad-options");
        if(opts && !opts.hidden){opts.hidden=true;trigger.setAttribute("aria-expanded","false");if(focus)trigger.focus();}
    }
    async function act(el){
        const action=el.dataset.radar, dlg=el.closest("dialog");
        if(action==="terms"||action==="sources"){openEditor(action);return;}
        if(action==="group"){
            const group=[...dlg.querySelectorAll(".rad-edit-row")].filter(r=>r.querySelector(".rad-group-name").value===el.dataset.group);
            const checked=group.some(r=>!r.querySelector('[type="checkbox"]').checked);
            group.forEach(r=>r.querySelector('[type="checkbox"]').checked=checked);return;
        }
        if(action==="add"){dlg.querySelector(".rad-edit-list").insertAdjacentHTML("beforeend",editRow(editorKey==="terms"?"":{enabled:true,handle:"",group:"自定义"}));dlg.querySelector(".rad-edit-row:last-child .rad-value").focus();return;}
        if(action==="remove"){el.closest(".rad-edit-row").remove();return;}
        if(action==="close"){dlg.close();return;}
        if(action==="range"){
            const opts=$("rad-options");opts.hidden=!opts.hidden;el.setAttribute("aria-expanded",String(!opts.hidden));
            if(!opts.hidden)opts.querySelector('[aria-selected="true"]').focus();return;
        }
        if(action==="window"){minutes=Number(el.dataset.val);closeMenu();redraw();$("rad-range").focus();return;}
        if(pending)return;
        const body={action};
        if(action==="origin"){selected=el.dataset.term;Object.assign(body,{term:selected,full:fullNews});}
        if(action==="catch")Object.assign(body,{minutes,full:fullCatch});
        if(action==="scan")body.terms=cfg().terms;
        pending=action;errors[action]="";redraw();
        if(action==="origin")$("rad-origin")?.scrollIntoView({block:"nearest",behavior:window.matchMedia("(prefers-reduced-motion: reduce)").matches?"auto":"smooth"});
        try {
            const response=await post("/api/radar",body);
            const results=app.state.radar?.results;
            if(results && action==="scan" && Array.isArray(response.succeeded))results.scan=response;
            if(results && response.result)results[action==="origin"?"origin:"+body.term:"catch:"+body.minutes]=response.result;
            redraw();
        }
        catch(err){errors[action]=err.message;}
        finally {await refresh();pending="";redraw();}
    }
    document.addEventListener("click",e=>{if(!e.target.closest(".range-picker"))closeMenu();});
    document.addEventListener("change",e=>{
        if(!e.target.dataset.radMode)return;
        if(e.target.dataset.radMode==="catch")fullCatch=e.target.checked;else fullNews=e.target.checked;
        redraw();
    });
    document.addEventListener("keydown",e=>{
        if(e.key==="Escape"){closeMenu(true);return;}
        if(!["ArrowDown","ArrowUp","Home","End"].includes(e.key)||!e.target.closest("#rad-options,#rad-range"))return;
        e.preventDefault();
        const opts=$("rad-options");opts.hidden=false;$("rad-range").setAttribute("aria-expanded","true");
        const buttons=[...opts.querySelectorAll("button")],i=buttons.indexOf(e.target);
        const idx=e.key==="Home"?0:e.key==="End"?buttons.length-1:(i+(e.key==="ArrowDown"?1:-1)+buttons.length)%buttons.length;
        buttons[idx].focus();
    });
    return {news,catcher,act};
})();
