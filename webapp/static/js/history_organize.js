// 历史文件整理（改名 / 转移目录）：先预览、人工核对后再执行
// 仅管理员可见可用（模板按 current_user.is_admin 渲染，后端接口亦有 _require_admin 校验）
(function() {
    const btnOpen = document.getElementById("btn-organize-history");
    const modalEl = document.getElementById("organize-modal");
    if (!btnOpen || !modalEl) return;

    const $ = (id) => document.getElementById(id);
    const elRename = $("organize-rename");
    const elMove = $("organize-move");
    const btnPreview = $("btn-organize-preview");
    const btnExport = $("btn-organize-export");
    const btnApply = $("btn-organize-apply");
    const elWarnings = $("organize-warnings");
    const elSummary = $("organize-summary");
    const elTbody = $("organize-tbody");
    const elCheckAll = $("organize-check-all");
    const elCount = $("organize-selected-count");
    const elSettings = $("organize-current-settings");

    let plan = null;      // 最近一次预览结果
    let busy = false;

    const PATH_LABEL = {
        "__flat__": "平铺（全部放下载根目录）",
    };
    const RESULT_CLASS = {
        ok: "bg-success",
        size_unverified: "bg-warning text-dark",
        unchanged: "bg-secondary",
        target_exists: "bg-danger",
        missing: "bg-danger",
        size_mismatch: "bg-danger",
        conflict: "bg-danger",
        outside_output: "bg-danger",
        active_task: "bg-warning text-dark",
    };

    function pathLabel(tpl) {
        const v = tpl || "{artist}";
        return PATH_LABEL[v] || v;
    }

    // 读取当前设置，显示本次整理将采用的路径与文件名模板
    async function loadCurrentSettings() {
        try {
            const r = await api("/api/settings");
            const s = r.data || {};
            const pathTpl = pathLabel(s.path_template || "{artist}");
            const fnTpl = s.filename_template || "";
            const fnText = fnTpl
                ? fnTpl
                : "沿用旧规则（歌手 - 歌名" + (String(s.filename_include_album || "true") !== "false" ? " [专辑]" : "") + "）";
            elSettings.textContent = `当前设置：目录 ${pathTpl} ｜ 文件名 ${fnText}`;
        } catch (e) {
            elSettings.textContent = "当前设置读取失败，将以服务器保存的设置为准";
        }
    }

    function selectedBoxes() {
        return Array.from(elTbody.querySelectorAll(".org-check:checked"));
    }

    function refreshSelection() {
        const boxes = selectedBoxes();
        const allEnabled = Array.from(elTbody.querySelectorAll(".org-check:not(:disabled)"));
        elCount.textContent = `已选 ${boxes.length} 项`;
        elCount.className = "small me-auto " + (boxes.length ? "text-primary" : "text-muted");
        elCheckAll.checked = allEnabled.length > 0 && boxes.length === allEnabled.length;
        elCheckAll.indeterminate = boxes.length > 0 && boxes.length < allEnabled.length;
        btnApply.disabled = busy || boxes.length === 0;
        btnApply.textContent = boxes.length ? `执行所选整理（${boxes.length}）` : "执行所选整理";
    }

    function setBusy(state) {
        busy = state;
        btnPreview.disabled = state;
        elCheckAll.disabled = state;
        elRename.disabled = state;
        elMove.disabled = state;
        if (state) {
            btnApply.disabled = true;
        } else {
            refreshSelection();
        }
    }

    function renderWarnings(list) {
        elWarnings.innerHTML = "";
        if (!list || !list.length) return;
        elWarnings.innerHTML = list.map(w =>
            `<div><i class="bi bi-exclamation-triangle"></i> ${escapeHtml(w)}</div>`
        ).join("");
    }

    function renderSummary(summary) {
        if (!summary) {
            elSummary.innerHTML = "";
            return;
        }
        const labels = {
            ok: "可整理",
            size_unverified: "未校验大小",
            target_exists: "目标已存在",
            missing: "文件缺失",
            size_mismatch: "记录与文件不一致",
            unchanged: "名字未变",
            conflict: "记录冲突",
            outside_output: "超出下载目录",
            active_task: "有进行中任务",
        };
        const order = ["ok", "size_unverified", "unchanged", "target_exists", "missing",
            "size_mismatch", "conflict", "outside_output", "active_task"];
        const parts = [];
        let total = 0;
        order.forEach(k => {
            const n = Number(summary[k] || 0);
            if (n > 0) {
                total += n;
                const cls = k === "ok" ? "text-success" : (k === "size_unverified" ? "text-warning-emphasis" : "text-muted");
                parts.push(`<span class="${cls}">${escapeHtml(labels[k] || k)} ${n}</span>`);
            }
        });
        elSummary.innerHTML = `<div>共 ${total} 条下载记录：` + (parts.length ? parts.join(" ｜ ") : "无") + "</div>" +
            `<div class="text-muted mt-1">「可整理」默认勾选；「未校验大小」的老记录默认不勾选，确认文件未被改动后再手动勾选。其余条目不会处理。</div>`;
    }

    function pathCell(p) {
        const s = String(p || "");
        return `<div class="text-truncate" style="max-width:360px" title="${escapeHtml(s)}">${escapeHtml(s)}</div>`;
    }

    function renderRows(items) {
        if (!items || !items.length) {
            elTbody.innerHTML = `<tr><td colspan="5" class="text-center text-muted">下载历史里没有可整理的成功记录</td></tr>`;
            return;
        }
        elTbody.innerHTML = items.map((it, idx) => {
            const selectable = it.result === "ok" || it.result === "size_unverified";
            const checked = it.result === "ok" ? "checked" : "";
            const disabled = selectable ? "" : "disabled";
            const badgeCls = RESULT_CLASS[it.result] || "bg-secondary";
            const title = [it.title, it.artist].filter(Boolean).join(" - ");
            const tip = it.result === "size_unverified"
                ? "老记录未保存文件大小，请先确认文件未被改动再勾选"
                : (selectable ? "" : "不可整理，仅作参考");
            return `<tr data-idx="${idx}" class="${selectable ? "" : "table-light text-muted"}">
                <td><input type="checkbox" class="form-check-input org-check" data-key="${escapeHtml(it.key)}"
                    data-result="${escapeHtml(it.result)}" ${checked} ${disabled} title="${escapeHtml(tip)}"></td>
                <td>${pathCell(it.old_path)}${title ? `<div class="small text-muted text-truncate" style="max-width:360px">${escapeHtml(title)}</div>` : ""}</td>
                <td>${pathCell(it.new_path)}</td>
                <td><span class="badge ${badgeCls}">${escapeHtml(it.label || it.result)}</span></td>
                <td class="small text-muted">${escapeHtml(it.detail || "")}</td>
            </tr>`;
        }).join("");
        // 不可选条目保持禁用，避免「全选」误勾
        refreshSelection();
    }

    function renderPlan(data) {
        plan = data || { items: [], summary: {}, warnings: [] };
        renderWarnings(plan.warnings);
        renderSummary(plan.summary);
        renderRows(plan.items);
        btnExport.disabled = !(plan.items && plan.items.length);
    }

    async function runPreview() {
        const rename = !!elRename.checked;
        const move = !!elMove.checked;
        if (!rename && !move) {
            showToast("请至少勾选「按文件名模板重命名」或「按目录结构移动」之一", "提示");
            return false;
        }
        setBusy(true);
        btnPreview.innerHTML = '<span class="spinner-border spinner-border-sm"></span> 生成中…';
        try {
            const r = await api("/api/history/organize/preview", {
                method: "POST",
                body: JSON.stringify({ rename, move }),
                timeout: 120000,
            });
            renderPlan(r.data);
            return true;
        } catch (e) {
            showToast(e.message || "生成预览失败", "预览失败");
            return false;
        } finally {
            btnPreview.innerHTML = '<i class="bi bi-search"></i> 生成预览';
            setBusy(false);
        }
    }

    function csvCell(v) {
        const s = String(v === null || v === undefined ? "" : v);
        return /[",\r\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
    }

    function exportCsv() {
        if (!plan || !plan.items || !plan.items.length) return;
        const header = ["旧路径", "新路径", "结果", "说明", "标题", "歌手"];
        const lines = [header.join(",")];
        plan.items.forEach(it => {
            lines.push([it.old_path, it.new_path, it.label || it.result, it.detail || "",
                it.title || "", it.artist || ""].map(csvCell).join(","));
        });
        const blob = new Blob(["\ufeff" + lines.join("\r\n") + "\r\n"], { type: "text/csv;charset=utf-8" });
        const now = new Date();
        const pad = (n) => String(n).padStart(2, "0");
        const stamp = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
        const a = document.createElement("a");
        a.href = URL.createObjectURL(blob);
        a.download = `历史整理预览-${stamp}.csv`;
        document.body.appendChild(a);
        a.click();
        setTimeout(() => {
            URL.revokeObjectURL(a.href);
            a.remove();
        }, 1000);
    }

    async function runApply() {
        const boxes = selectedBoxes();
        if (!boxes.length) {
            showToast("请先勾选要整理的条目", "提示");
            return;
        }
        const keys = boxes.map(b => b.dataset.key);
        const unverified = boxes.filter(b => b.dataset.result === "size_unverified").length;
        const rename = !!elRename.checked;
        const move = !!elMove.checked;
        let msg = `将按当前设置整理 ${keys.length} 个文件（改磁盘文件名/位置，并同步更新下载记录）。\n`;
        if (unverified > 0) {
            msg += `其中 ${unverified} 个是「未校验大小」的老记录，请确认这些文件未被改动过。\n`;
        }
        msg += "整理过程不可撤销，是否继续？";
        if (!window.confirm(msg)) return;

        setBusy(true);
        btnApply.innerHTML = '<span class="spinner-border spinner-border-sm"></span> 整理中…';
        try {
            const r = await api("/api/history/organize/apply", {
                method: "POST",
                body: JSON.stringify({
                    rename, move, keys,
                    include_unverified: unverified > 0,
                }),
                timeout: 600000,
            });
            const d = r.data || {};
            const failed = (d.results || []).filter(x => x.status === "failed");
            const skipped = (d.results || []).filter(x => x.status === "skipped");
            showToast(r.msg || `已整理 ${d.done || 0} 个文件`, failed.length ? "部分完成" : "整理完成");
            // 整理后磁盘与记录已变化，重新生成预览以反映最新状态
            if (typeof loadSongs === "function") {
                try { loadSongs(typeof currentPage === "number" ? currentPage : 1); } catch (_) {}
            }
            await runPreview();
            if (failed.length) {
                elWarnings.innerHTML = `<div><i class="bi bi-x-octagon"></i> 整理中途失败并已停止：${escapeHtml(failed[0].msg || "")}</div>` +
                    (skipped.length ? `<div class="text-muted">未执行 ${skipped.length} 项</div>` : "") +
                    elWarnings.innerHTML;
            }
        } catch (e) {
            showToast(e.message || "执行整理失败", "执行失败");
        } finally {
            btnApply.innerHTML = "执行所选整理";
            setBusy(false);
            refreshSelection();
        }
    }

    // 打开弹窗时读取当前设置并清空上次预览
    btnOpen.addEventListener("click", function() {
        plan = null;
        renderWarnings([]);
        elSummary.innerHTML = "";
        elTbody.innerHTML = `<tr><td colspan="5" class="text-center text-muted">点击「生成预览」查看可整理的文件</td></tr>`;
        btnExport.disabled = true;
        elCheckAll.checked = false;
        elCheckAll.indeterminate = false;
        refreshSelection();
        loadCurrentSettings();
        bootstrap.Modal.getOrCreateInstance(modalEl).show();
    });

    btnPreview.addEventListener("click", runPreview);
    btnExport.addEventListener("click", exportCsv);
    btnApply.addEventListener("click", runApply);

    elTbody.addEventListener("change", function(e) {
        if (e.target && e.target.classList.contains("org-check")) refreshSelection();
    });
    elCheckAll.addEventListener("change", function() {
        const on = elCheckAll.checked;
        elTbody.querySelectorAll(".org-check:not(:disabled)").forEach(b => { b.checked = on; });
        refreshSelection();
    });
    elRename.addEventListener("change", function() { if (plan) renderWarnings(["设置已变更，请重新生成预览"]); });
    elMove.addEventListener("change", function() { if (plan) renderWarnings(["设置已变更，请重新生成预览"]); });
})();
