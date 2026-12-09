"use strict";
const $ = (id) => document.getElementById(id);
const safe = (value) => String(value ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const format = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 2 });
const number = (value) => Number.isFinite(value) ? format.format(value) : "—";
const stamp = (value) => {
    if (!value)
        return "—";
    const date = new Date(typeof value === "number" ? value * 1000 : value);
    return isNaN(date) ? "—" : date.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
};
const usd = mills => new Intl.NumberFormat("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 3 }).format((mills || 0) / 1000);
const pages = {
    news: ["实时新闻监控", "比较关键词讨论量，查看源帖与 X 聚合故事。"],
    signals: ["潜在爆款识别", "发现英文源头账号刚发布、值得引用或回复的帖子。"],
    own: ["个人账号复盘", "最近七天由你发起的帖子，以及粉丝数的变化。"],
    engage: ["互动跟进", "查看回复和引用，选择值得亲自跟进的对话。"],
    peers: ["同领域博主分析", "按作者与内容类型，对比帖子发布约 24 小时后的表现。"]
};
const kinds = { official: ["官方", "green"], insider: ["待核实", "amber"], peer: ["同行", "blue"] };
const signalNames = { hot: ["异常增速", "amber"], normal: ["常规增速", "green"], warming: ["积累样本", ""] };
const ownKeys = { impressions: "曝光量", engagements: "总互动", profile_clicks: "从帖子进入主页", link_clicks: "链接点击" };
const switches = ["enabled", "own_enabled", "ai_auto", "notify"];
function validHours(value) {
    return /^\d+$/.test(value) && Number.isSafeInteger(Number(value)) && Number(value) > 0;
}
const rangeOptions = [12,24,48,72,168];
function savedHours() {
    try {
        const value = localStorage.getItem("growth.rangeHours");
        return value === "0" || validHours(value) ? Number(value) : 24;
    } catch { return 24; }
}
function needsArchive(hours) { return hours === 0 || hours >= 168; }
function postsInRange(posts,hours,observed) {
    if (!hours) return posts;
    const cutoff = observed - 15 - hours*3600;
    return posts.filter(p=>Date.parse(p.created_at)/1000 >= cutoff);
}
function rangeLabel(hours) {
    if (!hours) return "全部归档";
    return hours === 168 ? "近 7 天" : "近 "+hours+" 小时";
}
function rangeSelect() {
    const options = [...new Set([...rangeOptions,app.hours].filter(Boolean))].sort((a,b)=>a-b).concat(0);
    const svg = path => '<svg aria-hidden="true" width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="'+path+'"/></svg>';
    const rows = options.map(hours => {
        const selected = hours === app.hours;
        return '<button type="button" role="option" data-range-hours="'+hours+'" aria-selected="'+selected+'" tabindex="'+(selected?0:-1)+'">'+
            rangeLabel(hours)+(selected?svg("m3 8 3 3 7-7"):"")+'</button>';
    }).join("");
    return '<div class="range-picker"><button type="button" id="own-range" aria-label="发帖范围，'+rangeLabel(app.hours)+'" aria-haspopup="listbox" aria-controls="range-options" aria-expanded="false"'+(app.sampling?' disabled':'')+'>'+
        rangeLabel(app.hours)+svg("m4 6 4 4 4-4")+'</button>'+
        '<div id="range-panel" hidden><div id="range-options" role="listbox" aria-label="发帖范围">'+rows+'</div>'+
        '<form id="range-form"><label><input id="custom-hours" type="number" inputmode="numeric" min="1" step="1" max="9007199254740991" required aria-label="自定义小时数" value="'+(app.hours || 24)+'"> 小时</label>'+
        '<button type="submit">应用</button></form></div></div>';
}
function setHours(hours) {
    app.sampleConfirmation=null;
    app.hours=hours;
    try { localStorage.setItem("growth.rangeHours",String(hours)); } catch { /* Session-only filter. */ }
    app.sampleNote="";
    app.limit=12;
    if (needsArchive(hours) && !app.archivePosts) loadOwnArchive();
    render();
}
const app = { tab: "own", archivePosts: null, state: null, filter: "all", signal: "all", ownView: "latest", hours: savedHours(), sampleConfirmation: null, qualityOnly: false, sampling: false, samplingFollowers: false, sampleNote: "", limit: 12, seq: 0, fingerprint: "", loading: false };
let toastTimer, callbackNotice = "";
const token = document.querySelector('meta[name="local-token"]').content;
function button(action, title, cls = "btn", disabled = false, extras = "") {
    return '<button type="button" class="' + cls + '" data-action="' + action + '" ' + (disabled ? "disabled " : "") + extras + '>' + safe(title) + '</button>';
}
function badge(title, cls = "") { return '<span class="badge ' + cls + '">' + safe(title) + '</span>'; }
function kindBadge(kind) { return badge(...(kinds[kind] || ["信源", ""])); }
const impressionsIcon = '<svg aria-hidden="true" focusable="false" width="17" height="17" viewBox="0 0 24 24" fill="currentColor">'+
    '<rect x="2" y="12" width="3" height="8" rx="1.5"/><rect x="7.5" y="3" width="3" height="17" rx="1.5"/>'+
    '<rect x="13" y="14" width="3" height="6" rx="1.5"/><rect x="18.5" y="8" width="3" height="12" rx="1.5"/></svg>';
function xlink(row) {
    if (!/^\d+$/.test(String(row.id))) return "";
    return '<a class="article-link" target="_blank" rel="noopener noreferrer" href="https://x.com/i/web/status/'+row.id+'">查看原帖 ↗</a>';
}
function metric(label, value, hint = "") {
    return '<div class="metric"><span class="metric-label">' + safe(label) + '</span><strong class="metric-value">' + safe(value) + '</strong><small>' + String(hint).split(' · ').map(part => '<span>' + safe(part) + '</span>').join(' ') + '</small></div>';
}
function empty(title, explanation, action = "") {
    return '<div class="empty"><b>' + safe(title) + '</b><p>' + safe(explanation) + '</p>' + action + '</div>';
}
function head(title, right = "") { return '<div class="panel-head"><h2>' + safe(title) + '</h2>' + right + '</div>'; }
function choice(attr, key, title, active) {
    return '<button type="button" data-' + attr + '="' + safe(key) + '" aria-pressed="' + (active === key) + '">' + safe(title) + '</button>';
}
function panel(title, body) {
    return '<section class="panel">' + head(title) + '<div class="aside-body">' + body + '</div></section>';
}
function notice(message) { $("toast").textContent = message; $("toast").hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => $("toast").hidden = true, 5200); }
async function post(path, body = {}) {
    const res = await fetch(path, { method: "POST", headers: { "Content-Type": "application/json", "X-Local-Token": token }, body: JSON.stringify(body) });
    const data = await res.json();
    if (!res.ok)
        throw Error(data.error || "请求失败，请稍后重试。");
    return data;
}
function currentTab() {
    const hash = location.hash.slice(1).split("/")[0];
    return Object.hasOwn(pages, hash) ? hash : "own";
}
const ownViews = new Set(["latest","speed","impressions","insights","compare","series"]);
function selectOwnView(view) {
    if (!ownViews.has(view)) return;
    app.sampleConfirmation=null;
    app.ownView = view;
    const hash = view === "latest" ? "#own" : "#own/" + view;
    if (location.hash !== hash) history.replaceState(null, "", hash);
}
function switchTab() {
    app.sampleConfirmation=null;
    app.tab = currentTab();
    if (app.tab==="engage") GrowthEngage.route(location.hash);
    if (app.tab === "own") {
        const view = location.hash.split("/")[1];
        app.ownView = ownViews.has(view) ? view : "latest";
        if ((app.ownView === "compare" || needsArchive(app.hours)) && !app.archivePosts) loadOwnArchive();
    }
    app.limit = 12;
    app.fingerprint = "";
    for (const a of document.querySelectorAll("[data-tab]")) {
        if (a.dataset.tab === app.tab)
            a.setAttribute("aria-current", "page");
        else
            a.removeAttribute("aria-current");
    }
    const [title, subtitle] = pages[app.tab];
    $("title").textContent = title;
    $("subtitle").textContent = subtitle;
    document.title = title + " · X Growth Agent";
    refresh();
}
function currentSources() {
    return app.state.settings.sources || [];
}
function sourceRail() {
    const sources = currentSources();
    const rows = sources.slice(0, 8).map(s => '<div class="aside-row"><span class="avatar" aria-hidden="true">' + safe(s.handle.slice(0, 2).toUpperCase()) + '</span><div><strong>' + safe(s.name || s.handle) + '</strong><small>@' + safe(s.handle) + '</small></div></div>').join("");
    const more = sources.length > 8 ? '<p class="side-meta">另有 ' + number(sources.length - 8) + ' 个信源</p>' : "";
    const manage = button("settings", "编辑信源", "text-btn");
    return '<section class="panel">' + head("已配置信源", manage) + '<div class="aside-body">' + (rows || '<p class="subtle">尚未配置信源</p>') + more + '</div></section>';
}
function serviceRail() {
    const { collector: c, ai, budget: b } = app.state;
    return panel("采集状态", '<p class="subtle">' + safe(c.stream) + '</p><p class="subtle">' + safe(c.samples) + '</p><div class="side-meta">最近收录 <b>' + safe(stamp(c.last_post_at)) + '</b></div><div class="side-meta">本地 AI <b>' + safe(ai.status) + '</b></div><div class="side-meta">近 31 天本地估算（含预留） <b>' + usd(b.used_mills) + '</b></div>');
}
function newsRow(row) {
    const saved = app.state.briefs[row.id];
    const brief = saved?.evidence ? saved : null, ai = app.state.ai;
    const evidence = typeof brief?.evidence === "string" ? brief.evidence.trim() : "";
    const analyzed = brief ? [
        '<div class="brief"><strong>中文简报 · ', safe(brief.model), '</strong>',
        '<p>', safe(brief.summary), '</p>',
        '<p>可追问 · ', safe(brief.angle), '</p>',
        evidence ? '<p>原文依据 · <q>' + safe(evidence) + '</q></p>' : "",
        '</div>'
    ].join("") : "";
    const details = row.sources.length > 1 ? '<details class="sources-detail" data-detail="' + safe(row.id) + '"><summary>查看同一事件的 ' + number(row.sources.length) + ' 条原帖</summary>' + row.sources.map(item => '<div class="quoted"><div class="article-meta">' + kindBadge(item.kind) + '<b>@' + safe(item.handle) + '</b><time>' + stamp(item.created_at) + '</time></div><p>' + safe(item.text) + '</p>' + xlink(item) + '</div>').join("") + '</details>' : "";
    const label = ai.active === row.id ? "正在分析…" : (brief ? "重新生成简报" : "生成中文简报");
    return '<article class="news-card"><div class="article-meta">' + kindBadge(row.kind) + '<b>' + safe(row.name || row.handle) + '</b><span>@' + safe(row.handle) + '</span><time class="article-time">' + stamp(row.created_at) + '</time></div><p class="post-text">' + safe(row.text) + '</p>' + analyzed + '<div class="article-tools">' + xlink(row) + button("analyze", label, "text-btn", Boolean(ai.active) || !app.state.settings.enabled, 'data-id="' + safe(row.id) + '"') + '</div>' + details + '</article>';
}
function news() {
    const rows = app.state.data.news, selected = rows.filter(r => app.filter === "all" || r.kind === app.filter);
    const filters = [["all", "全部"], ["official", "官方"], ["insider", "待核实"], ["peer", "同行"]].map(([key, label]) => choice("filter", key, label, app.filter)).join("");
    const fallback = app.filter !== "all" ? empty("当前分类暂无情报", "其他分类的内容可在上方切换查看。") : empty("等待第一条情报", "此处展示已归档的公开信源。");
    return GrowthRadar.news()+'<details class="rad-archive" data-detail="archive-news"><summary>历史情报流</summary>'+'<div class="metrics">' + metric("已配置信源", number(currentSources().length), "个账号") + metric("已归并事件", number(rows.length), "当前情报列表") + metric("待核实事件", number(rows.filter(r => r.kind === "insider").length), "来自线索信源") + '</div><div class="columns"><section class="panel">' + head("情报流", '<span class="count">' + number(selected.length) + ' 个事件</span>') + '<div class="filter-row">' + filters + '</div>' + (selected.length ? selected.slice(0, app.limit).map(newsRow).join("") : fallback) + (selected.length > app.limit ? button("more", "显示更多", "btn load-more") : "") + '</section><aside class="rail-stack">' + sourceRail() + serviceRail() + '</aside></div>'+'</details>';
}
function signals() {
    const rows = app.state.data.signals, displayed = rows.filter(r => app.signal === "all" || r.state === app.signal);
    const filters = [["all", "全部"], ["hot", "异常增速"], ["warming", "积累样本"]].map(([k, v]) => choice("signal", k, v, app.signal)).join("");
    const entries = displayed.slice(0, app.limit).map(r => {
        const ratio = Number.isFinite(r.ratio) ? " · " + number(r.ratio) + "×" : "";
        return '<article class="signal-card"><div class="article-meta">' + badge(...(signalNames[r.state] || ["未知", ""])) + '<b>@' + safe(r.handle) + '</b><span>发布后 ' + number(r.stage) + ' 分钟</span><time class="article-time">' + stamp(r.observed_at) + '</time></div><p class="post-text">' + safe(r.text) + '</p><div class="signal-data"><span>当前 <b>' + number(r.rate) + '</b> 次/分</span><span>作者基线 <b>' + number(r.baseline) + '</b> 次/分' + safe(ratio) + '</span><span>历史样本 <b>' + number(r.baseline_n) + '</b></span></div><div class="article-tools">' + xlink(r) + '</div></article>';
    }).join("");
    return GrowthRadar.catcher()+'<details class="rad-archive" data-detail="archive-signals"><summary>历史增速记录</summary>'+'<div class="metrics">' + metric("异常增速", number(rows.filter(r => r.state === "hot").length), "近七天帖子") + metric("已观测帖子", number(rows.length), "近七天，最多列出 100 条") + metric("积累样本", number(rows.filter(r => r.state === "warming").length), "观测窗口或对照数据不足") + '</div><div class="columns"><section class="panel">' + head("增速记录") + '<div class="filter-row">' + filters + '</div>' + (entries || empty("暂无匹配的增速记录", "此处展示已归档的历史采样。")) + (displayed.length > app.limit ? button("more", "显示更多", "btn load-more") : "") + '</section><aside class="rail-stack">' + panel("如何读数", '<p class="subtle">增速取两次采样之间每分钟新增的转发和引用。作者基线取同一作者、同一观察窗口的历史中位数，至少需要 5 个可用样本。</p>') + serviceRail() + '</aside></div>'+'</details>';
}
function sampleReceipt(receipt) {
    if (!receipt) return "";
    const updated = stamp(receipt.at);
    const count = receipt.complete ? number(receipt.new+receipt.updated)+' 条' : '未完成';
    return '<p class="last-update" title="'+safe(updated)+'">上次更新 '+updated.slice(-5)+' · '+rangeLabel(receipt.hours)+' '+count+' · 约 '+usd(receipt.estimated_mills)+'</p>';
}
const percentFormat = new Intl.NumberFormat("zh-CN", {style: "percent", maximumFractionDigits: 2});
const openCardReviews = new Set();
function cardReviewAttrs(id) {
    return 'data-card-review="'+safe(id)+'" aria-controls="card-review-'+safe(id)+'" aria-expanded="'+openCardReviews.has(id)+'"';
}
function engagementRateDetail(post) {
    const rate = post.engagement_rate;
    const valid = Number.isFinite(rate?.ratio);
    const value = valid ? percentFormat.format(rate.ratio) : "—";
    const earlier = valid && rate.observed_at !== post.observed_at ? " · 早前采样" : "";
    const basis = valid
        ? number(rate.engagements) + " 次互动 ÷ " + number(rate.impressions) + " 次曝光 · " + stamp(rate.observed_at)
        : "需要同一次采样的总互动和大于零的曝光。";
    return '<p>互动率 <b>' + value + '</b>' + earlier + ' · ' + safe(basis) + '</p>';
}
function profileClickDetail(post) {
    const rate = post.profile_click_rate;
    const value = Number.isFinite(rate?.per_thousand) ? number(rate.per_thousand) : "—";
    const basis = rate ? number(rate.clicks) + " 次主页点击 ÷ " + number(rate.impressions) +
        " 次曝光 × 1,000 · " + stamp(rate.observed_at) : "需要同次采样的主页点击与非零曝光。";
    return '<p>千次主页点击 <b>' + value + '</b> · ' + safe(basis) + '</p>';
}

