// 导入批次匹配确认页
(function() {
    const BATCH_ID = window._IMPORT_BATCH_ID;
    const PLATFORMS = window._IMPORT_PLATFORMS || [];
    const platformName = (key) => {
        const p = PLATFORMS.find(x => x.key === key);
        return p ? p.name : (key || "");
    };
    const STATUS_TEXT = {
        pending: "等待匹配",
        matched: "已匹配",
        needs_confirm: "待确认",
        not_found: "未找到",
        skipped: "已跳过",
        enqueued: "已入队",
    };
    const BATCH_STATUS_TEXT = {
        pending: "排队中",
        matching: "匹配中",
        paused: "已暂停",
        completed: "匹配完成",
    };
    const STATUS_CLASS = {
        pending: "bg-secondary",
        matched: "bg-success",
        needs_confirm: "bg-warning text-dark",
        not_found: "bg-danger",
        skipped: "bg-secondary",
        enqueued: "bg-primary",
    };
    let pollTimer = null;

    function scoreCell(score) {
        const s = Math.max(0, Math.min(100, Number(score) || 0));
        const cls = s >= 80 ? "bg-success" : (s >= 50 ? "bg-warning" : "bg-danger");
        return `<div class="d-flex align-items-center gap-1">
            <div class="progress flex-grow-1" style="height:6px;min-width:50px;">
                <div class="progress-bar ${cls}" style="width:${s}%"></div>
            </div>
            <span class="small">${s}%</span>
        </div>`;
    }

    function candidateSelect(item) {
        const sel = item.selected || {};
        const cands = item.candidates || [];
        if (!cands.length) return '<span class="text-muted small">无候选</span>';
        let html = `<select class="form-select form-select-sm import-candidate" data-item="${item.id}">`;
        html += `<option value="">— 请选择候选 —</option>`;
        for (const c of cands) {
            const cand = c.candidate || {};
            const chosen = sel.id && String(sel.id) === String(cand.id) &&
                String(sel.platform || "") === String(cand.platform || "");
            const label = `${c.score}% · ${cand.name || ""} - ${cand.artists || ""}` +
                (cand.album ? ` · ${cand.album}` : "") +
                ` [${platformName(cand.platform)}]` + (cand.fee ? " · 付费" : "");
            html += `<option value="${c.index}" ${chosen ? "selected" : ""}>${escapeHtml(label)}</option>`;
        }
        html += `</select>`;
        return html;
    }

    function renderRow(item) {
        const sel = item.selected || {};
        const actions = [];
        if (item.status !== "enqueued") {
            let opts = '<option value="">换平台重搜…</option>';
            for (const p of PLATFORMS) {
                opts += `<option value="${p.key}">${escapeHtml(p.name)}</option>`;
            }
            actions.push(`<select class="form-select form-select-sm research-platform mb-1" data-item="${item.id}">${opts}</select>`);
            if (item.status !== "skipped") {
                actions.push(`<button class="btn btn-sm btn-outline-secondary btn-skip-item" data-item="${item.id}">跳过</button>`);
            }
        }
        return `<tr data-item="${item.id}">
            <td class="text-muted">${item.seq + 1}</td>
            <td>
                <div>${escapeHtml(item.title)}</div>
                <div class="small text-muted">${escapeHtml(item.artist || "未知歌手")}${item.album ? " · " + escapeHtml(item.album) : ""}</div>
            </td>
            <td>${scoreCell(item.score)}</td>
            <td>
                ${item.status === "enqueued"
                    ? `<span class="small">${escapeHtml(sel.name || "")}${sel.artists ? " - " + escapeHtml(sel.artists) : ""}</span>`
                    : candidateSelect(item)}
                ${item.reason ? `<div class="small text-muted mt-1">${escapeHtml(item.reason)}</div>` : ""}
            </td>
            <td>${item.status === "enqueued" || sel.platform ? `<span class="badge bg-light text-dark border">${escapeHtml(platformName(sel.platform || ""))}</span>` : '<span class="text-muted">—</span>'}</td>
            <td><span class="badge ${STATUS_CLASS[item.status] || "bg-secondary"}">${STATUS_TEXT[item.status] || item.status}</span>
                ${item.error_msg ? `<div class="small text-danger mt-1">${escapeHtml(item.error_msg)}</div>` : ""}
            </td>
            <td>${actions.join("")}</td>
        </tr>`;
    }

    function renderBatch(data) {
        const b = data.batch;
        const items = data.items || [];
        const statusEl = document.getElementById("batch-status");
        statusEl.textContent = BATCH_STATUS_TEXT[b.status] || b.status;
        statusEl.className = "badge " + (b.status === "completed" ? "bg-success" : (b.status === "paused" ? "bg-warning text-dark" : "bg-info text-dark"));
        document.getElementById("batch-counts").textContent =
            `共 ${b.total} 首 · 已匹配 ${b.matched_count} · 待确认 ${b.confirm_count} · 未找到 ${b.notfound_count} · 已入队 ${b.enqueued_count}`;
        document.getElementById("batch-error").textContent = b.error_msg || "";
        const done = b.matched_count + b.confirm_count + b.notfound_count + b.enqueued_count;
        const skipped = items.filter(x => x.status === "skipped").length;
        const progress = b.total ? Math.min(100, Math.round((done + skipped) * 100 / b.total)) : 0;
        const bar = document.getElementById("batch-progress");
        bar.style.width = progress + "%";
        bar.textContent = progress + "%";

        const tbody = document.getElementById("import-tbody");
        if (!items.length) {
            tbody.innerHTML = '<tr><td colspan="7" class="text-center text-muted">暂无条目</td></tr>';
        } else {
            tbody.innerHTML = items.map(renderRow).join("");
        }
        bindRowEvents();
    }

    function bindRowEvents() {
        document.querySelectorAll(".import-candidate").forEach(el => {
            el.addEventListener("change", async function() {
                if (this.value === "") return;
                try {
                    await api(`/api/import/items/${this.dataset.item}/select`, {
                        method: "POST", body: JSON.stringify({ index: parseInt(this.value, 10) }),
                    });
                    showToast("已应用所选候选", "成功");
                    load();
                } catch (e) { showToast(e.message, "操作失败"); }
            });
        });
        document.querySelectorAll(".btn-skip-item").forEach(el => {
            el.addEventListener("click", async function() {
                try {
                    await api(`/api/import/items/${this.dataset.item}/select`, {
                        method: "POST", body: JSON.stringify({ skip: true }),
                    });
                    showToast("已跳过该条", "成功");
                    load();
                } catch (e) { showToast(e.message, "操作失败"); }
            });
        });
        document.querySelectorAll(".research-platform").forEach(el => {
            el.addEventListener("change", async function() {
                if (!this.value) return;
                const btn = this;
                btn.disabled = true;
                try {
                    await api(`/api/import/items/${this.dataset.item}/research`, {
                        method: "POST", body: JSON.stringify({ platform: this.value }),
                        timeout: 30000,
                    });
                    showToast("已重新搜索，请查看候选", "成功");
                    load();
                } catch (e) { showToast(e.message, "搜索失败"); btn.disabled = false; }
            });
        });
    }

    async function load() {
        try {
            const data = await api(`/api/import/batches/${BATCH_ID}`);
            renderBatch(data.data);
            const st = data.data.batch.status;
            if (pollTimer) { clearTimeout(pollTimer); pollTimer = null; }
            if (st === "pending" || st === "matching") {
                pollTimer = setTimeout(load, 2500);
            }
        } catch (e) {
            showToast(e.message, "加载失败");
        }
    }

    document.getElementById("btn-pause-batch").addEventListener("click", async function() {
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/pause`, { method: "POST" });
            showToast(r.msg, "已暂停");
            load();
        } catch (e) { showToast(e.message, "操作失败"); }
    });
    document.getElementById("btn-resume-batch").addEventListener("click", async function() {
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/resume`, { method: "POST" });
            showToast(r.msg, "已继续");
            load();
        } catch (e) { showToast(e.message, "操作失败"); }
    });
    document.getElementById("btn-enqueue").addEventListener("click", async function() {
        if (!confirm("将已确认的歌曲加入下载队列？待确认项需先在下拉中选好候选（选后状态变为已匹配）。")) return;
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/enqueue`, {
                method: "POST", body: JSON.stringify({}),
            });
            showToast(r.msg, "已入队");
            load();
        } catch (e) { showToast(e.message, "入队失败"); }
    });
    document.getElementById("btn-load-summary").addEventListener("click", async function() {
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/summary`);
            renderSummary(r.data);
        } catch (e) { showToast(e.message, "加载失败"); }
    });

    function renderSummary(data) {
        const card = document.getElementById("summary-card");
        card.style.display = "";
        const c = data.counts || {};
        const label = {
            lossless: "已拿到无损", lossy: "未拿到无损", failed: "下载失败",
            pending: "下载中/排队", skipped: "已跳过", not_enqueued: "未加入下载",
        };
        document.getElementById("summary-counts").innerHTML = Object.keys(label).map(k =>
            `<span class="badge bg-light text-dark border me-1">${label[k]}：${c[k] || 0}</span>`
        ).join("");
        const rows = (data.items || []).filter(it => ["lossy", "failed", "skipped"].includes(it.status));
        const box = document.getElementById("summary-list");
        if (!rows.length) {
            box.innerHTML = '<span class="text-muted">暂无未拿到无损或失败的条目</span>';
            return;
        }
        box.innerHTML = `<table class="table table-sm mb-0"><thead><tr><th>歌名</th><th>歌手</th><th>结果</th><th>实际音质</th><th>说明</th></tr></thead><tbody>` +
            rows.map(it => `<tr><td>${escapeHtml(it.title)}</td><td>${escapeHtml(it.artist)}</td>
                <td>${escapeHtml(label[it.status] || it.status)}</td><td>${escapeHtml(it.quality || "—")}</td>
                <td>${escapeHtml(it.error || "")}</td></tr>`).join("") + `</tbody></table>`;
    }

    load();
})();
