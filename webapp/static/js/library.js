// 音频库管理：扫描、重复分组、合并（保留一份）、隔离到回收站、永久删除与还原
(function() {
    let DATA = null;
    const selected = new Map();   // path -> {size, title}

    function fmtSize(n) {
        n = Number(n) || 0;
        if (n >= 1073741824) return (n / 1073741824).toFixed(2) + " GB";
        if (n >= 1048576) return (n / 1048576).toFixed(1) + " MB";
        if (n >= 1024) return (n / 1024).toFixed(0) + " KB";
        return n + " B";
    }

    function fmtTime(ts) {
        if (!ts) return "";
        const d = new Date(ts * 1000);
        const p = (x) => String(x).padStart(2, "0");
        return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
    }

    function updateSelectionBar() {
        const bar = document.getElementById("selection-bar");
        if (!selected.size) {
            bar.style.display = "none";
            return;
        }
        let total = 0;
        selected.forEach(v => { total += v.size || 0; });
        bar.style.display = "";
        document.getElementById("selected-count").textContent = String(selected.size);
        document.getElementById("selected-size").textContent = fmtSize(total);
    }

    function fileRow(f, groupIdx, kind) {
        const checked = selected.has(f.path) ? "checked" : "";
        const badges = [];
        if (f.recommended) badges.push('<span class="badge bg-success">推荐保留</span>');
        if (f.in_db) badges.push('<span class="badge bg-info text-dark" title="' +
            escapeHtml((f.song_names || []).join(" / ")) + '">已有下载记录</span>');
        const meta = [
            f.quality_label || "音质未知",
            f.bitrate ? `${f.bitrate} kbps` : "",
            f.sample_rate ? `${(f.sample_rate / 1000).toFixed(1)} kHz` : "",
            f.bits ? `${f.bits} bit` : "",
            f.duration ? `${Math.round(f.duration)} 秒` : "",
        ].filter(Boolean).join(" · ");
        return `<tr class="${f.recommended ? "table-success" : ""}">
            <td width="36">
                <input class="form-check-input lib-check" type="checkbox" data-path="${escapeHtml(f.path)}"
                       data-size="${f.size}" data-title="${escapeHtml(f.title || f.name)}" ${checked}>
            </td>
            <td>
                <div>${escapeHtml(f.rel || f.path)} ${badges.join(" ")}</div>
                <div class="small text-muted">${escapeHtml(f.title || "")}${f.artist ? " - " + escapeHtml(f.artist) : ""}${f.album ? " · " + escapeHtml(f.album) : ""}</div>
            </td>
            <td width="110"><span class="small">${escapeHtml(f.quality_label || "—")}</span></td>
            <td width="230"><span class="small text-muted">${escapeHtml(meta || "—")}</span></td>
            <td width="90"><span class="small">${fmtSize(f.size)}</span></td>
            <td width="150">
                ${f.recommended ? '<span class="small text-success">当前保留</span>' :
                    `<button class="btn btn-sm btn-outline-primary btn-keep" data-keep="${escapeHtml(f.path)}">保留此份并合并其余</button>`}
            </td>
        </tr>`;
    }

    function renderGroups(listEl, groups, kind) {
        if (!groups || !groups.length) {
            listEl.innerHTML = `<div class="text-muted text-center py-4">没有发现${kind === "exact" ? "内容完全重复" : "同曲不同版本"}的文件</div>`;
            return;
        }
        listEl.innerHTML = groups.map((g, gi) => {
            const total = g.files.reduce((s, f) => s + (f.size || 0), 0);
            return `<div class="card mb-3 lib-group">
                <div class="card-header d-flex justify-content-between align-items-center flex-wrap gap-2">
                    <div>
                        <strong>${escapeHtml(g.title || "未命名")}</strong>
                        ${g.artist ? `<span class="text-muted small"> - ${escapeHtml(g.artist)}</span>` : ""}
                        <span class="badge bg-light text-dark border ms-1">${g.files.length} 个文件</span>
                        <span class="small text-muted ms-1">共 ${fmtSize(total)}，可释放约 ${fmtSize(g.wasted_bytes)}</span>
                    </div>
                    <div class="d-flex gap-2">
                        <button class="btn btn-sm btn-outline-secondary btn-select-others" data-group="${gi}" data-kind="${kind}">
                            勾选本组非保留项
                        </button>
                    </div>
                </div>
                <div class="table-responsive">
                    <table class="table table-sm table-hover align-middle mb-0">
                        <thead><tr>
                            <th></th><th>文件</th><th>音质</th><th>参数</th><th>大小</th><th>操作</th>
                        </tr></thead>
                        <tbody>${g.files.map(f => fileRow(f, gi, kind)).join("")}</tbody>
                    </table>
                </div>
            </div>`;
        }).join("");
        bindGroupEvents(listEl);
    }

    function bindGroupEvents(container) {
        container.querySelectorAll(".btn-keep").forEach(btn => {
            btn.addEventListener("click", async function() {
                const keep = this.dataset.keep;
                // 找到同组其余文件：按 DOM 所在分组读取
                const card = this.closest(".lib-group");
                const others = Array.from(card.querySelectorAll(".lib-check"))
                    .map(x => x.dataset.path).filter(p => p !== keep);
                if (!others.length) return;
                if (!confirm(`保留所选这一份，其余 ${others.length} 个文件移入回收站？\n被移走文件对应的下载记录会改指向保留文件，移入回收站后可还原。`)) return;
                try {
                    const r = await api("/api/library/merge", {
                        method: "POST", body: JSON.stringify({ keep, remove: others }),
                    });
                    showToast(r.msg || "已合并", "合并完成");
                    await scan();
                } catch (e) { showToast(e.message, "合并失败"); }
            });
        });
        container.querySelectorAll(".btn-select-others").forEach(btn => {
            btn.addEventListener("click", function() {
                const kind = this.dataset.kind;
                const gi = Number(this.dataset.group);
                const groups = kind === "exact" ? DATA.exact_groups : DATA.version_groups;
                const g = groups[gi];
                if (!g) return;
                g.files.forEach(f => {
                    if (f.recommended) return;
                    if (!selected.has(f.path)) selected.set(f.path, { size: f.size, title: f.title || f.name });
                });
                renderAll();
            });
        });
        container.querySelectorAll(".lib-check").forEach(cb => {
            cb.addEventListener("change", function() {
                if (this.checked) {
                    selected.set(this.dataset.path, { size: Number(this.dataset.size) || 0, title: this.dataset.title || "" });
                } else {
                    selected.delete(this.dataset.path);
                }
                updateSelectionBar();
            });
        });
    }

    function renderAll() {
        if (!DATA) return;
        document.getElementById("cnt-exact").textContent = String((DATA.exact_groups || []).length);
        document.getElementById("cnt-version").textContent = String((DATA.version_groups || []).length);
        renderGroups(document.getElementById("exact-list"), DATA.exact_groups, "exact");
        renderGroups(document.getElementById("version-list"), DATA.version_groups, "version");
        updateSelectionBar();
    }

    function renderSummary() {
        const box = document.getElementById("scan-summary");
        if (!DATA) { box.style.display = "none"; return; }
        box.style.display = "";
        const exact = DATA.exact_groups || [];
        const ver = DATA.version_groups || [];
        const exactWaste = exact.reduce((s, g) => s + (g.wasted_bytes || 0), 0);
        const verWaste = ver.reduce((s, g) => s + (g.wasted_bytes || 0), 0);
        document.getElementById("scan-summary-text").innerHTML =
            `下载目录：<code>${escapeHtml(DATA.root || "")}</code> · 共扫描 <strong>${DATA.total_files}</strong> 个音频文件（${fmtSize(DATA.total_bytes)}）· ` +
            `内容完全重复 <strong>${exact.length}</strong> 组（可释放 ${fmtSize(exactWaste)}）· ` +
            `同曲不同版本 <strong>${ver.length}</strong> 组（非推荐项合计 ${fmtSize(verWaste)}）` +
            (DATA.unreadable ? ` · ${DATA.unreadable} 个文件读不出歌曲信息` : "");
    }

    async function scan() {
        const btn = document.getElementById("btn-scan");
        btn.disabled = true;
        const old = btn.innerHTML;
        btn.innerHTML = '<span class="loading-spinner"></span> 扫描中…';
        try {
            const r = await api("/api/library/scan", { method: "POST", body: JSON.stringify({}), timeout: 300000 });
            DATA = r.data;
            selected.clear();
            renderSummary();
            renderAll();
            showToast(`扫描完成：${DATA.total_files} 个音频文件`, "扫描完成");
        } catch (e) {
            showToast(e.message, "扫描失败");
        } finally {
            btn.disabled = false;
            btn.innerHTML = old;
        }
    }

    async function doQuarantine() {
        const paths = Array.from(selected.keys());
        if (!paths.length) return;
        if (!confirm(`将所选 ${paths.length} 个文件移入回收站？\n移入后可在「回收站」标签还原；对应的下载记录会改指向新位置。`)) return;
        try {
            const r = await api("/api/library/quarantine", {
                method: "POST", body: JSON.stringify({ paths }),
            });
            showToast(r.msg || "已移入回收站", "隔离完成");
            await scan();
            await loadTrash();
        } catch (e) { showToast(e.message, "隔离失败"); }
    }

    async function doDelete() {
        const paths = Array.from(selected.keys());
        if (!paths.length) return;
        if (!confirm(`永久删除所选 ${paths.length} 个文件？\n此操作不经过回收站，无法恢复；指向它们的下载记录会一并删除。`)) return;
        try {
            const r = await api("/api/library/delete", {
                method: "POST", body: JSON.stringify({ paths }),
            });
            showToast(r.msg || "已删除", "删除完成");
            await scan();
        } catch (e) { showToast(e.message, "删除失败"); }
    }

    async function loadTrash() {
        try {
            const r = await api("/api/library/trash");
            const d = r.data || {};
            const items = d.items || [];
            document.getElementById("cnt-trash").textContent = String(items.length);
            const box = document.getElementById("trash-list");
            if (!items.length) {
                box.innerHTML = '<div class="text-muted text-center py-4">回收站为空</div>';
                return;
            }
            box.innerHTML = `<div class="card"><div class="card-body py-2">
                <div class="table-responsive"><table class="table table-sm align-middle mb-0">
                <thead><tr><th>原相对路径</th><th width="110">大小</th><th width="160">移入时间</th><th width="100">操作</th></tr></thead>
                <tbody>${items.map(it => `<tr>
                    <td><div class="small">${escapeHtml(it.original_rel)}</div>
                        <div class="small text-muted">还原到：${escapeHtml(it.restored_to)}</div></td>
                    <td class="small">${fmtSize(it.size)}</td>
                    <td class="small text-muted">${fmtTime(it.mtime)}</td>
                    <td><button class="btn btn-sm btn-outline-primary btn-restore" data-path="${escapeHtml(it.path)}">还原</button></td>
                </tr>`).join("")}</tbody></table></div></div></div>`;
            box.querySelectorAll(".btn-restore").forEach(btn => {
                btn.addEventListener("click", async function() {
                    try {
                        const r2 = await api("/api/library/trash/restore", {
                            method: "POST", body: JSON.stringify({ paths: [this.dataset.path] }),
                        });
                        showToast(r2.msg || "已还原", "还原");
                        await loadTrash();
                    } catch (e) { showToast(e.message, "还原失败"); }
                });
            });
        } catch (e) {
            showToast(e.message, "读取回收站失败");
        }
    }

    document.getElementById("btn-scan").addEventListener("click", scan);
    document.getElementById("btn-trash-refresh").addEventListener("click", loadTrash);
    document.getElementById("btn-clear-selection").addEventListener("click", function() {
        selected.clear();
        renderAll();
    });
    document.getElementById("btn-quarantine").addEventListener("click", doQuarantine);
    document.getElementById("btn-delete").addEventListener("click", doDelete);
    document.getElementById("btn-trash-empty").addEventListener("click", async function() {
        if (!confirm("清空回收站将永久删除其中的全部文件，无法恢复。确定继续？")) return;
        try {
            const r = await api("/api/library/trash/empty", { method: "POST", body: JSON.stringify({}) });
            showToast(r.msg || "已清空", "回收站");
            await loadTrash();
        } catch (e) { showToast(e.message, "清空失败"); }
    });
    document.getElementById("tab-trash-btn").addEventListener("shown.bs.tab", loadTrash);

    loadTrash();
})();
