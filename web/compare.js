"use strict";

globalThis.GrowthCompare = (() => {
    const state = {ids: [], query: "", mode: "topic", age: "closest", limit: 8};
    const cache = new WeakMap();
    const segmenter = typeof Intl.Segmenter === "function" ? new Intl.Segmenter("zh", {granularity: "word"}) : null;
    const stops = new Set("完蛋 完蛋了 完了 糟糕 麻了 离谱 牛逼 牛了 兄弟 好家伙 别急 刚刚 今天 昨天 现在 这次 这条 最近 他们 我们 你们 自己 这个 这件 那个 一个 还有 但是 已经 什么 可以 一下 东西 怎么 结果 居然 真的 感觉 看看 突发 炸裂 直接 卧槽 还是 不是 就是 又是 如果 到底 以后 对比 突然 个人 表示 宣布 据说 一直 测试 其中 方式 everyone the from with and this for was are com www".split(" "));
    const forms = [
        ["提问", /[?？]|为什么|能不能|到底该/],
        ["实测", /实测|亲测|我(?:自己|刚刚|刚|亲自)?(?:试了|测了|跑了|让.{1,16}(?:画|做|写|对话))/u],
        ["对比", /对比|对照|横评|比较|相比|同一道|\bversus\b|\bvs\b/i],
        ["操作步骤", /教程|操作步骤|第一步|怎么设置|如何配置|手把手/],
        ["发布动态", /发布|官宣|上线|公测|开放申请/],
        ["个人判断", /我认为|我觉得|我的判断|我的看法|我怀疑/]
    ];
    const nfmt = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 2});
    const when = new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", month:"2-digit", day:"2-digit", hour:"2-digit", minute:"2-digit", hour12:false});
    const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
    const numeric = v => Number.isFinite(v) ? nfmt.format(v) : "—";
    const date = v => Number.isFinite(Date.parse(v)) ? when.format(new Date(v)) : "—";
    const flat = text => String(text || "").replace(/\s+/g, " ").trim();
    function clip(text, length) {
        const s = flat(text);
        return s.length > length ? s.slice(0, length) + "…" : s;
    }
    function duration(ms) {
        const minutes = Math.round(ms / 60000);
        if (minutes < 1) return "不足 1 分钟";
        if (minutes < 60) return minutes + " 分钟";
        const hours = Math.floor(minutes / 60), rest = minutes % 60;
        return hours + " 小时" + (rest ? " " + rest + " 分" : "");
    }
    function features(raw) {
        const text = raw.replace(/完蛋了?|好家伙|我的天[哪啊]?|卧槽|我靠|绷不住了?/g, " ").replace(/https?:\/\/\S+/gi, " ").slice(0, 420);
        const words = new Map();
        function add(term) {
            const key = term.toLowerCase();
            if (key.length >= 2 && !stops.has(key) && !/^\d+(?:\.\d+)?$/.test(key)) words.set(key, term);
        }
        for (const word of text.match(/[A-Za-z][A-Za-z0-9]*(?:[.\-_][a-z0-9]+)*/gi) || []) add(word);
        for (const run of text.match(/[\p{Script=Han}]+/gu) || []) {
            if (segmenter) {
                for (const part of segmenter.segment(run)) if (part.isWordLike) add(part.segment);
            } else {
                for (let i = 0; i + 1 < run.length; i++) add(run.slice(i, i+2));
            }
        }
        return {words, forms: forms.filter(([, re]) => re.test(text)).map(([label]) => label)};
    }
    function archive(posts) {
        if (cache.has(posts)) return cache.get(posts);
        const byId = new Map(), counts = new Map();
        for (const post of posts) {
            const id = String(post.id);
            if (byId.has(id)) continue;
            const item = {id, post, time:Date.parse(post.created_at), search:String(post.text || "").toLowerCase(), ...features(String(post.text || ""))};
            byId.set(id, item);
            for (const key of item.words.keys()) counts.set(key, (counts.get(key) || 0) + 1);
        }
        const data = {byId, counts};
        cache.set(posts, data);
        return data;
    }
    function candidates(data, base) {
        const terms = flat(state.query).toLowerCase().split(" ").filter(Boolean);
        const rows = [];
        for (const other of data.byId.values()) {
            const note = globalThis.GrowthReview?.noteSearch(other.id) || "";
            if (state.ids.includes(other.id) || !terms.every(t => other.search.includes(t) || note.includes(t))) continue;
            let score = 0, reason = "";
            if (base) {
                const matches = [...base.words.keys()].filter(key => other.words.has(key)).sort((a,b) => data.counts.get(a) - data.counts.get(b));
                // Common words are weak evidence, especially in an account devoted to one subject.
                const distinctive = matches.filter(key => data.counts.get(key) <= Math.max(2, data.byId.size * 0.33));
                const topicScore = distinctive.slice(0,4).reduce((sum,key) => {
                    const specificity = Math.log(1 + data.byId.size / data.counts.get(key));
                    return sum + specificity * (/[a-z].*\d|\d.*[a-z]/i.test(key) ? 1.8 : 1);
                }, 0);
                if (state.mode === "topic") {
                    score = topicScore;
                    if (distinctive.length) reason = "都提到 " + distinctive.slice(0,3).map(key => base.words.get(key)).join("、");
                } else {
                    const shared = base.forms.filter(f => other.forms.includes(f));
                    score = shared.length ? shared.length / (1 + topicScore * 0.12) : 0;
                    if (shared.length) reason = "写法相近 · " + shared.join("、");
                }
                if (!score && !terms.length) continue;
                if (reason) reason += " · 相隔 " + duration(Math.abs(base.time - other.time));
            }
            if (!reason && terms.length) reason = (terms.every(t=>other.search.includes(t)) ? "正文匹配 " : "笔记或标签匹配 ") + terms.join("、");
            rows.push({other, score, reason});
        }
        return rows.sort((a,b) => b.score-a.score || b.other.time-a.other.time);
    }
    function measured(item) {
        return (item.post.samples || [])
            .map(s => ({...s, age: Date.parse(s.observed_at) - item.time}))
            .filter(s => Number.isFinite(s.age) && s.age >= 0 && Number.isFinite(s.impressions))
            .sort((a,b) => a.age - b.age);
    }
    function chooseSamples(items) {
        const lists = items.map(measured);
        const choices = lists.map(list => list[list.length - 1] || null);
        const present = lists.map((list, i) => list.length ? i : -1).filter(i => i >= 0);
        if (present.length < 2 || state.age === "latest") return choices;
        // Sweep ordered ages to find the smallest interval containing a sample for every measured post.
        const positions = present.map(() => 0);
        let gap = Infinity, bestCompleteness = -1, bestEnd = -1;
        while (true) {
            const pick = present.map((i,j) => lists[i][positions[j]]);
            const ages = pick.map(s => s.age), min = Math.min(...ages), max = Math.max(...ages), delta = max - min;
            const complete = pick.reduce((n,s) => n + Number(Number.isFinite(s.engagements)) + Number(Number.isFinite(s.profile_clicks)), 0);
            if (delta < gap || (delta === gap && (complete > bestCompleteness || (complete === bestCompleteness && max > bestEnd)))) {
                gap = delta; bestCompleteness = complete; bestEnd = max;
                present.forEach((i,j) => { choices[i] = pick[j]; });
            }
            const j = ages.indexOf(min);
            if (++positions[j] === lists[present[j]].length) break;
        }
        return choices;
    }
    function btn(action, label, extra = "", cls = "btn") {
        return '<button type="button" class="'+cls+'" data-compare-action="'+action+'" '+extra+'>'+esc(label)+'</button>';
    }
    function candidatesHTML(data, items) {
        const rows = candidates(data, items[0]);
        const locked = items.length >= 3;
        const rendered = rows.slice(0, state.limit).map(({other,reason}) => {
            const extra = 'data-post-id="'+esc(other.id)+'"'+(locked ? " disabled":"");
            const select = btn(items.length ? "add" : "base", items.length ? "加入对比" : "选为起点", extra);
            return '<li><div><small>'+date(other.post.created_at)+'</small><p>'+esc(clip(other.post.text,115))+'</p>'+
                (reason ? '<small class="gc-reason">'+esc(reason)+'</small>' : '')+'</div>'+select+'</li>';
        }).join("");
        const message = state.query.trim() ? "归档正文里没有匹配的帖子。" : "暂未匹配到候选，试试用产品名或关键词查找。";
        return '<div class="gc-result-count" role="status">'+rows.length+' 条候选'+(locked ? ' · 已选满 3 条，可先移除一条':'')+'</div>'+
            (rendered ? '<ul class="gc-results">'+rendered+'</ul>' : '<p class="gc-empty">'+message+'</p>')+
            (state.limit < rows.length ? btn("more","显示更多") : "");
    }
    function selectedHTML(items) {
        if (!items.length) return "";
        const picks = chooseSamples(items);
        const cards = items.map((item,i) => {
            const snap = picks[i], imp = snap?.impressions;
            let rate = imp > 0 && Number.isFinite(snap.engagements) ? numeric(snap.engagements / imp * 100) + "%" : "—";
            let clicks = imp > 0 && Number.isFinite(snap.profile_clicks) ? numeric(snap.profile_clicks / imp * 1000) : "—";
            const missing = [];
            if (rate === "—") missing.push("互动率");
            if (clicks === "—") missing.push("千次曝光主页点击");
            const absent = missing.length ? '<small>所选采样缺少计算'+missing.join("、")+'所需的同次读数。</small>' : "";
            const pair = item.post.engagement_rate;
            const profile = item.post.profile_click_rate;
            const notes = [];
            if (rate === "—" && Number.isFinite(pair?.ratio)) {
                const value = numeric(pair.ratio * 100) + "%";
                notes.push("时间线最近有效互动率 " + value + " · " + date(pair.observed_at));
                if (items.length === 1) rate = value + " · 早前采样";
            }
            if (clicks === "—" && Number.isFinite(profile?.per_thousand)) {
                const value = numeric(profile.per_thousand);
                notes.push("最近有效千次曝光主页点击 " + value + " · " + date(profile.observed_at));
                if (items.length === 1) clicks = value + " · 早前采样";
            }
            const earlier = notes.map(t => "<small>" + esc(t) + "</small>").join("");
            const itemTitle = items.length === 1 ? "起点帖" : (i === 0 ? "起点帖" : "对照帖 " + i);
            return '<article class="gc-card"><div class="gc-card-head"><b>'+itemTitle+'</b>'+
                btn(i === 0 ? "reset" : "remove", i === 0 ? "更换起点":"移除", 'data-post-id="'+esc(item.id)+'"', "text-btn")+
                '</div><time>'+date(item.post.created_at)+' 发布</time><p>'+esc(clip(item.post.text,230))+'</p>'+
                (/^\d+$/.test(item.id) ? '<a class="article-link" href="https://x.com/i/web/status/'+item.id+'" target="_blank" rel="noopener noreferrer">查看原帖 ↗</a>' : '')+
                '<dl><div><dt>曝光</dt><dd>'+numeric(imp)+'</dd></div><div><dt>互动率</dt><dd>'+rate+'</dd></div>'+
                '<div><dt>千次曝光主页点击</dt><dd>'+clicks+'</dd></div></dl>'+
                '<small>'+(snap ? '采样帖龄 '+duration(snap.age)+'<br>'+date(snap.observed_at)+' 采样' : '暂无曝光采样')+'</small>'+absent+earlier+(globalThis.GrowthReview?.noteBlock(item.id)||'')+'</article>';
        }).join("");
        const ages = picks.filter(Boolean).map(s=>s.age);
        const spread = ages.length > 1 ? '<small>采样帖龄相差 '+duration(Math.max(...ages)-Math.min(...ages))+'</small>' : "";
        const method = items.length > 1 ? '<div class="gc-method"><div class="segmented" aria-label="比较读数">'+
            btn("closest","最接近帖龄",'aria-pressed="'+(state.age==="closest")+'"',"")+
            btn("latest","最近采样",'aria-pressed="'+(state.age==="latest")+'"',"")+'</div>'+spread+'</div>' : "";
        return method+'<div class="gc-selected">'+cards+'</div>';
    }
    function chosen(data) { return state.ids.map(id=>data.byId.get(id)).filter(Boolean); }
    function content(posts) {
        const data = archive(posts), items = chosen(data);
        if (!data.byId.size) return '<p class="gc-empty">暂无可比较的归档主帖。</p>';
        const modes = items.length ? '<div class="segmented" aria-label="推荐候选依据">'+btn("topic","同题看写法",
            'aria-pressed="'+(state.mode==="topic")+'"',"")+btn("form","相近写法看选题",'aria-pressed="'+(state.mode==="form")+'"',"")+'</div>' : "";
        return selectedHTML(items)+'<div class="gc-candidates"><header><h3>'+(!items.length ? "选择一条起点帖" : "选择对照帖")+
            '</h3>'+modes+'</header><label class="gc-search">搜归档正文<input type="search" data-compare-search placeholder="产品名、事件、笔记或标签" value="'+esc(state.query)+'"></label><div data-compare-results>'+
            candidatesHTML(data,items)+'</div></div>';
    }
    function start(id) {
        state.ids = [String(id)]; state.query = ""; state.limit = 8; state.mode = "topic"; state.age = "closest";
    }
    function render(posts) { return '<section id="growth-compare" class="growth-compare" aria-label="选题对比">'+content(posts)+'</section>'; }
    function trigger(id) {return '<button type="button" class="text-btn" data-compare-start="'+esc(id)+'">找对照帖</button>';}
    function click(el, posts) {
        const action = el?.dataset?.compareAction;
        if (!action) return false;
        const id = el.dataset.postId;
        switch (action) {
        case "reset": state.ids = []; state.query=""; state.limit=8; break;
        case "base": start(id); break;
        case "remove": state.ids = state.ids.filter(k=>k!==id); break;
        case "add":
            if (state.ids.length < 3 && !state.ids.includes(id) && archive(posts).byId.has(id)) state.ids.push(id);
            break;
        case "more": state.limit += 12; break;
        case "topic": case "form": state.mode = action; state.limit = 8; break;
        case "closest": case "latest": state.age = action; break;
        default: return false;
        }
        const host = document.getElementById("growth-compare");
        if (host) {
            host.innerHTML = content(posts);
            const nextFocus = action === "add" ? '[data-compare-action="remove"]:last-of-type' :
                (["reset","base","remove","more"].includes(action) ? "[data-compare-search]" : '[data-compare-action="'+action+'"]');
            host.querySelector?.(nextFocus)?.focus({preventScroll:true});
            if (action === "base" || action === "add") host.scrollIntoView({block:"start"});
        }
        return true;
    }
    function input(el, posts) {
        if (el?.dataset?.compareSearch === undefined) return false;
        state.query = el.value; state.limit = 8;
        const host = document.querySelector("#growth-compare [data-compare-results]");
        if (host) { const data = archive(posts); host.innerHTML = candidatesHTML(data,chosen(data)); }
        return true;
    }
    return {render, trigger, start, click, input};
})();
