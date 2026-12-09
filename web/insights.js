"use strict";

// All views use the same local snapshot returned with account state.
const GrowthInsights = (() => {
    const pct = v => Number.isFinite(v) ? percentFormat.format(v) : "—";
    function section(title, note, body) {
        return '<section class="insight-section"><h3>'+safe(title)+'</h3><p class="insight-caption">'+safe(note)+'</p>'+body+'</section>';
    }
    function table(headers, rows, actionKeys = false) {
        return '<div class="insight-table"><table><thead><tr>'+headers.map(t=>'<th scope="col">'+safe(t)+'</th>').join("")+
            '</tr></thead><tbody>'+rows.map(([label,...values],index) => {
                const key = actionKeys ? '<i aria-hidden="true" class="action-key a'+index+'"></i>' : "";
                return '<tr><th scope="row">'+key+safe(label)+'</th>'+values.map(v=>'<td>'+safe(v)+'</td>').join("")+'</tr>';
            }).join("")+'</tbody></table></div>';
    }
    function spark(points, id) {
        if (points.length < 2) return "";
        const start = points[0][0], duration = points.at(-1)[0] - start;
        const values = points.map(point => point[1]);
        const min = Math.min(...values), range = Math.max(...values) - min;
        const coords = points.map(([time, value]) => ({
            x: 3 + 58 * (time - start) / (duration || 1),
            y: range ? 17 - 14 * (value - min) / range : 10
        }));
        const first = coords[0], last = coords.at(-1);
        let line = 'M ' + first.x + ' ' + first.y;
        for (let n = 1; n < coords.length; n++) {
            const a = coords[n-1], b = coords[n], cx = (a.x + b.x) / 2;
            // Horizontal tangents keep each segment inside the two measured values.
            line += ' C ' + cx + ' ' + a.y + ' ' + cx + ' ' + b.y + ' ' + b.x + ' ' + b.y;
        }
        const gradient = 'exposure-fill-' + String(id).replace(/[^a-zA-Z0-9_-]/g, '');
        const label = '曝光曲线，' + points.length + ' 次采样，从 ' + number(values[0]) + ' 到 ' + number(values.at(-1));
        return '<svg class="spark" viewBox="0 0 64 20" role="img" aria-label="' + safe(label) + '">' +
            '<defs><linearGradient id="' + gradient + '" x1="0" y1="0" x2="0" y2="1" gradientUnits="objectBoundingBox">' +
            '<stop stop-color="currentColor" stop-opacity=".12"/><stop offset="1" stop-color="currentColor" stop-opacity="0"/>' +
            '</linearGradient></defs><path fill="url(#' + gradient + ')" d="' + line + ' L ' + last.x + ' 20 L ' + first.x + ' 20 Z"/>' +
            '<path fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" d="' + line + '"/>' +
            '<circle cx="' + last.x + '" cy="' + last.y + '" r="2" fill="currentColor" stroke="white" stroke-width="1"/></svg>';
    }
    function trendMeta(info, post) {
        const rate = post.exposure_window?.rate;
        if (!info && !Number.isFinite(rate)) return "";
        const direction = post.exposure_trend?.direction;
        const correction = rate < 0 || post.exposure_trend?.previous.rate < 0;
        const rising = direction === "up" && !correction;
        const arrow = rising ? "↗ " : direction === "down" ? "↘ " : direction === "flat" ? "→ " : "";
        const value = Number.isFinite(rate) ? arrow + number(rate) + " 次/分" : info.stage;
        const caption = [info?.stage, "最近一段曝光采样"].filter(Boolean).join(" · ");
        const change = rising && post.exposure_trend.previous.rate > 0 ? ' <small>'+safe(speedChange(post.exposure_trend))+'</small>' : "";
        return '<button type="button" class="trajectory' + (rising ? ' rising' : '') + '" '+cardReviewAttrs(post.id)+
            ' aria-label="'+safe(value+'，复盘详情')+'" title="'+safe(caption)+'">'+
            spark(info?.points || [], post.id)+'<span class="trajectory-value">'+safe(value)+change+'</span></button>';
    }
    const actionNames = ["赞","回复","转发","引用","收藏"];
    function actionBar(shares) {
        const segments = shares.map((share,index) => {
            if (!(share > 0)) return "";
            return '<i class="a'+index+'" style="width:'+100*share+'%" title="'+actionNames[index]+' '+pct(share)+'"></i>';
        }).join("");
        return segments ? '<div class="action-bar" aria-hidden="true">'+segments+'</div>' : "";
    }
    function actions(info) {
        const a=info?.actions;
        if (!a) return '<section><h4>互动构成（0/5 项）</h4><p>互动明细待手动采样。</p></section>';
        const counts=a.counts, total=counts.reduce((sum,v)=>sum+(v??0),0);
        const shares=counts.map(v=>total && v!=null ? v/total : null);
        return '<section><h4>互动构成（'+counts.filter(v=>v!=null).length+'/5 项）</h4>'+actionBar(shares)+
            '<div class="action-legend">'+actionNames.map((name,j)=>'<span title="'+(a.impressions>0 && counts[j]!=null?
                number(1000*counts[j]/a.impressions)+' / 千次同次曝光':'缺少同次读数')+'"><i class="a'+j+'"></i>'+name+
                ' <b>'+number(counts[j])+'</b> <small>'+pct(shares[j])+'</small></span>').join("")+'</div><p>'+
            (a.source==="export"?"X 导出于 ":"采样于 ")+stamp(a.at)+'。占比按已知动作合计计算；缺项或分母为零时显示 —。</p></section>';
    }
    function reasonText(r) { return r.metric+' '+(r.metric==="千次曝光主页点击"?number(r.value):pct(r.value)); }
    function dayBars(days, compact = false) {
        const highest = Math.max(0, ...days.map(day => day.views ?? 0));
        const marks = days.map(day => {
            const height = highest > 0 ? 100 * (day.views ?? 0) / highest : 0;
            const peak = highest > 0 && day.views === highest ? " peak" : "";
            const label = day.date + " · " + number(day.posts) + " 帖 · 曝光 " + number(day.views) + " · 中位 " + number(day.median);
            return '<div class="day-slot chart-mark' + peak + '" tabindex="0" role="img" aria-label="' + safe(label) + '">' +
                '<span class="day-plot"><i style="height:' + height + '%"></i></span><small>' + safe(compact ? day.date.slice(-2) + '日' : day.date.slice(5)) + '</small></div>';
        }).join("");
        return '<div class="day-chart" role="group" aria-label="按发帖日统计累计曝光">' + marks + '</div>';
    }
    function week(i) {
        const roundedMedian = Number.isFinite(i.median) ? Math.round(i.median) : null;
        return '<div class="week-extra"><div><span>中位曝光</span><b title="原值 '+number(i.median)+'">'+number(roundedMedian)+'</b></div><div><span>前 10% 贡献</span><b>'+pct(i.top_share)+'</b></div></div>'+
            '<div class="week-chart"><small>近七日发帖趋势 · 累计曝光</small>'+dayBars(i.daily.days, true)+'</div>'+
            '<div class="week-link"><button type="button" data-own-view="insights">查看运营洞察 →</button></div>';
    }
    function daily(i) {
        const d=i.daily, bars=dayBars(d.days);
        const change=v=>Number.isFinite(v)?(v>0?"+":"")+pct(v):"—";
        return section("七天发帖趋势","按北京时间发帖日归组。柱高为这些帖截至采样时的累计曝光，深色标出最高日。今天只计已归档部分。",bars+
            table(["发帖日","主帖","累计曝光","中位曝光"],d.days.map(x=>[x.date.slice(5),number(x.posts),number(x.views),number(x.median)]))+
            '<p class="insight-caption">较前七个自然日 · 帖数 '+change(d.changes.posts)+' · 曝光 '+change(d.changes.views)+' · 中位曝光 '+change(d.changes.median)+
            '。前期有读数 '+d.covered[0]+'/7 天，本期 '+d.covered[1]+'/7 天；任一天缺少读数时暂缓环比。各帖累计时间不同。</p>');
    }
    function distribution(i) {
        const labels=["不足 1,000","1,000–2,999","3,000–9,999","至少 10,000"];
        const bars = i.bins.map((count, j) => {
            const share = i.n ? count / i.n : null;
            return '<div class="dist-row"><span>' + labels[j] + '</span><i><b style="width:' + (100 * (share ?? 0)) +
                '%"></b></i><strong>' + number(count) + ' 条</strong><small>' + pct(share) + '</small></div>';
        }).join("");
        return section("曝光分布","最近 168 小时发布且有曝光读数的 "+i.n+" 条主帖。前 10% 按条数向上取整。",
            '<div class="insight-kpis">'+metric("中位曝光",number(i.median))+metric("头部曝光占比",pct(i.top_share),"前 "+i.top_n+" 条")+'</div>'+
            '<div class="dist">'+bars+'</div>');
    }
    function timing(i) {
        const t = i.timing, highest = Math.max(0, ...t.hours.map(h => h.rate ?? 0));
        const heat = t.hours.map((h, hour) => {
            const known = h.n > 0 && Number.isFinite(h.rate);
            const level = known ? Math.max(1, Math.ceil(4 * h.rate / (highest || 1))) : 0;
            const reading = known ? '首小时曝光/分 ' + number(h.rate) : '暂无首小时样本';
            const label = hour + ' 时 · ' + reading + ' · 有效 ' + number(h.n) + ' / 归档 ' + number(h.posts) + ' 条';
            return '<span class="heat-cell chart-mark level-' + level + '" tabindex="0" role="img" aria-label="' + safe(label) + '">' +
                String(hour).padStart(2,'0') + '</span>';
        }).join("");
        return section("发帖时段与连发间隔","本周 "+t.hours.reduce((n,h)=>n+h.n,0)+" 条有首小时样本。每帖取 45–75 分钟内最接近一小时的读数，按实际帖龄算曝光/分，再取中位数。样本少的时段只作个例参考。",
            '<div class="heatmap" role="group" aria-label="北京时间 0 至 23 时的首小时增速">'+heat+'</div>' +
            '<div class="heat-key"><span class="heat-unit">北京时间 · 首小时曝光/分</span><i class="level-0"></i>无样本 <span>低</span><i class="level-1"></i><i class="level-2"></i><i class="level-3"></i><i class="level-4"></i>高</div>'+
            table(["距上一条归档主帖","首小时曝光/分","有效 / 全部"],t.gaps.map((g,j)=>[["不足 15 分钟","15–59 分钟","至少 1 小时"][j],number(g.rate),g.n+" / "+g.posts]))+
            '<p class="insight-caption">间隔按相邻归档帖计算。题材和漏采都会影响组间差异。</p>');
    }
    function funnel(i) {
        const f=i.funnel;
        if (!f) return section("从曝光到关注","需要两次粉丝总数记录才能计算区间净增。", "");
        const peak=f.peak;
        let body='<div class="insight-kpis">'+metric("实测新增曝光",number(f.views))+metric("实测新增主页点击",number(f.clicks),
            f.views?number(1000*f.clicks/f.views)+" / 千次曝光":"")+metric("账号净增粉丝",number(f.net))+'</div>';
        body+='<p class="insight-caption">曝光和点击取 '+f.n+' 条在区间内有配对读数的帖，按实测窗口算增量。区间内新帖从发布时起计。净增粉丝来自整个账号，无法分摊到单帖。</p>';
        if (peak) {
            body+='<h4>净增最多的采样区间 · '+number(peak.net)+' 人</h4><p class="insight-caption">'+stamp(peak.start)+' 至 '+stamp(peak.end)+' · '+peak.n+' 条具备同步读数。以下按新增千次曝光主页点击排序，只能看同期关联。</p>';
            body+=peak.posts.length?'<ol class="insight-posts">'+peak.posts.map(p=>'<li><div>'+safe(p.text)+'</div><small>'+number(p.clicks)+' 次主页点击 / '+number(p.views)+' 次曝光 · 每千次 '+number(p.rate)+'</small> '+xlink(p)+'</li>').join("")+'</ol>':'<p>该区间暂没有能同时测得曝光增长和主页点击增长的帖子。</p>';
        } else body+='<p>已观测区间里还没有粉丝净增长。</p>';
        return section("从曝光到关注",stamp(f.start)+" 至 "+stamp(f.end)+" · 截至最后一次粉丝采样",body);
    }
    function publicActions(i) {
        const a=i.actions;
        const bar = a.complete ? actionBar(a.fields.map(f=>f.share)) : "";
        const rows = a.fields.map((f,j)=>[actionNames[j],number(f.count),f.n+" 条",pct(f.share)]);
        return section("五类公开互动","覆盖列标出有读数的帖子。"+a.exports+" 条使用官方导出时的赞和转发。占比只比较五项都有读数的 "+a.complete+" 条帖。",
            bar + table(["动作","已知合计","覆盖","完整样本占比"],rows,true));
    }
    function formatTable(forms) {
        const dimensions = [...new Set(["写法特征","外链","帖子类型","正文长度","附件", ...forms.map(f => f.dimension)])];
        const groups = dimensions.map(dimension => {
            const rows = forms.filter(f => f.dimension === dimension);
            if (!rows.length) return "";
            const max = Math.max(0,...rows.map(f => f.median ?? 0));
            const body = rows.map(f => {
                const width = max > 0 ? 100 * Math.sqrt((f.median ?? 0) / max) : 0;
                return '<tr><th scope="row">' + safe(f.label) + '</th><td>' + number(f.posts) + '</td>' +
                    '<td><span class="inline-bar" title="条长按同组中位曝光的平方根缩放" style="--bar:' + width + '%">' + number(f.median) + '</span></td>' +
                    '<td>' + pct(f.rate) + '</td><td>' + number(f.n) + ' / ' + number(f.paired) + '</td></tr>';
            }).join("");
            return '<tbody><tr class="group-title"><th scope="rowgroup" colspan="5">' + safe(dimension) + '</th></tr>' + body + '</tbody>';
        }).join("");
        return '<div class="insight-table format-table"><table><thead><tr>' +
            ["内容形态","主帖","中位曝光","中位互动率","有效样本"].map(h => '<th scope="col">' + h + '</th>').join("") +
            '</tr></thead>' + groups + '</table></div>';
    }
    function render(o) {
        const i=o.insights;
        if (!i) return empty("暂无本地洞察","读取本地归档后即可查看。");
        const eligible = o.posts.filter(p => i.per_post[p.id]?.reasons.length);
        const quality = eligible.filter(p => !globalThis.GrowthReview || GrowthReview.statusFor(p.id)==="pending");
        const pool = i.rewrite_pool;
        const bookmarkCount = pool.coverage.bookmark;
        const qualityRows = quality.map(p =>
            '<li><div><p>' + safe(p.text.slice(0,95)) + '</p><small>曝光 ' + number(p.impressions) + ' · ' +
            safe(i.per_post[p.id].reasons.map(reasonText).join(" · ")) + '</small></div>' + GrowthCompare.trigger(p.id) + (globalThis.GrowthReview?GrowthReview.cmd('rewrite','重写跟踪',p.id):'') + '</li>').join("");
        const rewrite = section("值得再写的帖子 · "+quality.length+" 条",
            "成熟池取近 7 天已发满 24 小时、最新曝光 ≥200 的主帖。当前 "+number(pool.size)+" 条，中位曝光 "+number(pool.median)+"。"+
            "候选帖最新曝光须低于该中位数，排除冷启动、加速、二次加速和仅一次读数。"+
            "每项取该帖最新一次有效配对：采样时帖龄 ≥6 小时、曝光 ≥200，分子与曝光来自同次采样。"+
            "至少一项达到成熟池该指标的第 75 百分位（含并列），且同次总互动 ≥20、主页点击 ≥3 或收藏 ≥3，分别对应互动率、千次曝光主页点击和收藏率。"+
            "收藏与曝光配对有效的主帖有 "+number(bookmarkCount)+" 条"+(bookmarkCount<20?"，未满 20 条，收藏项暂不触发。":"，已达到 20 条，收藏项已启用。"),
            quality.length ? '<details data-detail="quality-list"><summary>查看候选与入选原因</summary><ul class="rewrite-list">'+qualityRows+'</ul></details>' :
                (eligible.length ? '<p>符合条件的帖子均已处理，暂无待重写项。</p>' : '<p>暂无满足成熟期门槛的遗珠帖。</p>'));
        const formats = section("内容形态对比",
            "按本周归档主帖分组。末列为曝光和互动率各自的有效样本数。正文长度扣除网址。短观点取 140 字以内含明确判断措辞的帖，长教程或实测取 500 字以上含步骤或测试措辞的帖。同帖可符合多项。各组差异无法单独证明平台降权。",
            formatTable(i.forms));
        const note = '<details class="method-note" data-detail="insight-method"><summary>采样与阶段</summary><p>本周 '+
            i.action_coverage+' 条有至少一项公开互动明细。旧导出的赞和转发标明日期，收藏率只取收藏与曝光同次有效的读数。</p>'+
            '<p>迷你曲线横轴是实际采样时间。第一小时可见冷启动；连续三段增速先降后升标记二次加速。帖龄满 24 小时且连续两段每分钟至多新增 1 次曝光，标记长尾趋稳。阶段截至最近采样。</p></details>';
        return '<div class="insights-board"><div class="insight-stack">'+distribution(i)+publicActions(i)+timing(i)+rewrite+
            '</div><div class="insight-stack">'+daily(i)+funnel(i)+'</div>'+formats+(app.state.engage?GrowthEngage.leaders(o.posts):'')+note+'</div>';
    }
    return {render,week,trendMeta,actions,reasonText};
})();