function intervalText(w) {
    const seconds = w.duration_seconds ?? (Date.parse(w.end)-Date.parse(w.start))/1000;
    return "间隔 " + number(seconds < 1 ? seconds : Math.round(seconds)) + " 秒";
}
function speedChange(trend) {
    const previous = trend.previous.rate, latest = trend.latest.rate;
    if (previous < 0 || latest < 0) return "读数回调";
    if (previous === 0) return latest > 0 ? "从零起量" : "持平";
    if (trend.direction === "flat") return "0%";
    const change = (latest - previous) / previous * 100;
    const magnitude = Math.round(Math.abs(change));
    if (magnitude === 0) return change > 0 ? "微增 <1%" : "微降 <1%";
    return (change > 0 ? "+" : "−") + number(magnitude) + "%";
}
function speedSegment(w) {
    return stamp(w.start) + " 至 " + stamp(w.end) + " · " + intervalText(w) + " · " +
        number(w.before) + " → " + number(w.after) + " 次曝光 · 平均 " + number(w.rate) + " 次/分";
}
function exposureTrend(post) {
    const trend = post.exposure_trend;
    if (!trend) {
        const w = post.exposure_window;
        return w ? '<p><strong class="speed-current">'+number(w.rate)+' 次/分</strong></p><p>'+speedSegment(w)+'</p>' : "";
    }
    const direction = {up:"加速",down:"放缓",flat:"持平"}[trend.direction];
    const correction = trend.previous.rate < 0 || trend.latest.rate < 0;
    return '<p class="speed '+(correction ? "correction" : trend.direction)+'"><span class="speed-history">最近两段' +
        safe(direction)+' · '+number(trend.previous.rate)+' → </span><strong class="speed-current">'+number(trend.latest.rate)+
        ' 次/分</strong> <span class="speed-change" title="按两段未取整的增速计算">'+safe(speedChange(trend))+'</span></p>'+
        '<p>前段 · '+speedSegment(trend.previous)+'</p><p>最近 · '+speedSegment(trend.latest)+'</p>';
}

