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
    let PREVIEW = null;
    const modalEl = document.getElementById("enqueue-preview-modal");

    function previewList(items, formatter) {
        return `<ul class="small mb-2">` + items.map(formatter).join("") + `</ul>`;
    }

    function renderPreview(data) {
        PREVIEW = data;
        const c = data.counts || {};
        const parts = [];
        parts.push(`<div class="mb-2 small">
            <span class="badge bg-success me-1">可直接入队 ${c.ready || 0}</span>
            <span class="badge bg-secondary me-1">库中已有跳过 ${c.existing || 0}</span>
            <span class="badge bg-warning text-dark me-1">待确认升级 ${c.upgrade || 0}</span>
            <span class="badge bg-info text-dark me-1">进行中跳过 ${c.active || 0}</span>
            <span class="badge bg-light text-dark border">未确认不参与 ${c.unconfirmed || 0}</span>
        </div>`);
        if (data.existing && data.existing.length) {
            parts.push(`<div class="mb-2"><strong>库中已有（自动跳过）</strong>` + previewList(data.existing, it =>
                `<li>${escapeHtml(it.title)} - ${escapeHtml(it.artist || "")} <span class="text-muted">（已有：${escapeHtml(it.existing_label || "未知")}）</span></li>`) + `</div>`);
        }
        if (data.active && data.active.length) {
            parts.push(`<div class="mb-2"><strong>已有进行中任务（自动跳过）</strong>` + previewList(data.active, it =>
                `<li>${escapeHtml(it.title)} - ${escapeHtml(it.artist || "")}</li>`) + `</div>`);
        }
        if (data.upgrade && data.upgrade.length) {
            parts.push(`<div class="mb-2"><strong class="text-warning-emphasis">库中已有较低音质、本次目标为无损（${data.upgrade[0].target_label}）</strong>
                <div class="small text-muted mb-1">这些条目已有 320K 等有损记录，是否重下无损？重下成功后才删除旧文件；拿不到无损会失败并保留旧文件。</div>`
                + previewList(data.upgrade, it =>
                    `<li>${escapeHtml(it.title)} - ${escapeHtml(it.artist || "")} <span class="text-muted">（已有：${escapeHtml(it.existing_label || "未知")}，目标：${escapeHtml(it.target_label || "")}）</span></li>`)
                + `<div class="d-flex flex-column gap-1">
                    <label class="form-check"><input class="form-check-input" type="radio" name="upgrade-mode" value="replace" checked> 全部重下无损（替换旧文件）</label>
                    <label class="form-check"><input class="form-check-input" type="radio" name="upgrade-mode" value="keep"> 全部保留已有版本（标记跳过）</label>
                    <label class="form-check"><input class="form-check-input" type="radio" name="upgrade-mode" value="later"> 稍后逐首处理（暂不入队，保留为待确认升级）</label>
                    <label class="form-check ms-3"><input class="form-check-input" type="checkbox" id="enqueue-delete-old" checked> 重下成功后删除旧文件</label>
                </div></div>`);
        }
        if (data.unconfirmed && data.unconfirmed.length) {
            parts.push(`<div class="small text-muted">另有 ${data.unconfirmed.length} 首尚未确认或未匹配，本次不会入队；可先在下表中选好候选或稍后处理。</div>`);
        }
        document.getElementById("enqueue-preview-body").innerHTML = parts.join("") || '<div class="text-muted">没有可入队的条目</div>';
        const btn = document.getElementById("btn-enqueue-confirm");
        btn.disabled = !((c.ready || 0) + (c.upgrade && c.upgrade.length && document.querySelector('input[name="upgrade-mode"]:checked')?.value === "replace" ? c.upgrade : 0));
    }

    document.getElementById("btn-enqueue").addEventListener("click", async function() {
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/enqueue/preview`, {
                method: "POST", body: JSON.stringify({}),
            });
            renderPreview(r.data || {});
            bootstrap.Modal.getOrCreateInstance(modalEl).show();
            const radio = modalEl.querySelector('input[name="upgrade-mode"]:checked');
            if (radio) radio.dispatchEvent(new Event("change"));
        } catch (e) { showToast(e.message, "预检失败"); }
    });

    modalEl.addEventListener("change", function() {
        if (!PREVIEW) return;
        const c = PREVIEW.counts || {};
        const mode = modalEl.querySelector('input[name="upgrade-mode"]:checked');
        const willReplace = mode && mode.value === "replace" ? (c.upgrade || 0) : 0;
        document.getElementById("btn-enqueue-confirm").disabled = ((c.ready || 0) + willReplace) === 0;
    });

    document.getElementById("btn-enqueue-confirm").addEventListener("click", async function() {
        const mode = modalEl.querySelector('input[name="upgrade-mode"]:checked');
        const upgrade = mode ? mode.value : "later";
        const delOld = document.getElementById("enqueue-delete-old");
        const body = { upgrade, delete_old: delOld ? delOld.checked : undefined };
        this.disabled = true;
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/enqueue`, {
                method: "POST", body: JSON.stringify(body),
            });
            showToast(r.msg, "已入队");
            bootstrap.Modal.getOrCreateInstance(modalEl).hide();
            load();
        } catch (e) { showToast(e.message, "入队失败"); }
        finally { this.disabled = false; }
    });

    document.getElementById("btn-delete-batch").addEventListener("click", async function() {
        const name = window._IMPORT_BATCH_NAME || ("批次 " + BATCH_ID);
        if (!confirm(`删除导入批次「${name}」？\n批次条目与对应的虚拟歌单会删除；已下载的歌曲与文件默认保留。`)) return;
        const delFiles = confirm("是否同时删除该批次已下载的歌曲文件与对应下载记录？\n确定 = 同时删除文件；取消 = 仅删除批次，保留已下载的文件。");
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}?delete_files=${delFiles ? 1 : 0}`, { method: "DELETE" });
            showToast(r.msg || "批次已删除", "已删除");
            setTimeout(() => { window.location.href = (window.APP_BASE || "") + "/imports"; }, 600);
        } catch (e) { showToast(e.message, "删除失败"); }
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
