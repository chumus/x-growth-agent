const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const script = new vm.Script(fs.readFileSync(path.join(__dirname, "web/ui.js"), "utf8"));

function openDashboard(saved) {
    const events = new Map();
    const requests = [];
    const button = { addEventListener() {}, setAttribute() {}, focus() {}, content: "test-token" };
    const context = vm.createContext({
        document: {
            getElementById: () => button,
            querySelector: () => button,
            querySelectorAll: () => [],
            addEventListener: (name, listener) => events.set(name, listener),
        },
        window: { addEventListener() {} },
        location: new URL("http://127.0.0.1:8877/"),
        URL, URLSearchParams, setInterval() {},
        localStorage: {
            getItem: key => saved.get(key),
            setItem: (key, value) => saved.set(key, value),
            removeItem: key => saved.delete(key),
        },
        fetch: (url, options) => {
            requests.push({ url, method: options?.method || "GET" });
            return Promise.resolve({ ok: false });
        },
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname,"web/engage.js"),"utf8"),context);
    script.runInContext(context);
    return { context, events, button, requests };
}

test("update receipt shows the sampled range and the successful total", () => {
    const {context} = openDashboard(new Map());
    context.receipt = {at:"2026-12-06T06:25:00Z",hours:24,new:3,updated:17,complete:true,estimated_mills:100,requested_count:2};
    assert.match(vm.runInContext("sampleReceipt(receipt)",context),/近 24 小时 20 条 · 约 \$0.10/);
    context.receipt.hours=0;
    assert.match(vm.runInContext("sampleReceipt(receipt)",context),/全部归档 20 条/);
});

test("browsing preset, custom and all archived ranges sends no paid sampling request", async () => {
    const { context, events, requests } = openDashboard(new Map());
    vm.runInContext(`app.state = {
        observed: 1800000000, data: { own: { posts: [], coverage: {}, post_count: 0 } },
        settings: {}, collector: {}, budget: {}, account: { authorized: true }
    }`, context);
    for (const hours of ["12", "0", "37"]) {
        await events.get("click")({ target: { closest: () => ({ dataset:{rangeHours:hours} }) } });
    }
    assert.equal(vm.runInContext("app.hours", context), 37);
    assert.deepEqual(requests, [{ url: "/api/state?", method: "GET" }, {url:"/api/own/archive", method:"GET"}]);
});

test("engagement rate distinguishes missing data from zero and identifies older samples", () => {
    const { context } = openDashboard(new Map());
    function detail(ratio, date) {
        context.post = {id: "1", observed_at: "2026-12-04T07:00:00Z", engagement_rate: ratio == null ? null :
            {ratio, observed_at: date, engagements: ratio * 100, impressions: 100}};
        return vm.runInContext("engagementRateDetail(post)", context);
    }
    assert.match(detail(null), /互动率 <b>—/);
    assert.match(detail(0, "2026-12-04T07:00:00Z"), /互动率 <b>0%/);
    const older = detail(1.2, "2026-12-04T06:00:00Z");
    assert.match(older, /120%/);
    assert.match(older, /早前采样/);
    assert.match(older, /120 次互动 ÷ 100 次曝光/);
});

test("two measured intervals show their direction and underlying observations", () => {
    const { context } = openDashboard(new Map());
    const segment = {start:"2026-12-05T02:00:00Z", end:"2026-12-05T02:10:00Z", before:20, after:80, rate:6};
    context.post = {id:"20", exposure_trend:{direction:"up", previous:segment,
        latest:{...segment,start:segment.end,end:"2026-12-05T02:20:00Z",before:80,after:260,rate:18}}};
    const output = vm.runInContext("exposureTrend(post)",context);
    assert.match(output,/加速/);
    assert.match(output.replace(/<[^>]+>/g,""),/6 → 18 次\/分 \+200%/);
    assert.match(output,/80 → 260/);
    assert.equal(vm.runInContext("exposureTrend({})",context), "");
});

test("a long multiline post keeps its complete original text; short posts have no disclosure", () => {
    const { context } = openDashboard(new Map());
    context.row = { id:"19", text:"排片表\n\n周一\n周二\n周三\n周四\n周五\n\n回来对答案 <go>" };
    const html = vm.runInContext("ownText(row)", context);
    assert.match(html, /收起正文/);
    const paragraphs = fragment => Array.from(fragment.matchAll(/<span class="post-paragraph">([\s\S]*?)<\/span>/g), m => m[1]);
    const [preview, full] = html.split("</summary>");
    assert.deepEqual(paragraphs(preview), ["排片表", "周一\n周二\n周三\n周四…"]);
    assert.equal(paragraphs(full).join("\n\n"), context.row.text.replace("<go>", "&lt;go&gt;"));
    context.row.text = "两句就好。\r\n \t\r\n\r\n真的。";
    const short = vm.runInContext("ownText(row)", context);
    assert.doesNotMatch(short, /<details/);
    assert.deepEqual(paragraphs(short), ["两句就好。", "真的。"]);
});

