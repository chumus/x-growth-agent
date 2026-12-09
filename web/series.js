"use strict";

globalThis.GrowthSeries = (() => {
    const escape = value => String(value ?? "").replace(/[&<>"']/g,
        c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c]));
    const num = new Intl.NumberFormat("zh-CN", { maximumFractionDigits: 1 });
    const day = new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit"});
    const percent = new Intl.NumberFormat("zh-CN", { style: "percent", maximumFractionDigits: 2 });
    let data = {groups: [], memberships: {}, windows: []};
    let selectedHour;

    function trigger(id, state, compact = false) {
        data = state || data;
        const tags = data.memberships[id] || [];
        const label = tags.length ? tags.join(" · ") : "加入系列";
        const hint = tags.length ? "管理系列标签：" + label : label;
        return '<button type="button" class="text-btn series-tag" data-series-action="manage" data-post-id="' +
            escape(id) + '" aria-label="' + escape(hint) + '" title="'+escape(hint)+'">' + (compact ? "加入系列" : escape(label)) + '</button>';
    }

    function defaultHour() {
        let best = 24, count = 0;
        for (const w of data.windows) {
            const n = data.groups.reduce((sum,g) => sum + g.by_age[w.hour].exposure_count, 0);
            if (n > count) { best = w.hour; count = n; }
        }
        return best;
    }

    function render(state) {
        data = state || data;
        if (!data.groups.length)
            return '<section class="series-panel"><h2>系列复盘</h2><p>在时间线里点「加入系列」，给你想一起复盘的帖子取个名字。</p><button type="button" class="btn" data-own-view="latest">去时间线选帖加入系列</button></section>';
        const hour = selectedHour ?? defaultHour();
        const options = data.windows.map(w => '<option value="' + w.hour + '"' +
            (w.hour === hour ? ' selected' : '') + '>' + w.hour + ' 小时（' + w.low + '–' + w.high + ' 小时）</option>').join('');
        const rows = data.groups.map(g => {
            const m = g.by_age[hour], n = g.posts.length;
            const members = g.posts.map(p => '<li><span><time>' + escape(day.format(new Date(p.created_at))) +
                '</time> ' + escape(p.excerpt) + '</span>' + trigger(p.id, data) + '</li>').join('');
            return '<section class="series-group"><h3>' + escape(g.name) + '</h3><dl>' +
                '<div><dt>曝光中位数</dt><dd>' + (m.exposure_count ? num.format(m.median_impressions) : '—') +
                '</dd><small>覆盖 ' + m.exposure_count + ' / ' + n + ' 条</small></div>' +
                '<div><dt>互动率中位数</dt><dd>' + (m.rate_count ? percent.format(m.median_rate) : '—') +
                '</dd><small>同次读数 ' + m.rate_count + ' / ' + n + ' 条</small></div></dl>' +
                (globalThis.GrowthReview?.curve(g.name,hour,g.posts)||'')+'<details data-detail="series-' + escape(g.name) + '"><summary>系列主帖（' + n +
                '）</summary><ul>' + members + '</ul></details></section>';
        }).join('');
        return '<section class="series-panel"><h2>系列复盘</h2><label>对比发帖年龄 <select data-series-age>' +
            options + '</select></label><p>统计各系列已标记的全部归档主帖。每帖每项只取窗口内最靠近目标帖龄的有效读数。只有一条样本时，数值只代表该帖。</p>' + rows + '</section>';
    }

    document.addEventListener("change", e => {
        if (!e.target.matches("select[data-series-age]")) return;
        selectedHour = Number(e.target.value);
        const panel = e.target.closest(".series-panel");
        panel.outerHTML = render(data);
        document.querySelector(".series-panel [data-series-age]")?.focus();
    });

    function editor(postId, {post, refresh}) {
        const dialog = document.createElement("dialog");
        dialog.className = "series-dialog";
        dialog.setAttribute("aria-label", "管理系列标签");
        dialog.innerHTML = '<div class="series-editor"><h2>系列标签</h2>' +
            '<div class="series-current"></div><form><label>添加系列 <input name="tag" type="text" maxlength="64" required ' +
            'list="series-options" placeholder="选择已有系列或输入新名称" autocomplete="off"></label>' +
            '<datalist id="series-options">' + data.groups.map(g => '<option value="' + escape(g.name) + '"></option>').join('') +
            '</datalist><button type="submit" class="btn primary">添加</button></form>' +
            '<p role="status"></p><button type="button" class="btn series-close">完成</button></div>';
        let tags = [...(data.memberships[postId] || [])], busy = false;
        const current = dialog.querySelector(".series-current");
        const form = dialog.querySelector("form");
        const input = form.elements.tag;
        const status = dialog.querySelector("[role=status]");
        function paint() {
            current.innerHTML = tags.length ? tags.map(t => '<button type="button" class="btn series-remove" data-tag="' +
                escape(t) + '" aria-label="移除系列 ' + escape(t) + '">' + escape(t) + ' ×</button>').join('') : '<small>尚未加入系列</small>';
        }
        async function edit(action, tag) {
            if (busy || !tag.trim()) return;
            busy = true;
            status.textContent = "正在保存…";
            form.querySelector("button").disabled = true;
            try {
                const res = await post("/api/own/series", {post_id:postId, tag, action});
                tags = res.tags;
                paint();
                if (action === "add") input.value = "";
                status.textContent = "已保存";
                await refresh();
            } catch (err) {
                status.textContent = err.message || "保存失败，请重试。";
            } finally {
                busy = false;
                form.querySelector("button").disabled = false;
            }
        }
        form.addEventListener("submit", e => {e.preventDefault(); edit("add", input.value);});
        current.addEventListener("click", e => {
            const item = e.target.closest(".series-remove");
            if (item) edit("remove", item.dataset.tag);
        });
        dialog.querySelector(".series-close").addEventListener("click", () => dialog.close());
        dialog.addEventListener("close", () => dialog.remove(), {once:true});
        paint();
        document.body.append(dialog);
        dialog.showModal();
        input.focus();
    }

    function click(el, helpers) {
        if (el.dataset.seriesAction !== "manage") return false;
        editor(el.dataset.postId, helpers);
        return true;
    }
    return {render, trigger, click};
})();
