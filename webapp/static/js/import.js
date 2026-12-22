// 导入批次匹配确认页：服务端筛选 / 搜索 / 排序 / 分页、跨页多选、
// 批量确认与跳过恢复、入队预检（升级分组）与下载结果自动刷新。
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
    const STATUS_CLASS = {
        pending: "bg-secondary",
        matched: "bg-success",
        needs_confirm: "bg-warning text-dark",
        not_found: "bg-danger",
        skipped: "bg-secondary",
        enqueued: "bg-primary",
    };
    const BATCH_STATUS_TEXT = {
        pending: "排队中",
        matching: "匹配中",
        paused: "已暂停",
        completed: "匹配完成",
    };
    const VIEWS = [
        { key: "needs_confirm", label: "待确认" },
        { key: "todo", label: "待处理" },
        { key: "ready", label: "待入队" },
        { key: "active", label: "进行中" },
        { key: "downloaded", label: "已下载" },
        { key: "skipped", label: "已跳过" },
        { key: "not_found", label: "未找到" },
        { key: "all", label: "全部" },
    ];
    const VIEW_BADGE = {
        pending: { text: "等待匹配", cls: "badge-soft-secondary" },
        needs_confirm: { text: "待确认", cls: "badge-soft-warning" },
        matched_ready: { text: "待入队", cls: "badge-soft-primary" },
        upgrade: { text: "待确认升级", cls: "badge-soft-warning" },
        active: { text: "进行中", cls: "badge-soft-info" },
        downloaded: { text: "已下载 · 无损", cls: "badge-soft-success" },
        lossy: { text: "已下载 · 非无损", cls: "badge-soft-warning" },
        existing: { text: "库中已有", cls: "badge-soft-success" },
        failed: { text: "下载失败", cls: "badge-soft-danger" },
        skipped: { text: "已跳过", cls: "badge-soft-secondary" },
        not_found: { text: "未找到", cls: "badge-soft-danger" },
    };
    const TASK_TEXT = {
        pending: "排队中", downloading: "下载中", done: "下载完成",
        failed: "下载失败", paused: "已暂停", skipped: "已跳过",
    };
    const TASK_CLASS = {
        pending: "badge-soft-info", downloading: "badge-soft-info",
        done: "badge-soft-success", failed: "badge-soft-danger",
        paused: "badge-soft-secondary", skipped: "badge-soft-secondary",
    };

    const params = new URLSearchParams(window.location.search);
    const state = {
        view: params.get("view") || "needs_confirm",
        q: params.get("q") || "",
        sort: params.get("sort") || "seq",
        order: params.get("order") || "",
        page: Math.max(1, parseInt(params.get("page") || "1", 10) || 1),
        pageSize: 50,
        data: null,
        selected: new Set(),
        loading: false,
        pollTimer: null,
        progressSig: "",
        preview: null,
        confirmPlan: null,
        itemsActive: false,
    };
    if (!VIEWS.some(v => v.key === state.view)) state.view = "needs_confirm";

    const $ = (id) => document.getElementById(id);
    const modalEl = $("enqueue-preview-modal");
    const confirmModalEl = $("confirm-modal");

    function formatEta(seconds) {
        const s = Math.max(0, Math.round(Number(seconds) || 0));
        if (!s) return "";
        if (s < 60) return `约 ${s} 秒`;
        const m = Math.round(s / 60);
        if (m < 60) return `约 ${m} 分钟`;
        const h = Math.floor(m / 60), mm = m % 60;
        return mm ? `约 ${h} 小时 ${mm} 分钟` : `约 ${h} 小时`;
    }

    function syncUrl() {
        const p = new URLSearchParams();
        p.set("view", state.view);
        if (state.q) p.set("q", state.q);
        if (state.sort !== "seq") p.set("sort", state.sort);
        if (state.order) p.set("order", state.order);
        if (state.page > 1) p.set("page", String(state.page));
        const url = window.location.pathname + "?" + p.toString();
        window.history.replaceState(null, "", url);
    }

    function scoreCell(score) {
        const s = Math.max(0, Math.min(100, Number(score) || 0));
        const cls = s >= 80 ? "score-high" : (s >= 50 ? "score-mid" : "score-low");
        return `<div class="score-cell d-flex align-items-center gap-2">
            <div class="progress flex-grow-1" style="height:6px;min-width:46px;">
                <div class="progress-bar ${cls}" style="width:${s}%"></div>
            </div>
            <span class="small fw-semibold score-text ${cls}">${s}%</span>
        </div>`;
    }

    function candidateList(item) {
        const cands = item.candidates || [];
        const sel = item.selected || {};
        let idx = cands.findIndex(c => {
            const cand = c.candidate || {};
            return sel.id && String(sel.id) === String(cand.id) &&
                String(sel.platform || "") === String(cand.platform || "");
        });
        if (idx < 0) idx = 0;
        return { cands, idx };
    }

    function candidateSelect(item) {
        const { cands, idx } = candidateList(item);
        if (!cands.length) return '<span class="text-muted small">无候选</span>';
        return `<select class="form-select form-select-sm import-candidate" data-item="${item.id}">
            ${cands.map((c, i) => {
                const cand = c.candidate || {};
                const label = `${c.score}% · ${cand.name || ""} - ${cand.artists || ""}` +
                    (cand.album ? ` · ${cand.album}` : "") +
                    ` [${platformName(cand.platform)}]` + (cand.fee ? " · 付费" : "");
                return `<option value="${i}" ${i === idx ? "selected" : ""}>${escapeHtml(label)}</option>`;
            }).join("")}
        </select>`;
    }

    function compareBox(item) {
        const cands = (item.candidates || []).slice(0, 2);
        if (cands.length < 2) return "";
        return `<div class="candidate-compare small mt-1">` + cands.map((c, i) => {
            const cand = c.candidate || {};
            const versionDiff = i === 1 && (item.reason || "").includes("版本");
            return `<div class="compare-row ${i === 0 ? "compare-top" : ""}">
                <span class="compare-rank">#${i + 1}</span>
                <span class="fw-semibold">${c.score}%</span>
                <span class="text-truncate">${escapeHtml(cand.name || "")} · ${escapeHtml(cand.artists || "")}</span>
                <span class="text-muted">${cand.album ? escapeHtml(cand.album) : "无专辑"} · ${escapeHtml(platformName(cand.platform))}</span>
                ${versionDiff ? '<span class="badge badge-soft-warning">版本不同</span>' : ""}
            </div>`;
        }).join("") + `</div>`;
    }

    function researchSelect(item) {
        let opts = '<option value="">换平台重搜…</option>';
        for (const p of PLATFORMS) {
            opts += `<option value="${p.key}">${escapeHtml(p.name)}</option>`;
        }
        return `<select class="form-select form-select-sm research-platform mt-1" data-item="${item.id}">${opts}</select>`;
    }

    function resultHtml(item) {
        const parts = [];
        const d = item.download;
        if (d) {
            let txt = TASK_TEXT[d.status] || d.status;
            if (d.status === "downloading" && d.progress) txt += ` ${d.progress}%`;
            parts.push(`<span class="badge ${TASK_CLASS[d.status] || "badge-soft-secondary"}">${escapeHtml(txt)}</span>`);
        }
        if (item.view_status === "upgrade") {
            const ex = item.existing || {};
            parts.push(`<span class="badge badge-soft-warning">待确认升级</span>`);
            parts.push(`<div class="small text-muted mt-1">库中已有 ${escapeHtml(ex.quality_label || "未知")}，本次目标 ${escapeHtml(item.target_quality_label || "")}</div>`);
        }
        if ((item.view_status === "downloaded" || item.view_status === "lossy" || item.view_status === "existing")
                && item.actual_quality_label) {
            parts.push(`<div class="small text-muted mt-1">实际音质：${escapeHtml(item.actual_quality_label)}</div>`);
        }
        if (item.file_path) {
            parts.push(`<div class="small text-muted text-truncate file-path" title="${escapeHtml(item.file_path)}">${escapeHtml(item.file_path)}</div>`);
        }
        if (item.error_text) {
            parts.push(`<div class="small text-danger mt-1 error-text">${escapeHtml(item.error_text)}</div>`);
        }
        return parts.join("");
    }

    function renderRow(item) {
        const view = VIEW_BADGE[item.view_status] || { text: item.view_status, cls: "badge-soft-secondary" };
        const matchBadge = `<span class="badge ${STATUS_CLASS[item.status] || "bg-secondary"}">${escapeHtml(STATUS_TEXT[item.status] || item.status)}</span>`;
        const showViewBadge = !["pending", "needs_confirm", "not_found", "skipped"].includes(item.view_status)
            || (item.view_status === "skipped" && item.status !== "skipped");
        let songCell = "";
        const sel = item.selected || {};
        if (item.status === "needs_confirm" && !item.download) {
            songCell = candidateSelect(item) + compareBox(item);
        } else if (sel && (sel.name || sel.id)) {
            songCell = `<div class="fw-semibold">${escapeHtml(sel.name || item.title)}</div>
                <div class="small text-muted">${escapeHtml(sel.artists || item.artist || "")}${sel.album ? " · " + escapeHtml(sel.album) : ""}</div>`;
        } else {
            songCell = `<span class="text-muted small">${item.title ? "暂无已选候选" : "—"}</span>`;
        }
        if (item.reason && item.status !== "needs_confirm") {
            songCell += `<div class="small text-muted mt-1 reason-text">${escapeHtml(item.reason)}</div>`;
        } else if (item.reason && item.status === "needs_confirm") {
            songCell += `<div class="small text-muted mt-1 reason-text">${escapeHtml(item.reason)}</div>`;
        }
        songCell += resultHtml(item);

        const actions = [];
        if (item.status === "needs_confirm") {
            actions.push(`<button class="btn btn-sm btn-primary btn-confirm-item" data-item="${item.id}"><i class="bi bi-check-lg"></i> 确认</button>`);
            actions.push(`<button class="btn btn-sm btn-outline-secondary btn-skip-item" data-item="${item.id}">跳过</button>`);
            actions.push(researchSelect(item));
        } else if (item.status === "matched" || item.status === "not_found") {
            actions.push(`<button class="btn btn-sm btn-outline-secondary btn-skip-item" data-item="${item.id}">跳过</button>`);
            actions.push(researchSelect(item));
        } else if (item.status === "skipped") {
            actions.push(`<button class="btn btn-sm btn-outline-info btn-restore-item" data-item="${item.id}"><i class="bi bi-arrow-counterclockwise"></i> 恢复</button>`);
            actions.push(researchSelect(item));
        } else if (item.status === "pending") {
            actions.push('<span class="small text-muted">匹配中…</span>');
        } else if (item.status === "enqueued") {
            if (item.download && item.download.status === "failed") {
                actions.push('<span class="small text-muted">可在下载页重试</span>');
            } else {
                actions.push('<span class="small text-muted">—</span>');
            }
        }
        const plat = sel.platform || (item.download ? sel.platform : "");
        return `<tr data-item="${item.id}" class="${state.selected.has(item.id) ? "row-selected" : ""}">
            <td class="text-center">
                <input class="form-check-input row-check" type="checkbox" data-item="${item.id}" ${state.selected.has(item.id) ? "checked" : ""}>
            </td>
            <td class="text-muted small">${(item.seq || 0) + 1}</td>
            <td>
                <div class="fw-semibold">${escapeHtml(item.title)}</div>
                <div class="small text-muted">${escapeHtml(item.artist || "未知歌手")}${item.album ? " · " + escapeHtml(item.album) : ""}</div>
            </td>
            <td>${scoreCell(item.score)}</td>
            <td>${songCell}</td>
            <td>${plat ? `<span class="badge badge-platform badge ${plat === 'qq' ? 'bg-info' : (plat === 'apple' ? 'bg-danger' : (plat === 'kugou' ? 'bg-warning text-dark' : 'bg-primary'))}">${escapeHtml(platformName(plat))}</span>` : '<span class="text-muted">—</span>'}</td>
            <td>
                ${matchBadge}
                ${showViewBadge ? `<div class="mt-1"><span class="badge ${view.cls}">${escapeHtml(view.text)}</span></div>` : ""}
            </td>
            <td>${actions.join("")}</td>
        </tr>`;
    }

    function emptyStateHtml() {
        if (state.view === "needs_confirm") {
            const c = (state.data && state.data.counts) || {};
            const total = state.data ? state.data.counts.all : 0;
            const hint = total
                ? `当前没有待确认条目（共 ${total} 首）。可查看待入队 ${c.ready || 0} 首、待处理 ${c.todo || 0} 首，或查看全部。`
                : "批次刚创建或正在匹配，稍候片刻即可看到结果。";
            return `<tr><td colspan="8" class="text-center py-5">
                <div class="text-muted mb-2">${escapeHtml(hint)}</div>
                <div class="d-flex justify-content-center gap-2">
                    <button class="btn btn-sm btn-outline-primary" data-goto-view="ready">查看待入队</button>
                    <button class="btn btn-sm btn-outline-secondary" data-goto-view="all">查看全部</button>
                </div>
            </td></tr>`;
        }
        return `<tr><td colspan="8" class="text-center py-5 text-muted">当前筛选下没有条目</td></tr>`;
    }

    function renderTabs() {
        const c = (state.data && state.data.counts) || {};
        $("view-tabs").innerHTML = VIEWS.map(v => {
            const n = c[v.key] || 0;
            const active = v.key === state.view ? "active" : "";
            const warn = v.key === "needs_confirm" || v.key === "todo" ? " tab-warn" : "";
            return `<button type="button" class="import-view-btn ${active}${warn}" data-view="${v.key}">
                <span>${v.label}</span><span class="view-count">${n}</span>
            </button>`;
        }).join("");
    }

    function renderPagination(data) {
        const page = data.page, pages = data.pages, total = data.total;
        const nums = [];
        const start = Math.max(1, Math.min(page - 2, pages - 4));
        const end = Math.min(pages, start + 4);
        for (let i = start; i <= end; i++) {
            nums.push(`<button class="btn btn-sm ${i === page ? "btn-primary" : "btn-outline-secondary"}" data-page="${i}">${i}</button>`);
        }
        $("pagination-bar").innerHTML = `
            <div class="small text-muted">第 ${page} / ${pages} 页 · 当前筛选共 <strong>${total}</strong> 条 · 每页 ${data.page_size} 条</div>
            <div class="d-flex align-items-center gap-1 flex-wrap">
                <button class="btn btn-sm btn-outline-secondary" data-page="${page - 1}" ${page <= 1 ? "disabled" : ""}><i class="bi bi-chevron-left"></i></button>
                ${nums.join("")}
                <button class="btn btn-sm btn-outline-secondary" data-page="${page + 1}" ${page >= pages ? "disabled" : ""}><i class="bi bi-chevron-right"></i></button>
                <span class="small text-muted ms-2">跳至</span>
                <input type="number" min="1" max="${pages}" value="${page}" class="form-control form-control-sm page-jump" style="width:64px" id="page-jump">
            </div>`;
    }

    function render() {
        const data = state.data;
        if (!data) return;
        const b = data.batch;
        const statusEl = $("batch-status");
        statusEl.textContent = BATCH_STATUS_TEXT[b.status] || b.status;
        statusEl.className = "badge " + (b.status === "completed" ? "badge-soft-success" : (b.status === "paused" ? "badge-soft-warning" : "badge-soft-info"));
        $("batch-counts").textContent =
            `共 ${b.total} 首 · 已匹配 ${b.matched_count} · 待确认 ${b.confirm_count} · 未找到 ${b.notfound_count} · 已入队 ${b.enqueued_count}`;
        $("batch-error").textContent = b.error_msg || "";
        const total = Number(b.total) || 0;
        const pending = (data.status_counts && data.status_counts.pending) || 0;
        const done = Math.max(0, total - pending);
        const pct = total ? Math.min(100, Math.round(done * 100 / total)) : 0;
        const bar = $("batch-progress");
        bar.style.width = pct + "%";
        bar.textContent = pct + "%";
        $("target-quality-badge").textContent = data.target_quality_label || data.target_quality || "—";
        const eta = data.eta || {};
        let etaHtml = "";
        if (b.status === "pending" || b.status === "matching") {
            if (eta.ahead_batches) {
                etaHtml += `<i class="bi bi-hourglass-split"></i> 前面还有 ${eta.ahead_batches} 个批次排队（约 ${escapeHtml(formatEta(eta.queue_wait_seconds) || "—")}） · `;
            }
            if (eta.pending_items) {
                etaHtml += `剩余 ${eta.pending_items} 首，匹配预计还需 ${escapeHtml(formatEta(eta.eta_seconds) || "—")}（按每首 1.5~3 秒估算）`;
            } else {
                etaHtml += "正在切换批次…";
            }
        } else if (b.status === "completed") {
            etaHtml = "本批次匹配已结束；下载结果在下方各行自动更新";
        } else if (b.status === "paused") {
            etaHtml = "已暂停，点击「继续匹配」从断点续跑";
        }
        if (eta.ahead_names && eta.ahead_names.length && b.status === "pending") {
            etaHtml += `（前面批次：${escapeHtml(eta.ahead_names.join("、"))}）`;
        }
        $("batch-eta").innerHTML = etaHtml;

        renderTabs();
        $("import-search").value = state.q;
        $("import-sort").value = state.sort;
        const desc = data.order === "desc";
        $("sort-order-label").textContent = desc ? "降序" : "升序";
        $("btn-sort-order").innerHTML = `<i class="bi bi-sort-${desc ? "down" : "up"}"></i> <span id="sort-order-label">${desc ? "降序" : "升序"}</span>`;

        const tbody = $("import-tbody");
        if (!data.items || !data.items.length) {
            tbody.innerHTML = emptyStateHtml();
        } else {
            tbody.innerHTML = data.items.map(renderRow).join("");
        }
        renderPagination(data);
        updateSelectionUi();
        // 记录当前页是否有进行中任务，决定是否继续轮询
        state.itemsActive = (data.items || []).some(it =>
            it.download && ["pending", "downloading", "paused"].includes(it.download.status));
    }

    function updateSelectionUi() {
        const n = state.selected.size;
        $("selected-count").textContent = n;
        $("btn-batch-confirm").disabled = n === 0;
        $("btn-batch-skip").disabled = n === 0;
        $("btn-batch-restore").classList.toggle("d-none", state.view !== "skipped");
        $("btn-batch-restore").disabled = n === 0;
        const label = $("btn-enqueue-label");
        if (label) label.textContent = n ? `加入下载队列（已选 ${n} 首）` : "将已确认的全部入队";
        const total = state.data ? state.data.total : 0;
        const selAll = $("btn-select-view");
        selAll.disabled = !total;
        selAll.textContent = total ? `选择当前筛选全部 ${total} 首` : "选择当前筛选全部";
        document.querySelectorAll(".row-check").forEach(el => {
            const id = parseInt(el.dataset.item, 10);
            el.checked = state.selected.has(id);
            const tr = el.closest("tr");
            if (tr) tr.classList.toggle("row-selected", el.checked);
        });
        const pageBox = $("check-page");
        if (pageBox && state.data) {
            const ids = (state.data.items || []).map(x => x.id);
            pageBox.checked = ids.length > 0 && ids.every(id => state.selected.has(id));
            pageBox.indeterminate = !pageBox.checked && ids.some(id => state.selected.has(id));
        }
    }

    async function loadItems(opts = {}) {
        if (state.loading) return;
        state.loading = true;
        try {
            const p = new URLSearchParams({
                view: state.view, sort: state.sort, page: String(state.page),
                page_size: String(state.pageSize),
            });
            if (state.q) p.set("q", state.q);
            if (state.order) p.set("order", state.order);
            const r = await api(`/api/import/batches/${BATCH_ID}/items?${p.toString()}`);
            state.data = r.data;
            state.page = r.data.page;
            if (!opts.silent) {
                // 新数据加载时清理已不存在的选中条目数（保留仍存在的）
                const validIds = new Set((r.data.items || []).map(x => x.id));
                // 跨页选择无法从当前页判断有效性，仅清理本页未选中的旧 ID 不做删除
                void validIds;
            }
            render();
            schedulePoll();
        } catch (e) {
            if (!opts.silent) showToast(e.message, "加载失败");
        } finally {
            state.loading = false;
        }
    }

    function clearPoll() {
        if (state.pollTimer) { clearTimeout(state.pollTimer); state.pollTimer = null; }
    }

    function schedulePoll() {
        clearPoll();
        const b = state.data && state.data.batch;
        if (!b) return;
        const active = b.status === "pending" || b.status === "matching" || state.itemsActive;
        if (!active) return;
        state.pollTimer = setTimeout(pollTick, 3000);
    }

    async function pollTick() {
        state.pollTimer = null;
        if (document.hidden) { schedulePoll(); return; }
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/progress`);
            const p = r.data;
            const sig = `${p.status}:${JSON.stringify(p.counts)}:${p.eta && p.eta.pending_items}`;
            const batchActive = p.status === "pending" || p.status === "matching";
            if (sig !== state.progressSig || state.itemsActive || batchActive) {
                state.progressSig = sig;
                // 批次匹配中或本页有在途任务：刷新当前页以更新进度与下载结果
                await loadItems({ silent: true });
            } else {
                schedulePoll();
            }
        } catch (e) {
            schedulePoll();
        }
    }

    // ---------------- 行内操作（事件委托） ----------------
    const tbody = $("import-tbody");
    tbody.addEventListener("click", async function(ev) {
        const t = ev.target.closest("button");
        if (!t) return;
        if (t.dataset.gotoView) {
            switchView(t.dataset.gotoView);
            return;
        }
        const id = parseInt(t.dataset.item, 10);
        if (!id) return;
        if (t.classList.contains("btn-confirm-item")) {
            const select = t.closest("tr").querySelector(".import-candidate");
            const index = select ? parseInt(select.value, 10) : 0;
            t.disabled = true;
            try {
                await api(`/api/import/items/${id}/select`, {
                    method: "POST", body: JSON.stringify({ index: Number.isFinite(index) ? index : 0 }),
                });
                state.selected.delete(id);
                showToast("已确认所选候选", "已确认");
                await loadItems({ silent: true });
            } catch (e) { showToast(e.message, "操作失败"); t.disabled = false; }
        } else if (t.classList.contains("btn-skip-item")) {
            t.disabled = true;
            try {
                await api(`/api/import/items/${id}/select`, {
                    method: "POST", body: JSON.stringify({ skip: true }),
                });
                state.selected.delete(id);
                showToast("已跳过，可在「已跳过」中恢复", "已跳过");
                await loadItems({ silent: true });
            } catch (e) { showToast(e.message, "操作失败"); t.disabled = false; }
        } else if (t.classList.contains("btn-restore-item")) {
            t.disabled = true;
            try {
                await api(`/api/import/items/${id}/restore`, { method: "POST" });
                state.selected.delete(id);
                showToast("已恢复到跳过前的状态", "已恢复");
                await loadItems({ silent: true });
            } catch (e) { showToast(e.message, "操作失败"); t.disabled = false; }
        }
    });
    tbody.addEventListener("change", async function(ev) {
        const el = ev.target;
        if (el.classList.contains("row-check")) {
            const id = parseInt(el.dataset.item, 10);
            if (el.checked) state.selected.add(id); else state.selected.delete(id);
            updateSelectionUi();
            return;
        }
        if (el.classList.contains("import-candidate")) {
            const id = parseInt(el.dataset.item, 10);
            el.disabled = true;
            try {
                await api(`/api/import/items/${id}/select`, {
                    method: "POST", body: JSON.stringify({ index: parseInt(el.value, 10) }),
                });
                showToast("已应用所选候选", "成功");
                await loadItems({ silent: true });
            } catch (e) { showToast(e.message, "操作失败"); el.disabled = false; }
            return;
        }
        if (el.classList.contains("research-platform")) {
            if (!el.value) return;
            const id = parseInt(el.dataset.item, 10);
            el.disabled = true;
            try {
                await api(`/api/import/items/${id}/research`, {
                    method: "POST", body: JSON.stringify({ platform: el.value }), timeout: 30000,
                });
                showToast("已重新搜索，请查看候选", "成功");
                await loadItems({ silent: true });
            } catch (e) { showToast(e.message, "搜索失败"); el.disabled = false; }
        }
    });

    $("check-page").addEventListener("change", function() {
        if (!state.data) return;
        const ids = (state.data.items || []).map(x => x.id);
        if (this.checked) ids.forEach(id => state.selected.add(id));
        else ids.forEach(id => state.selected.delete(id));
        updateSelectionUi();
        document.querySelectorAll(".row-check").forEach(el => {
            const id = parseInt(el.dataset.item, 10);
            el.checked = state.selected.has(id);
            const tr = el.closest("tr");
            if (tr) tr.classList.toggle("row-selected", el.checked);
        });
    });

    // ---------------- 筛选 / 搜索 / 排序 / 分页 ----------------
    function switchView(view) {
        state.view = view;
        state.page = 1;
        syncUrl();
        loadItems();
    }
    $("view-tabs").addEventListener("click", function(ev) {
        const btn = ev.target.closest("[data-view]");
        if (!btn) return;
        if (btn.dataset.view === state.view) return;
        switchView(btn.dataset.view);
    });
    let searchTimer = null;
    $("import-search").addEventListener("input", function() {
        const val = this.value.trim();
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => {
            if (val === state.q) return;
            state.q = val;
            state.page = 1;
            syncUrl();
            loadItems();
        }, 300);
    });
    $("import-search").addEventListener("keydown", function(ev) {
        if (ev.key === "Enter") {
            clearTimeout(searchTimer);
            state.q = this.value.trim();
            state.page = 1;
            syncUrl();
            loadItems();
        }
    });
    $("import-sort").addEventListener("change", function() {
        state.sort = this.value;
        state.order = (state.sort === "score" || state.sort === "updated") ? "desc" : "asc";
        state.page = 1;
        syncUrl();
        loadItems();
    });
    $("btn-sort-order").addEventListener("click", function() {
        state.order = (state.data && state.data.order === "desc") ? "asc" : "desc";
        state.page = 1;
        syncUrl();
        loadItems();
    });
    $("pagination-bar").addEventListener("click", function(ev) {
        const btn = ev.target.closest("[data-page]");
        if (!btn || btn.disabled) return;
        const p = parseInt(btn.dataset.page, 10);
        if (!p || p === state.page) return;
        state.page = p;
        syncUrl();
        loadItems();
        document.querySelector(".import-table")?.scrollIntoView({ behavior: "smooth", block: "start" });
    });
    $("pagination-bar").addEventListener("keydown", function(ev) {
        if (ev.target.id === "page-jump" && ev.key === "Enter") {
            const max = state.data ? state.data.pages : 1;
            let p = parseInt(ev.target.value, 10) || 1;
            p = Math.max(1, Math.min(max, p));
            state.page = p;
            syncUrl();
            loadItems();
        }
    });

    // ---------------- 选择操作 ----------------
    $("btn-clear-selection").addEventListener("click", function() {
        state.selected.clear();
        updateSelectionUi();
    });
    $("btn-select-view").addEventListener("click", async function() {
        try {
            const p = new URLSearchParams({ view: state.view });
            if (state.q) p.set("q", state.q);
            const r = await api(`/api/import/batches/${BATCH_ID}/item-ids?${p.toString()}`);
            const ids = (r.data && r.data.ids) || [];
            ids.forEach(id => state.selected.add(id));
            updateSelectionUi();
            showToast(`已选择当前筛选全部 ${ids.length} 首`, "已全选");
            // 当前页复选框同步
            if (state.data) {
                document.querySelectorAll(".row-check").forEach(el => {
                    const id = parseInt(el.dataset.item, 10);
                    el.checked = state.selected.has(id);
                    const tr = el.closest("tr");
                    if (tr) tr.classList.toggle("row-selected", el.checked);
                });
            }
            const total = state.data ? state.data.total : ids.length;
            $("btn-select-view").textContent = `已选择当前筛选全部 ${total} 首（已选 ${state.selected.size}）`;
        } catch (e) { showToast(e.message, "选择失败"); }
    });

    // ---------------- 批量确认 / 跳过 / 恢复 ----------------
    $("btn-batch-confirm").addEventListener("click", async function() {
        if (!state.selected.size) return;
        const btn = this;
        btn.disabled = true;
        try {
            const r = await api("/api/import/items/batch", {
                method: "POST",
                body: JSON.stringify({ batch_id: BATCH_ID, action: "plan", item_ids: [...state.selected] }),
            });
            const plan = r.data || { total: 0, ge80: 0, lt80: 0 };
            state.confirmPlan = plan;
            $("confirm-summary").innerHTML = `
                <p class="mb-2">已选 ${state.selected.size} 首中，属于「待确认」且有候选的共 <strong>${plan.total}</strong> 首：</p>
                <div class="d-flex gap-2 flex-wrap mb-2">
                    <span class="badge badge-soft-success">匹配度 ≥ 80%：${plan.ge80} 首</span>
                    <span class="badge badge-soft-warning">匹配度 < 80%：${plan.lt80} 首</span>
                </div>
                <div class="small text-muted">确认后采纳各行当前选中的候选（未改选则为排名第一的候选）并标记为已匹配；低于 80% 的条目把握较小，可只确认 ≥80% 的，其余保持待确认逐首核对。</div>`;
            $("btn-confirm-all").textContent = `确认全部所选（${plan.total} 首）`;
            $("btn-confirm-all").disabled = plan.total === 0;
            $("btn-confirm-ge80").textContent = `只确认 ≥80% 的（${plan.ge80} 首）`;
            $("btn-confirm-ge80").disabled = plan.ge80 === 0;
            bootstrap.Modal.getOrCreateInstance(confirmModalEl).show();
        } catch (e) { showToast(e.message, "预检失败"); }
        finally { btn.disabled = state.selected.size === 0; }
    });

    async function runBatchConfirm(minScore) {
        const btn = minScore ? $("btn-confirm-ge80") : $("btn-confirm-all");
        btn.disabled = true;
        try {
            const body = { batch_id: BATCH_ID, action: "confirm", item_ids: [...state.selected] };
            if (minScore) body.min_score = minScore;
            const r = await api("/api/import/items/batch", { method: "POST", body: JSON.stringify(body) });
            const d = r.data || {};
            let msg = `已确认 ${d.done || 0} 首`;
            const sk = d.skipped || [];
            if (sk.length) {
                msg += `，跳过 ${sk.length} 首（${sk.slice(0, 2).map(x => `${x.title}：${x.reason}`).join("；")}${sk.length > 2 ? " 等" : ""}）`;
            }
            showToast(msg, "批量确认");
            bootstrap.Modal.getOrCreateInstance(confirmModalEl).hide();
            state.selected.clear();
            await loadItems({ silent: true });
        } catch (e) { showToast(e.message, "确认失败"); }
        finally { btn.disabled = false; }
    }
    $("btn-confirm-all").addEventListener("click", () => runBatchConfirm(0));
    $("btn-confirm-ge80").addEventListener("click", () => runBatchConfirm(80));

    $("btn-batch-skip").addEventListener("click", async function() {
        const n = state.selected.size;
        if (!n) return;
        if (!confirm(`跳过所选 ${n} 首？\n跳过后可在「已跳过」标签中「恢复」。已入队的条目不会被跳过。`)) return;
        try {
            const r = await api("/api/import/items/batch", {
                method: "POST",
                body: JSON.stringify({ batch_id: BATCH_ID, action: "skip", item_ids: [...state.selected] }),
            });
            const d = r.data || {};
            let msg = `已跳过 ${d.done || 0} 首`;
            const sk = d.skipped || [];
            if (sk.length) msg += `，${sk.length} 首不可跳过（${sk.slice(0, 2).map(x => `${x.title}：${x.reason}`).join("；")}${sk.length > 2 ? " 等" : ""}）`;
            showToast(msg, "批量跳过");
            state.selected.clear();
            await loadItems({ silent: true });
        } catch (e) { showToast(e.message, "操作失败"); }
    });

    $("btn-batch-restore").addEventListener("click", async function() {
        const n = state.selected.size;
        if (!n) return;
        if (!confirm(`恢复所选 ${n} 首到跳过前的状态？\n恢复后不会自动入队，请重新确认或加入下载队列。`)) return;
        try {
            const r = await api("/api/import/items/batch", {
                method: "POST",
                body: JSON.stringify({ batch_id: BATCH_ID, action: "restore", item_ids: [...state.selected] }),
            });
            const d = r.data || {};
            let msg = `已恢复 ${d.done || 0} 首`;
            if (d.skipped && d.skipped.length) msg += `，${d.skipped.length} 首未恢复`;
            showToast(msg, "批量恢复");
            state.selected.clear();
            await loadItems({ silent: true });
        } catch (e) { showToast(e.message, "操作失败"); }
    });

    // ---------------- 入队预检与确认 ----------------
    function previewList(items, formatter) {
        return `<ul class="preview-list small mb-2">` + items.map(formatter).join("") + `</ul>`;
    }

    function renderPreview(data) {
        state.preview = data;
        const c = data.counts || {};
        const parts = [];
        parts.push(`<div class="preview-head mb-2 small">
            <span class="me-2">本次目标音质：<span class="badge badge-soft-success">${escapeHtml(data.target_label || data.target_quality || "未知")}</span></span>
            <span class="badge badge-soft-success me-1">可直接入队 ${c.ready || 0}</span>
            <span class="badge badge-soft-secondary me-1">库中已有跳过 ${c.existing || 0}</span>
            <span class="badge badge-soft-warning me-1">待确认升级 ${c.upgrade || 0}</span>
            <span class="badge badge-soft-info me-1">进行中跳过 ${c.active || 0}</span>
            <span class="badge badge-soft-secondary">未确认不参与 ${c.unconfirmed || 0}</span>
        </div>`);
        if (data.ready && data.ready.length) {
            parts.push(`<div class="mb-2"><div class="preview-group-title">可直接入队（${data.ready.length}）</div>` + previewList(data.ready, it =>
                `<li>${escapeHtml(it.title)} - ${escapeHtml(it.artist || "")}</li>`) + `</div>`);
        }
        if (data.existing && data.existing.length) {
            parts.push(`<div class="mb-2"><div class="preview-group-title">库中已有（自动跳过）</div>` + previewList(data.existing, it =>
                `<li>${escapeHtml(it.title)} - ${escapeHtml(it.artist || "")} <span class="text-muted">（已有：${escapeHtml(it.existing_label || "未知")}）</span></li>`) + `</div>`);
        }
        if (data.active && data.active.length) {
            parts.push(`<div class="mb-2"><div class="preview-group-title">已有进行中任务（自动跳过）</div>` + previewList(data.active, it =>
                `<li>${escapeHtml(it.title)} - ${escapeHtml(it.artist || "")}</li>`) + `</div>`);
        }
        if (data.upgrade && data.upgrade.length) {
            parts.push(`<div class="mb-2 upgrade-box">
                <div class="preview-group-title text-warning-emphasis">库中已有较低音质、本次目标为无损（${data.upgrade.length} 首）</div>
                <div class="small text-muted mb-1">这些条目已有 320K 等有损记录，是否重下无损？重下成功后才删除旧文件；拿不到无损会失败并保留旧文件。</div>
                ${previewList(data.upgrade, it =>
                    `<li>${escapeHtml(it.title)} - ${escapeHtml(it.artist || "")} <span class="text-muted">（已有：${escapeHtml(it.existing_label || "未知")}，目标：${escapeHtml(it.target_label || "")}）</span></li>`)}
                <div class="d-flex flex-column gap-1">
                    <label class="form-check"><input class="form-check-input" type="radio" name="upgrade-mode" value="replace"> <span><strong>全部重下无损</strong>（替换旧文件，加入下载队列）</span></label>
                    <label class="form-check"><input class="form-check-input" type="radio" name="upgrade-mode" value="keep"> <span><strong>全部保留已有</strong>（这些条目标记为已跳过）</span></label>
                    <label class="form-check"><input class="form-check-input" type="radio" name="upgrade-mode" value="later" checked> <span><strong>稍后逐首处理</strong>（暂不入队，保留为「待处理」中的待确认升级）</span></label>
                    <label class="form-check ms-3"><input class="form-check-input" type="checkbox" id="enqueue-delete-old" ${data.delete_old_default ? "checked" : ""}> 重下成功后删除旧文件</label>
                </div>
            </div>`);
        }
        if (data.unconfirmed && data.unconfirmed.length) {
            parts.push(`<div class="small text-muted mb-1">另有 ${data.unconfirmed.length} 首尚未确认或未匹配，本次不会入队；可先回到列表确认候选或稍后处理。</div>`);
        }
        if (!parts.length || (!c.ready && !(c.upgrade && c.upgrade.length) && !c.existing && !c.active)) {
            parts.push('<div class="text-muted">没有可入队的条目：请先确认待确认项，或筛选「待入队」后勾选。</div>');
        }
        $("enqueue-preview-body").innerHTML = parts.join("");
        updateEnqueueConfirmState();
    }

    function updateEnqueueConfirmState() {
        const data = state.preview;
        if (!data) return;
        const c = data.counts || {};
        const mode = modalEl.querySelector('input[name="upgrade-mode"]:checked');
        const willReplace = mode && mode.value === "replace" ? (c.upgrade || 0) : 0;
        const total = (c.ready || 0) + willReplace;
        $("btn-enqueue-confirm").disabled = total === 0;
        $("btn-enqueue-confirm").textContent = total ? `确认加入队列（${total} 首）` : "确认加入队列";
    }

    $("btn-enqueue").addEventListener("click", async function() {
        const ids = state.selected.size ? [...state.selected] : null;
        const body = ids ? { item_ids: ids } : {};
        const btn = this;
        btn.disabled = true;
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/enqueue/preview`, {
                method: "POST", body: JSON.stringify(body),
            });
            state.enqueueIds = ids;
            renderPreview(r.data || {});
            bootstrap.Modal.getOrCreateInstance(modalEl).show();
        } catch (e) { showToast(e.message, "预检失败"); }
        finally { btn.disabled = false; }
    });

    modalEl.addEventListener("change", function() {
        updateEnqueueConfirmState();
    });

    $("btn-enqueue-confirm").addEventListener("click", async function() {
        const mode = modalEl.querySelector('input[name="upgrade-mode"]:checked');
        const upgrade = mode ? mode.value : "later";
        const delOld = $("enqueue-delete-old");
        const body = { upgrade, delete_old: delOld ? delOld.checked : undefined };
        if (state.enqueueIds) body.item_ids = state.enqueueIds;
        this.disabled = true;
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/enqueue`, {
                method: "POST", body: JSON.stringify(body),
            });
            showToast(r.msg, "已入队");
            bootstrap.Modal.getOrCreateInstance(modalEl).hide();
            state.selected.clear();
            await loadItems({ silent: true });
        } catch (e) { showToast(e.message, "入队失败"); }
        finally { this.disabled = false; updateEnqueueConfirmState(); }
    });

    // ---------------- 批次操作 ----------------
    $("btn-pause-batch").addEventListener("click", async function() {
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/pause`, { method: "POST" });
            showToast(r.msg, "已暂停");
            await loadItems({ silent: true });
        } catch (e) { showToast(e.message, "操作失败"); }
    });
    $("btn-resume-batch").addEventListener("click", async function() {
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/resume`, { method: "POST" });
            showToast(r.msg, "已继续");
            await loadItems({ silent: true });
        } catch (e) { showToast(e.message, "操作失败"); }
    });
    $("btn-delete-batch").addEventListener("click", async function() {
        const name = window._IMPORT_BATCH_NAME || ("批次 " + BATCH_ID);
        if (!confirm(`删除导入批次「${name}」？\n批次条目与对应的虚拟歌单会删除；已下载的歌曲与文件默认保留。`)) return;
        const delFiles = confirm("是否同时删除该批次已下载的歌曲文件与对应下载记录？\n确定 = 同时删除文件；取消 = 仅删除批次，保留已下载的文件。");
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}?delete_files=${delFiles ? 1 : 0}`, { method: "DELETE" });
            showToast(r.msg || "批次已删除", "已删除");
            setTimeout(() => { window.location.href = (window.APP_BASE || "") + "/imports"; }, 600);
        } catch (e) { showToast(e.message, "删除失败"); }
    });

    // ---------------- 下载结果汇总 ----------------
    $("btn-load-summary").addEventListener("click", async function() {
        try {
            const r = await api(`/api/import/batches/${BATCH_ID}/summary`);
            renderSummary(r.data);
        } catch (e) { showToast(e.message, "加载失败"); }
    });
    $("btn-close-summary").addEventListener("click", function() {
        $("summary-card").style.display = "none";
    });

    function renderSummary(data) {
        const card = $("summary-card");
        card.style.display = "";
        const c = data.counts || {};
        const label = {
            lossless: "已拿到无损", lossy: "未拿到无损", failed: "下载失败",
            pending: "下载中/排队", skipped: "已跳过", not_enqueued: "未加入下载",
        };
        $("summary-counts").innerHTML = Object.keys(label).map(k =>
            `<span class="badge badge-soft-secondary me-1">${label[k]}：${c[k] || 0}</span>`
        ).join("");
        const rows = (data.items || []).filter(it => ["lossy", "failed", "skipped"].includes(it.status));
        const box = $("summary-list");
        if (!rows.length) {
            box.innerHTML = '<span class="text-muted">暂无未拿到无损或失败的条目</span>';
            return;
        }
        box.innerHTML = `<div class="table-responsive"><table class="table table-sm mb-0"><thead><tr><th>歌名</th><th>歌手</th><th>结果</th><th>实际音质</th><th>说明</th></tr></thead><tbody>` +
            rows.map(it => `<tr><td>${escapeHtml(it.title)}</td><td>${escapeHtml(it.artist)}</td>
                <td>${escapeHtml(label[it.status] || it.status)}</td><td>${escapeHtml(it.quality || "—")}</td>
                <td>${escapeHtml(it.error || "")}</td></tr>`).join("") + `</tbody></table></div>`;
    }

    // 初始化：支持直接带 view/q/sort 进入
    $("import-search").value = state.q;
    syncUrl();
    loadItems();
    window.addEventListener("beforeunload", clearPoll);
})();