let archiveRequest = null;
let archiveError = "";
async function loadOwnArchive() {
    if (archiveRequest) return archiveRequest;
    archiveError = "";
    archiveRequest = (async () => {
        try {
            const response = await fetch("/api/own/archive", {cache:"no-store"});
            if (!response.ok) throw Error("未能读取本地主帖归档");
            app.archivePosts = (await response.json()).posts;
        } catch (err) {
            archiveError = err.message || "未能读取本地主帖归档";
        } finally {
            archiveRequest = null;
            app.fingerprint = "";
            if (app.tab === "own") render(true);
        }
    })();
    return archiveRequest;
}
function archiveStatus() {
    return archiveError ? empty("本地归档未加载", archiveError, button("retry-archive", "重新读取"))
        : '<p class="empty">正在读取本地主帖归档…</p>';
}
function postParagraphs(text) {
    return text.split(/\n(?:[^\S\n]*\n)+/).map(part => '<span class="post-paragraph">'+safe(part)+'</span>').join("");
}
function ownText(r) {
    const text = String(r.text || "").replace(/\r\n?/g, "\n").trim();
    const chars = Array.from(text);
    const lines = text.split("\n");
    if (chars.length <= 175 && (lines.length <= 6 || lines.filter(l=>l.trim()).length <= 3))
        return '<p class="post-text">'+postParagraphs(text)+'</p>';
    const preview = Array.from(lines.slice(0,6).join("\n")).slice(0,175).join("").trimEnd();
    return '<details class="post-body" data-detail="body-'+safe(r.id)+'"><summary><span class="post-text body-preview">'+postParagraphs(preview+'…')+
        '</span><span class="body-more">展开正文</span><span class="body-less">收起正文</span></summary><p class="post-text">'+postParagraphs(text)+'</p></details>';
}
function coreMetrics(r, info, showReason) {
    const rate = r.engagement_rate;
    function item(symbol, label, value, at, suffix="", context="") {
        const observed = typeof at === "number" ? at * 1000 : Date.parse(at);
        const older = observed < Date.parse(r.observed_at);
        const sample = at ? (older ? "早前采样 · " : "采样时间 · ") + stamp(at) : "暂无采样时间";
        const hint = sample + (context ? " · "+context : "");
        return '<span class="post-metric" role="img" aria-label="'+safe(label+' '+value+'，'+hint)+'" title="'+safe(label+' · '+hint)+'">'+
            symbol+'<b>'+value+'</b>'+suffix+'</span>';
    }
    const multiple = info?.baseline != null ? number(info.baseline)+'×' : "";
    const ratio = multiple ? '<small class="median-multiple">('+multiple+')</small>' : "";
    const times = r.metric_observed_at || {};
    const rateText = Number.isFinite(rate?.ratio) ? percentFormat.format(rate.ratio) : "—";
    return '<div class="own-data">'+
        item(impressionsIcon,"曝光量",number(r.impressions),times.impressions,ratio,multiple && "相对本周中位曝光 "+multiple)+
        item("互动","总互动",number(r.engagements),times.engagements)+
        item("互动率","互动率",rateText,rate?.observed_at)+
        item("主页","主页点击",number(r.profile_clicks),times.profile_clicks)+
        (r.link_clicks>0 ? item("链接","链接点击",number(r.link_clicks),times.link_clicks) : "")+
        (showReason?'<span class="quality-reason" title="'+safe(info.reasons.map(GrowthInsights.reasonText).join(" · "))+'">值得再写</span>':'')+'</div>';
}
function ownRow(r, i, rank, maxSpeed) {
    const info = i?.per_post[r.id], user = app.state.account.username;
    const review = app.state.review?.meta;
    const note = app.state.review?.annotations?.[r.id]?.note;
    const showReason = info?.reasons.length && (!review || GrowthReview.statusFor(r.id)==="pending");
    let rankMark = "";
    if (rank) {
        let score = '<span>'+number(r.impressions)+' 次曝光</span>';
        if (app.ownView === "speed") {
            const length = maxSpeed ? 100 * Math.sqrt(Math.abs(r.exposure_window.rate) / maxSpeed) : 0;
            score = '<i class="rank-scale" title="条长按当前范围内增速绝对值的平方根缩放"><i style="width:'+length+'%"></i></i>';
        }
        rankMark = '<span class="rank-inline"><b class="rank-badge'+(rank===1?' first':'')+'">#'+rank+'</b>'+score+'</span>';
    }
    const speed = exposureTrend(r) || '<p>目前有 '+(info?.points.length ?? (r.impressions!=null?1:0))+' 次曝光读数，两次采样后可计算增速。</p>';
    return '<article class="own-card post-row"><img class="post-avatar" src="/owner-avatar.jpg" alt="" width="42" height="42"><div class="post-content"><div class="byline">'+rankMark+
        (user?'<b>@'+safe(user)+'</b>':'')+'<time>'+stamp(r.created_at)+'</time>'+GrowthInsights.trendMeta(info,r)+'</div>'+ownText(r)+
        coreMetrics(r,info,showReason)+'<div class="post-actions"><div class="post-actions-main"><button type="button" class="card-review-toggle" '+cardReviewAttrs(r.id)+'>复盘详情</button>'+
        (review?GrowthReview.cmd("note","记一笔",r.id):'')+GrowthCompare.trigger(r.id)+GrowthSeries.trigger(r.id,app.state.series,true)+
        (review?GrowthReview.cmd("rewrite","重写跟踪",r.id):'')+'</div>'+xlink(r)+'</div>'+
        (note?'<p class="saved-card-note" title="'+safe(note)+'">备注 · '+safe(note)+'</p>':'')+
        '<div class="card-review-panel" id="card-review-'+safe(r.id)+'"'+(openCardReviews.has(r.id)?'':' hidden')+'>'+
        (app.state.engage?GrowthEngage.depth(r,info):'')+
        '<section data-speed-section><h4>曝光增速</h4>'+speed+'</section>'+GrowthInsights.actions(info)+
        (review?GrowthReview.rowInfo(r.id):'')+'<section><h4>采样口径</h4>'+engagementRateDetail(r)+profileClickDetail(r)+
        '<p>链接点击 <b>'+number(r.link_clicks)+'</b> · '+stamp(r.metric_observed_at?.link_clicks)+'</p></section></div></div></article>';
}
function own() {
    const o=app.state.data.own, a=app.state.account, i=o.insights;
    const tabs='<div class="timeline-tabs">'+[["latest","主帖时间线"],["speed","曝光增速榜"],["impressions","曝光榜"],["insights","运营洞察"],["compare","选题对比"],["series","系列复盘"]]
        .map(([key,label])=>choice("own-view",key,label,app.ownView)).join("")+'</div>';
    if (app.ownView === "compare") return tabs+(app.archivePosts?GrowthCompare.render(app.archivePosts):archiveStatus());
    if (app.ownView === "series") return tabs+GrowthSeries.render(app.state.series)+(app.state.review?.meta?GrowthReview.suggestions():"");
    if (app.ownView === "insights") return tabs+(app.state.review?.meta?GrowthReview.toolsBar():"")+GrowthInsights.render(o)+(app.state.review?.meta?GrowthReview.analytics(app.state.review):"");
    const bySpeed=app.ownView==="speed", byImpressions=app.ownView==="impressions";
    const ranked=bySpeed || byImpressions;
    const waitingForArchive = needsArchive(app.hours) && !app.archivePosts;
    const scoped=postsInRange(needsArchive(app.hours) ? app.archivePosts||[] : o.posts,app.hours,app.state.observed);
    let rows=scoped;
    if (bySpeed) rows=scoped.filter(r=>r.exposure_window).sort((a,b)=>b.exposure_window.rate-a.exposure_window.rate);
    else if (byImpressions) rows=scoped.filter(r=>Number.isFinite(r.impressions)).sort((a,b)=>b.impressions-a.impressions || Date.parse(b.created_at)-Date.parse(a.created_at));
    else if (app.qualityOnly) rows=scoped.filter(r=>i?.per_post[r.id]?.reasons.length && (!app.state.review?.meta || GrowthReview.statusFor(r.id)==="pending"));
    const maxSpeed = bySpeed ? rows.reduce((max, row) => Math.max(max, Math.abs(row.exposure_window.rate)), 0) : 0;
    const selector='<div class="scope">'+rangeSelect()+
        button("export-range","导出 JSON","text-btn",waitingForArchive || !scoped.length)+
        (!ranked&&i?choice("quality","toggle","值得再写",app.qualityOnly?"toggle":""):"")+'</div>';
    const exposures=scoped.map(p=>p.impressions).filter(Number.isFinite).sort((a,b)=>a-b), n=exposures.length;
    const middle=n?(exposures[Math.floor((n-1)/2)]+exposures[Math.floor(n/2)])/2:null;
    const scopeNote='<p class="scope-note">'+number(scoped.length)+' 条归档主帖 · 累计曝光 '+number(n?exposures.reduce((a,b)=>a+b,0):null)+' · 中位 '+number(middle)+
        (n<scoped.length?' · '+n+' 条有曝光读数':'')+(bySpeed?' · 按最新两次采样的曝光/分排序':byImpressions?' · 按累计曝光从高到低':'')+'</p>';
    const pending=app.sampleConfirmation;
    const controls='<div class="fetch-row">'+button("sample-window",app.sampling?"正在获取…":"获取并更新","btn sample-btn",app.sampling||!!pending||!a.authorized,
        'title="按当前范围更新全部主帖，按 X 用量计费"')+'</div>';
    const confirmation=pending ? '<div class="sample-confirm" role="group" aria-label="确认范围更新"><span>'+
        rangeLabel(pending.hours)+'已归档 '+number(pending.estimated_count)+' 条主帖，'+
        (pending.hours?'新发现的主帖也会更新。':'将逐条更新曝光。')+'本次读取按 X 用量计费。</span>'+
        button("sample-confirm","确认更新","btn sample-btn")+button("sample-cancel","取消","text-btn")+'</div>' : "";
    const toolbar='<div class="timeline-controls"><div class="timeline-control-row">'+selector+(ranked?'':controls)+'</div>'+(ranked?'':confirmation)+
        '<div class="timeline-summary">'+(waitingForArchive?archiveStatus():scopeNote)+(ranked?'':sampleReceipt(a.last_sample_receipt))+'</div>'+
        (!ranked&&app.sampleNote?'<p class="sample-note" role="status">'+safe(app.sampleNote)+'</p>':'')+'</div>';
    const cards=Object.entries(ownKeys).map(([k,label])=>metric(label,number(o[k]),'覆盖 '+number(o.coverage[k])+' / '+number(o.post_count)+' 条'+
        (o.carried_coverage?.[k]?' · '+number(o.carried_coverage[k])+' 条早前快照':''))).join("");
    const rate=o.engagement_rate;
    const ratio=Number.isFinite(rate?.ratio)?percentFormat.format(rate.ratio):"—";
    const basis=rate?.post_count?number(rate.engagements)+' 次互动 ÷ '+number(rate.impressions)+' 次曝光':'缺少同次读数';
    const summary='<section class="panel weekly">'+head("近七天表现",'<span class="count">'+number(o.post_count)+' 条主帖</span>')+
        '<div class="weekly-grid">'+cards+metric("整体互动率",ratio,"同次采样覆盖 "+number(rate?.post_count??0)+" / "+number(o.post_count)+" 条")+'</div>'+
        '<details class="rate-note" data-detail="weekly-rate"><summary>为什么互动率的曝光分母会不同？</summary><p>'+basis+'。每帖取最近一次同时记录互动和曝光的读数。之后单独更新的曝光只计入上方曝光量。</p></details>'+
        (i?GrowthInsights.week(i):'')+(app.state.review?.meta?GrowthReview.sidebar():"")+'</section>';
    const mode={private:"已获只读授权",public:"仅读取公开数据",unavailable:"待连接账号"}[a.mode]||"待连接";
    const connection=panel("账号连接",'<div class="connection-line"><small>'+safe(mode)+'</small>'+button("authorize",a.authorized?"更新只读授权":"连接 X 账号","text-btn",!a.configured)+'</div>'+
        (a.message?'<p class="subtle">'+safe(a.message)+'</p>':'')+(app.state.engage?GrowthEngage.capability():'')+'<small>最近归档 '+stamp(Object.values(o.metric_newest_at||{}).filter(Boolean).sort().at(-1)||a.last_sync)+'</small>');
    const followers=panel("粉丝变化",'<strong class="metric-value">'+number(o.followers)+'</strong><p class="subtle">观测期净增 <b>'+number(o.net_followers)+
        '</b></p><div class="side-meta">'+stamp(o.follower_from)+' 至 '+stamp(o.follower_to)+'</div>'+button('sample-followers',app.samplingFollowers?'正在获取…':'手动更新粉丝数 · 约 '+usd(a.follower_read_mills),'text-btn',!a.authorized||app.samplingFollowers||app.sampling));
    const nothing=waitingForArchive ? "" : byImpressions?empty("当前范围暂无曝光读数","主帖有一次曝光读数即可进入榜单。"):bySpeed?empty("当前范围暂无可比增速","同一条帖子有两次曝光读数后即可进入榜单。"):
        app.qualityOnly?empty("当前范围没有入选帖子","可扩大时间范围或关闭「值得再写」。"):empty("当前范围暂无主帖","可切换时间范围查看已有归档。");
    return tabs+'<div class="columns own-layout"><section class="panel timeline">'+toolbar+
        (rows.length?rows.slice(0,app.limit).map((p,j)=>ownRow(p,i,ranked?j+1:0,maxSpeed)).join(""):nothing)+
        (rows.length>app.limit?button("more","显示更多","btn load-more"):"")+'</section><aside class="rail-stack">'+summary+followers+connection+'</aside></div>';
}
function peers() {
    const rows = app.state.data.peers, configured = currentSources().filter(v => v.kind === "peer");
    const total = rows.reduce((n, r) => n + r.posts, 0), mature = rows.reduce((n, r) => n + r.mature, 0);
    const actions = button("bootstrap", "补采 24 小时样本", "btn", !configured.length || !app.state.settings.enabled);
    const items = rows.map(r => '<tr><td><b>@' + safe(r.handle) + '</b></td><td>' + safe(r.category) + '</td><td class="num">' + number(r.mature) + ' / ' + number(r.posts) + '</td>' + ["impressions", "reposts", "quotes"].map(k => '<td class="num" title="指标覆盖 ' + number(r.coverage[k]) + ' 条">' + number(r[k]) + '</td>').join("") + '</tr>').join("");
    return '<div class="metrics">' + metric("同行信源", number(configured.length), "个账号") + metric("已收录帖子", number(total), "全部同行记录") + metric("成熟样本", number(mature), "已采到 24 小时窗口") + '</div><section class="panel">' + head("同帖龄表现", actions) + '<div class="inline-note">曝光、转发和引用显示中位数。样本列为已成熟 / 已收录。</div>' + (rows.length ? '<div class="tabular"><table><thead><tr><th>作者</th><th>内容类型</th><th>样本</th><th>曝光</th><th>转发</th><th>引用</th></tr></thead><tbody>' + items + '</tbody></table></div>' : empty("同行样本积累中", "监控列表中标记为「同行」的帖子，将在发布约 24 小时后进入比较。")) + '</section>' + '<p class="footnote secondary-panel">手动补采最多查询三位同行，只保留实测帖龄 24–26 小时的数据。</p>';
}
function render(background=false) {
    const s = app.state;
    if (!s)
        return;
    const c = s.collector, balance = s.account.official_balance;
    if (app.tab === "own") {
        const handle = s.account.username;
        $("subtitle").textContent = (handle ? "@" + handle + " · " : "") + "近七天 " + number(s.data.own.post_count) + " 条主帖";
    }
    $("section-name").textContent = "看板更新 " + new Date(s.observed * 1000).toLocaleTimeString("zh-CN", {
        timeZone: "Asia/Shanghai", hour12: false
    });
    const status = ({ running: c.mode === "poll" ? "轮询中" : "实时流在线", error: "采集需要处理", paused: "采集暂停", retrying: "等待重连", starting: "正在连接", stopped: "采集已停止", idle: "等待采集" }[c.state] || "待连接");
    $("status-pill").textContent = ["news","signals","engage"].includes(app.tab) ? "手动查询" : app.tab === "own"
        ? (s.settings.own_enabled ? "个人归档已开启" : "手动获取") : (!s.settings.enabled ? "已暂停 · 历史归档" : status);
    $("status-pill").className = "state-pill " + (c.state === "running" ? "on" : ["paused", "error", "retrying"].includes(c.state) ? "warn" : "");
    $("budget-panel").innerHTML = '<div class="budget-title">X 官方余额</div><div class="budget-values"><span>'+
        (balance ? usd(balance.mills) : '—')+'</span></div><small>'+
        (balance ? '查询于 '+safe(stamp(balance.at)) : '尚未取得官方余额')+'</small>';
    const note = [callbackNotice, ["error", "paused", "retrying"].includes(c.state) ? c.message : "", s.notification_error ? "桌面通知 · " + s.notification_error : ""].filter(Boolean).join("　");
    $("notice").textContent = note || "";
    $("notice").hidden = !note;
    const stampKey = JSON.stringify([app.tab, app.filter, app.signal, app.ownView, app.hours, app.sampleConfirmation, app.qualityOnly, app.samplingFollowers, app.sampling, app.sampleNote, app.limit, s.data, s.series, s.review, s.engage, s.radar, ["news","signals"].includes(app.tab) ? Math.floor(Date.now()/60000) : null, s.briefs, s.settings, c, s.ai, s.account, s.budget, s.notification_error]);
    if (stampKey === app.fingerprint || (background && ($("range-panel")?.hidden === false || document.querySelector(".rad-menu:not([hidden]), .rad-editor[open]") && ["news","signals"].includes(app.tab))))
        return;
    const opened = [...document.querySelectorAll("[data-detail][open]")].map(e => e.dataset.detail);
    $("view").innerHTML = ({ news, signals, own, peers, engage:GrowthEngage.render }[app.tab])();
    app.fingerprint = stampKey;
    document.querySelectorAll("[data-detail]").forEach(d => d.open = opened.includes(d.dataset.detail));
}
async function refresh() {
    const seq = ++app.seq;
    try {
        const params = new URLSearchParams();
        if (app.tab === "engage") params.set("engage","1");
        else if (app.tab !== "own") params.set("archive", "1");
        const reply = await fetch("/api/state?" + params, { cache: "no-store" });
        if (!reply.ok)
            throw Error();
        const next = await reply.json();
        if (seq !== app.seq)
            return;
        app.state = next;
        render(true);
    }
    catch (e) {
        if (seq === app.seq) {
            $("notice").textContent = "暂时无法连接本地服务，正在重试。";
            $("notice").hidden = false;
        }
    }
}
function sourceEditor(row = {}) {
    const block = document.createElement("div");
    block.className = "source-row";
    block.innerHTML = '<input aria-label="X 用户名" placeholder="@用户名" required maxlength="16" pattern="@?[A-Za-z0-9_]{1,15}"><input aria-label="显示名称" placeholder="显示名称" maxlength="64"><select aria-label="信源类型"><option value="official">官方</option><option value="insider">线索</option><option value="peer">同行</option></select><button type="button" data-action="remove-source" aria-label="移除此信源">×</button>';
    const [handle, name] = block.querySelectorAll("input");
    handle.value = row.handle || "";
    name.value = row.name || "";
    block.querySelector("select").value = row.kind || "peer";
    $("source-editor").append(block);
}
function settings() {
    if (!app.state)
        return;
    const cfg = app.state.settings, f = $("settings-form");
    for (const key of switches)
        f.elements[key].checked = !!cfg[key];
    f.elements.model.value = cfg.model || "";
    $("source-editor").replaceChildren();
    cfg.sources.forEach(sourceEditor);
    $("settings-error").textContent = "";
    $("settings").showModal();
}
$("settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.currentTarget, values = { model: f.elements.model.value.trim(), sources: [] };
    for (const key of switches)
        values[key] = f.elements[key].checked;
    for (const row of $("source-editor").children) {
        const [handle, name] = row.querySelectorAll("input");
        values.sources.push({ handle: handle.value.trim(), name: name.value.trim(), kind: row.querySelector("select").value });
    }
    if (!values.sources.length) {
        $("settings-error").textContent = "请至少保留一个信源。";
        return;
    }
    const saveButton = f.querySelector('[type="submit"]');
    saveButton.disabled = true;
    try {
        await post("/api/settings", values);
        $("settings").close();
        notice("已保存真实采集设置");
        await refresh();
    }
    catch (e) {
        $("settings-error").textContent = e.message;
    }
    finally {
        saveButton.disabled = false;
    }
});
$("close-settings").addEventListener("click", () => $("settings").close());
function openRange() {
    const trigger=$("own-range");
    if (trigger.disabled) return;
    trigger.setAttribute("aria-expanded","true");
    $("range-panel").hidden=false;
    const options=$("range-options");
    const selected=options.querySelector('[aria-selected="true"]');
    options.querySelector('[tabindex="0"]').tabIndex=-1;
    selected.tabIndex=0;
    selected.focus({preventScroll:true});
}
function closeRange(restoreFocus) {
    const panel=$("range-panel");
    if (!panel || panel.hidden) return;
    panel.hidden=true;
    $("own-range").setAttribute("aria-expanded","false");
    if (restoreFocus) $("own-range").focus({preventScroll:true});
}
function applyRange(hours) {
    closeRange(false);
    setHours(hours);
    $("own-range")?.focus({preventScroll:true});
}
document.addEventListener("pointerdown", e => {
    if (!e.target.closest(".range-picker")) closeRange(false);
});
document.addEventListener("focusin", e => {
    if (!e.target.closest(".range-picker")) closeRange(false);
});
document.addEventListener("keydown", e => {
    if (!e.target.closest(".range-picker") || !$("range-panel")) return;
    if (e.key === "Escape" && !$("range-panel").hidden) {
        e.preventDefault();
        closeRange(true);
        return;
    }
    if (e.target.id === "own-range" && ["ArrowDown","ArrowUp"].includes(e.key)) {
        e.preventDefault();
        openRange();
        return;
    }
    if (!e.target.hasAttribute("data-range-hours") || !["ArrowDown","ArrowUp","Home","End"].includes(e.key)) return;
    e.preventDefault();
    const options=Array.from($("range-options").children);
    let index=options.indexOf(e.target);
    if (e.key==="Home") index=0;
    else if (e.key==="End") index=options.length-1;
    else index=(index+(e.key==="ArrowUp"?-1:1)+options.length)%options.length;
    e.target.tabIndex=-1;
    options[index].tabIndex=0;
    options[index].focus();
});
document.addEventListener("submit", e => {
    if (e.target.id !== "range-form") return;
    e.preventDefault();
    const value=$("custom-hours").value;
    if (validHours(value)) applyRange(Number(value));
});
document.addEventListener("input", e => {
    if (app.ownView === "compare" && app.archivePosts && GrowthCompare.input(e.target, app.archivePosts)) return;

});
document.addEventListener("click", async (e) => {
    const el = e.target.closest("button");
    if (!el || el.disabled)
        return;
    if (el.dataset.radar) { await GrowthRadar.act(el); return; }
    if (el.dataset.engage) { await GrowthEngage.act(el); return; }
    if (el.id === "own-range") {
        if ($("range-panel").hidden) openRange(); else closeRange(true);
        return;
    }
    if (el.dataset.rangeHours !== undefined) {
        applyRange(Number(el.dataset.rangeHours));
        return;
    }
    if (el.dataset.cardReview !== undefined) {
        const id = el.dataset.cardReview, panel = document.getElementById(el.getAttribute("aria-controls"));
        if (!panel) return;
        const opening = panel.hidden;
        panel.hidden = !opening;
        if (opening) openCardReviews.add(id);
        else openCardReviews.delete(id);
        el.closest(".post-row").querySelectorAll("[data-card-review]").forEach(b=>b.setAttribute("aria-expanded",String(opening)));
        if (opening && el.classList.contains("trajectory")) panel.querySelector("[data-speed-section] h4").scrollIntoView({block:"nearest"});
        return;
    }
    if (el.dataset.review) {
        try { await GrowthReview.handle(el); } catch (err) { notice(err.message); }
        return;
    }
    if (el.dataset.compareStart) {
        GrowthCompare.start(el.dataset.compareStart);
        selectOwnView("compare");
        render();
        await loadOwnArchive();
        document.getElementById("growth-compare")?.scrollIntoView({block:"start"});
        return;
    }
    if (app.ownView === "compare" && app.archivePosts && GrowthCompare.click(el, app.archivePosts)) return;
    if (el.dataset.seriesAction) {
        await GrowthSeries.click(el, {post, refresh});
        return;
    }
    if (el.dataset.action === "retry-archive") { await loadOwnArchive(); return; }
    if (el.dataset.quality) {
        app.qualityOnly = !app.qualityOnly;
        app.limit = 12;
        render();
        return;
    }
    if (el.dataset.filter || el.dataset.signal || el.dataset.ownView) {
        if (el.dataset.ownView) {
            selectOwnView(el.dataset.ownView);
            if (app.ownView === "compare" || (needsArchive(app.hours) && app.ownView !== "series")) loadOwnArchive();
        }
        if (el.dataset.filter)
            app.filter = el.dataset.filter;
        if (el.dataset.signal)
            app.signal = el.dataset.signal;
        app.limit = 12;
        render();
        return;
    }
    const action = el.dataset.action;
    if (!action)
        return;
    if (action === "settings") {
        settings();
        return;
    }
    if (action === "close") {
        $("settings").close();
        return;
    }
    if (action === "add-source") {
        sourceEditor();
        $("source-editor").lastElementChild.querySelector("input").focus();
        return;
    }
    if (action === "remove-source") {
        el.closest(".source-row").remove();
        return;
    }
    if (action === "more") {
        app.limit += 12;
        render();
        return;
    }
    el.disabled = true;
    try {
        if (action === "export-range") {
            const hours=app.hours, observed=app.state.observed;
            const response=await fetch("/api/own/archive",{cache:"no-store"});
            if (!response.ok) throw Error("无法读取本地归档，请重试。");
            const posts=postsInRange((await response.json()).posts,hours,observed);
            const data={hours:hours || null,exported_at:new Date().toISOString(),posts};
            const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:"application/json"}));
            const link=document.createElement("a");
            link.href=url;
            link.download="账号复盘_"+(hours?"近"+hours+"小时":"全部归档")+".json";
            link.click();
            setTimeout(()=>URL.revokeObjectURL(url),5000);
            return;
        }
        if (action === "sample-followers") {
            app.samplingFollowers = true;
            render();
            try {
                const r = await post("/api/own/followers");
                notice("粉丝数 " + number(r.followers) + " · 本次估算 " + usd(r.estimated_mills));
            } finally {
                app.samplingFollowers = false;
                render();
            }
        }
        if (action === "analyze") {
            const res = await post("/api/analyze", { id: el.dataset.id });
            notice(res.started ? "正在本机生成中文简报" : "模型正在处理其他情报");
        }
        if (action === "sample-cancel") {
            app.sampleConfirmation=null;
            render();
            return;
        }
        if ((action === "sample-window" || action === "sample-confirm") && !app.sampling) {
            const hours=app.hours;
            const confirmed=action==="sample-confirm";
            if (confirmed && app.sampleConfirmation?.hours!==hours) return;
            app.sampleConfirmation=null;
            app.sampling = true;
            app.sampleNote = "";
            render();
            try {
                const r = await post("/api/own/sample", {hours, confirmed});
                if (r.confirmation_required) {
                    if (app.tab==="own" && app.ownView==="latest" && app.hours===hours) app.sampleConfirmation=r;
                    return;
                }
                app.archivePosts = null;
                if (app.ownView === "compare" || needsArchive(app.hours)) loadOwnArchive();
                app.sampleNote = rangeLabel(hours) + " · 新增 " + r.new + " 条 · 更新 " + r.updated + " 条已有帖曝光" +
                    (r.unavailable ? " · " + r.unavailable + " 条未取得最新曝光" : "") + " · 查至 " + stamp(r.through);
            } catch (err) {
                app.sampleNote = err.message || "采样未完成，请重试。";
            } finally {
                app.sampling = false;
                render();
            }
        }
        if (action === "bootstrap") {
            const res = await post("/api/peers/bootstrap");
            notice(res.message || "同行采样完成");
        }
        if (action === "authorize") {
            const to = new URL((await post("/api/authorize")).url);
            if (to.origin !== "https://x.com" || to.pathname !== "/i/oauth2/authorize")
                throw Error("授权地址校验失败。");
            location.assign(to.href);
            return;
        }
        await refresh();
    }
    catch (err) {
        notice(err.message);
        await refresh();
    }
    finally {
        el.disabled = false;
    }
});
window.addEventListener("hashchange", switchTab);
const incoming = new URL(location.href);
if (incoming.searchParams.has("demo")) {
    incoming.searchParams.delete("demo");
    history.replaceState(null, "", incoming.href);
}
if (incoming.searchParams.has("account")) {
    callbackNotice = incoming.searchParams.get("account") === "connected" ? "已连接 X 账号，可同步个人指标。" : (incoming.searchParams.get("message") || "授权未完成，可重新连接。");
    incoming.searchParams.delete("account");
    incoming.searchParams.delete("message");
    history.replaceState(null, "", incoming.href);
}
$("date").textContent = new Date().toLocaleDateString("zh-CN", { timeZone: "Asia/Shanghai", year: "numeric", month: "long", day: "numeric", weekday: "long" });
switchTab();
setInterval(() => { if (!document.hidden && (app.tab === "own" ? !["compare","series"].includes(app.ownView) : app.state?.settings.enabled))
    refresh(); }, 8000);
