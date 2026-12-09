const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

function dashboard() {
    const host = {innerHTML:"", scrollIntoView() {}};
    const context = vm.createContext({document:{getElementById:()=>host,querySelector:()=>host}});
    vm.runInContext(fs.readFileSync(path.join(__dirname,"web","compare.js"),"utf8"),context);
    return context.GrowthCompare;
}
const iso = h => new Date(Date.UTC(2026, 10, 28, h)).toISOString();
const post = (id,text,created,samples=[]) => ({id,text,created_at:iso(created),samples});
const sample = (hour, impressions, engagements, profile_clicks) => ({observed_at:iso(hour),impressions,engagements,profile_clicks});

test("reader chooses the source and comparisons, with transparent topical or writing cues", () => {
    const tool = dashboard();
    const posts = [
        post("1","我亲测了 MiniMax M4 画鹈鹕",0),
        post("2","MiniMax M4 更新记录",1),
        post("3","我亲测了 Claude 写网页的效果",2),
        post("4","X 账号数据整理",3)
    ];
    assert.match(tool.render(posts), /选择一条起点帖/);
    tool.start("1");
    assert.match(tool.render(posts), /都提到 (?:MiniMax、M4|M4、MiniMax)/);
    tool.click({dataset:{compareAction:"form"}},posts);
    assert.match(tool.render(posts), /写法相近 · 实测/);
    tool.input({dataset:{compareSearch:""}, value:"X 账号"},posts);
    assert.match(tool.render(posts),/正文匹配 x、账号/);
    tool.click({dataset:{compareAction:"add",postId:"4"}},posts);
    assert.match(tool.render(posts),/对照帖 1/);
});

test("comparison uses snapshots nearest in post age, computes paired metrics, supports latest and caps selection at 3", () => {
    const tool = dashboard();
    const posts = [
        post("11","<script>bad</script> MiniMax",0,[sample(1,200,20,2),sample(13,900,50,10)]),
        post("22","MiniMax 同题测试",5,[sample(6,100,35,3),sample(15,400,null,null)]),
        post("33","第三条",2,[sample(3,0,0,null)]),
        post("44","第四条",7)
    ];
    tool.start("11");
    tool.click({dataset:{compareAction:"add",postId:"22"}},posts);
    let html=tool.render(posts).split('<div class="gc-candidates">')[0];
    assert.match(html,/&lt;script&gt;bad/);
    assert.match(html,/互动率<\/dt><dd>10%/);
    assert.match(html,/互动率<\/dt><dd>35%/);
    assert.match(html,/千次曝光主页点击<\/dt><dd>30/);
    assert.match(html,/采样帖龄 1 小时/);
    tool.click({dataset:{compareAction:"latest"}},posts);
    html=tool.render(posts);
    assert.match(html,/曝光<\/dt><dd>900/);
    assert.match(html,/互动率<\/dt><dd>—/);
    tool.click({dataset:{compareAction:"add",postId:"33"}},posts);
    tool.click({dataset:{compareAction:"add",postId:"44"}},posts);
    assert.equal((tool.render(posts).match(/<article class="gc-card">/g)||[]).length,3);
    tool.click({dataset:{compareAction:"remove",postId:"22"}},posts);
    assert.equal((tool.render(posts).match(/<article class="gc-card">/g)||[]).length,2);
});

test("single post retains dated paired metrics and filler words do not select a topic", () => {
    const tool=dashboard();
    const first=post("1","完蛋了，Qwen",0,[sample(1,100,25,2),sample(2,300,null,null)]);
    first.engagement_rate={ratio:.25,observed_at:iso(1)};
    first.profile_click_rate={per_thousand:20,observed_at:iso(1)};
    const posts=[first,post("2","完蛋了，欧洲杯",1),post("3","Qwen 更新",2)];
    tool.start("1");
    const html=tool.render(posts);
    assert.match(html,/25% · 早前采样/);
    assert.match(html,/都提到 Qwen/);
    assert.doesNotMatch(html,/都提到 完蛋|欧洲杯/);
});