test("card speed badge and interval change distinguish rising, slowing, flat and missing baselines", () => {
    const {context} = openDashboard(new Map());
    vm.runInContext(fs.readFileSync(path.join(__dirname,"web","insights.js"),"utf8"),context);
    function labels(previous, latest, direction) {
        const interval = {start:"2026-12-05T02:00:00Z",end:"2026-12-05T02:10:00Z",before:0,after:1};
        context.row = {id:"123",exposure_window:{rate:latest},exposure_trend:{direction,
            previous:{...interval,rate:previous},latest:{...interval,rate:latest}}};
        return vm.runInContext('[GrowthInsights.trendMeta({stage:"冷启动",points:[]},row),exposureTrend(row)]',context);
    }
    const [rising,detail] = labels(7.94,20.84,"up");
    assert.match(rising,/trajectory rising/);
    assert.match(rising,/↗ 20.84 次\/分/);
    assert.match(detail,/\+162%/);
    const [down,lower] = labels(6.02,3.01,"down");
    assert.doesNotMatch(down,/trajectory rising/);
    assert.match(down,/↘ 3.01 次\/分/);
    assert.match(lower,/−50%/);
    assert.match(labels(1,1,"flat")[0],/→ 1 次\/分/);
    assert.match(labels(0,3,"up")[1],/从零起量/);
    assert.doesNotMatch(labels(-1,3,"up")[0],/trajectory rising/);
    assert.match(labels(-1,3,"up")[1],/读数回调/);
    assert.match(vm.runInContext('GrowthInsights.trendMeta({stage:"仅一次读数",points:[]},{id:"1"})',context),/仅一次读数/);
    assert.match(vm.runInContext('GrowthInsights.trendMeta({stage:"首段增速",points:[]},{id:"1",exposure_window:{rate:2.5}})',context),/2.5 次\/分/);
});

test("timeline and leaderboard cards share one initially closed review with the same two controls", () => {
    const {context} = openDashboard(new Map());
    for (const file of ["insights","compare","series","review"]) {
        vm.runInContext(fs.readFileSync(path.join(__dirname,"web",file+".js"),"utf8"),context);
    }
    vm.runInContext(`app.state = {account:{username:"owner"},series:{memberships:{"42":["AI 编程"]}},review:{
        queue:{},annotations:{"42":{note:"<test>"}},meta:{"42":{signals:[],pattern:[],ratios:{},pairs:{}}}
    }}`,context);
    context.r = {id:"42",text:"简短主帖",created_at:"2026-12-05T07:00:00Z",observed_at:"2026-12-05T08:00:00Z",
        exposure_window:{rate:2,start:"2026-12-05T07:30:00Z",end:"2026-12-05T08:00:00Z",before:10,after:70},
        impressions:70,engagements:7,profile_clicks:0,link_clicks:null,
        metric_observed_at:{impressions:"2026-12-05T08:00:00Z",engagements:"2026-12-05T07:30:00Z"}};
    context.i = {per_post:{"42":{stage:"首段增速",points:[],baseline:0.2,reasons:[],actions:{counts:[1,0,0,null,1]}}}};
    for(const rank of [0,1]){
        const html=vm.runInContext("ownRow(r,i,"+rank+",2)",context);
        assert.equal((html.match(/aria-controls="card-review-42"/g)||[]).length,2);
        assert.match(html,/id="card-review-42" hidden/);
        const [folded,panel]=html.split('<div class="card-review-panel"');
        assert.doesNotMatch(folded,/<details|title="链接点击|千次主页点击/);
        assert.match(folded,/备注 · &lt;test&gt;/);
        const toolbar = folded.split('<div class="post-actions">')[1];
        assert.doesNotMatch(toolbar,/<svg/);
        for(const label of ["记一笔","找对照帖","加入系列","重写跟踪","查看原帖 ↗"])
            assert.ok(toolbar.includes(">"+label+"<"));
        assert.equal((folded.match(/width="17" height="17"/g)||[]).length,1);
        assert.doesNotMatch(folded,/sample-dot|> · </);
        assert.match(folded,/title="总互动 · 早前采样 · [^"]+"/);
        assert.match(folded,/title="曝光量 · 采样时间 · [^"]+相对本周中位曝光 0.2×"/);
        assert.doesNotMatch(panel,/<details/);
        assert.equal((panel.match(/<section\b/g)||[]).length,4);
        assert.match(panel,/50%/);
    }
    const info = context.i.per_post["42"];
    const render = () => vm.runInContext('coreMetrics(r,i.per_post["42"],false)',context);
    context.r.link_clicks=0;
    assert.doesNotMatch(render(),/链接点击/);
    context.r.link_clicks=3;
    info.actions = {counts:[7,2,3,1,0],at:Date.parse(context.r.observed_at)/1000};
    const full = render();
    assert.deepEqual(Array.from(full.matchAll(/aria-label="([^，"]+)，/g), m=>m[1]),
        ["曝光量 70","总互动 7","互动率 —","主页点击 0","链接点击 3"]);
    assert.equal((full.match(/<svg /g)||[]).length,1);
    assert.equal((full.match(/<rect /g)||[]).length,4);
    assert.doesNotMatch(full,/sample-dot/);
    assert.match(vm.runInContext("ownRow(r,i,0,2)",context),/互动构成（5\/5 项）/);
    info.actions=null;
    assert.equal(render(),full);
});

test("impressions leaderboard ranks the latest known totals within the publication window", () => {
    const {context} = openDashboard(new Map());
    for (const name of ["insights","compare","series"]) {
        vm.runInContext(fs.readFileSync(path.join(__dirname,"web",name+".js"),"utf8"),context);
    }
    const now = Date.UTC(2026,11,6,12)/1000;
    const posts = [[1,0,1],[2,90,10],[3,800,22],[4,null,8],[5,90,3],[6,1000,26]].map(
        ([id,impressions,age])=>({id:String(id),text:"主帖 "+id,impressions,created_at:new Date((now-age*3600)*1000).toISOString()}));
    context.fixture = {observed:now,account:{},series:{memberships:{}},data:{own:{posts,coverage:{}}}};
    vm.runInContext('app.state=fixture;app.archivePosts=fixture.data.own.posts;app.ownView="impressions"',context);
    function rankedIds(hours) {
        const html=vm.runInContext('app.hours='+hours+';own()',context);
        return Array.from(html.matchAll(/data-compare-start="(\d+)"/g),m=>m[1]);
    }
    assert.deepEqual(rankedIds(12),["5","2","1"]);
    assert.deepEqual(rankedIds(24),["3","5","2","1"]);
    assert.deepEqual(rankedIds(0),["6","3","5","2","1"]);
});

test("post review uses observed deep metrics and keeps missing quartiles distinct from zero", () => {
    const {context, requests} = openDashboard(new Map());
    const markup = vm.runInContext(`app.state={engage:{checks:{"analytics:123":{status:"ok",
        data:{follows:0,detail_expands:12,impressions:100}}}}};
        GrowthEngage.depth({id:"123",quote_count:1,impressions:100,continuation:{views:40},
            depth:{tags:["<topic>"],videos:[{counts:[100,75,null,10,0]}]}})`, context);
    assert.match(markup, /钩子展开率 <b>12%/);
    assert.match(markup, /单帖直接涨粉 <b>0/);
    assert.match(markup, /&lt;topic&gt;/);
    assert.match(markup, /第 2 条 40 · 40%/);
    assert.match(markup, /50%<\/span>.*?<b>—<\/b>/);
    assert.match(markup, /100%<\/span>.*?<b>0%<\/b>/);
    assert.match(markup, /#engage\/quotes\/123/);
    assert.ok(requests.every(r=>r.method==="GET" && r.url.startsWith("/api/state")));
});

test("workbench ranks actionable comments and deduplicates the quote leaderboard offline", () => {
    const {context,requests}=openDashboard(new Map());
    const mention={kind:"mentions",created:new Date().toISOString(),original:"原帖",root:"10",parent:"10"};
    const now=Date.now()/1000;
    context.items=[
        {...mention,id:"11",author:"3",name:"首小时作者",published:now-600,followers:12000},
        {...mention,id:"12",author:"4",name:"早前作者",published:now-86400,followers:50000},
        {...mention,id:"13",author:"5",name:"已处理作者",published:now-600,followers:70000,done:true},
        ...["20","21","21"].map(id=>({kind:"quotes",id,target:"10",author:"6",name:"引用者",followers:4000})),
    ];
    const mentions=vm.runInContext(`app.state={engage:{checks:{},items},data:{own:{posts:[]}}};
        GrowthEngage.route("#engage/mentions");GrowthEngage.render()`,context);
    assert.ok(mentions.indexOf("首小时作者")<mentions.indexOf("早前作者"));
    assert.ok(mentions.indexOf("早前作者")<mentions.indexOf("已处理作者"));
    assert.match(mentions,/首小时待回高粉评论<\/dt><dd>1/);
    const quotes=vm.runInContext('GrowthEngage.route("#engage/quotes");GrowthEngage.render()',context);
    assert.match(quotes,/引用者 · 4,000 粉丝 · 2 次引用/);
    assert.ok(requests.every(r=>r.method==="GET" && r.url.startsWith("/api/state")));
});
