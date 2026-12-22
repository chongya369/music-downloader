// 设置页逻辑

// 设置保存仅管理员可用（后端 PUT /api/settings 有 _require_admin 校验，
// 前端禁用保存按钮只是避免普通用户提交后收到 403 的无效操作）
if (window.IS_ADMIN === false) {
    const saveBtn = document.getElementById("btn-save-settings");
    if (saveBtn) {
        saveBtn.disabled = true;
        saveBtn.title = "仅管理员可修改设置";
        saveBtn.innerHTML = '<i class="bi bi-lock"></i> 保存设置（仅管理员）';
    }
}

// 加载设置
async function loadSettings() {
    try {
        const data = await api("/api/settings");
        const s = data.data;
        const form = document.getElementById("settings-form");

        form.web_port.value = s.web_port || "*:45600";
        form.ncm_api_port.value = s.ncm_api_port || "45601";
        form.ncm_api_auto_start.checked = s.ncm_api_auto_start === "true";
        form.use_custom_api_url.checked = s.use_custom_api_url === "true";
        form.custom_api_url.value = s.custom_api_url || "";
        toggleCustomUrl();
        form.qq_api_port.value = s.qq_api_port || "45602";
        form.qq_api_auto_start.checked = s.qq_api_auto_start === "true";
        form.use_custom_qq_api_url.checked = s.use_custom_qq_api_url === "true";
        form.qq_api_base_url.value = s.qq_api_base_url || "http://127.0.0.1:45602";
        toggleCustomQqUrl();
        form.kugou_api_port.value = s.kugou_api_port || "45603";
        form.kugou_api_auto_start.checked = s.kugou_api_auto_start === "true";
        form.use_custom_kugou_api_url.checked = s.use_custom_kugou_api_url === "true";
        form.kugou_api_base_url.value = s.kugou_api_base_url || "http://127.0.0.1:45603";
        toggleCustomKugouUrl();

        form.output_dir.value = s.output_dir || "";
        // 分类路径模板：匹配内置预设则选中预设，否则选「自定义」并填入文本框
        const tplVal = s.path_template || "{artist}";
        const tplPreset = document.getElementById("path-template-preset");
        const tplCustom = document.getElementById("path-template-custom");
        if (tplPreset && tplCustom) {
            const presets = ["{artist}", "__flat__", "{artist}/{album}", "{platform}/{artist}", "{artist}/{year}"];
            tplPreset.value = presets.includes(tplVal) ? tplVal : "__custom__";
            tplCustom.value = tplVal;
            togglePathTemplateInput();
            updatePathPreview();
        }
        // 文件名模板：空串表示沿用旧规则
        const fnVal = s.filename_template || "";
        const fnPreset = document.getElementById("filename-template-preset");
        const fnCustom = document.getElementById("filename-template-custom");
        if (fnPreset && fnCustom) {
            const fnPresets = ["", "{title}-{artists}-{album}", "{title}-{artists}", "{artists}-{title}-{album}"];
            fnPreset.value = fnPresets.includes(fnVal) ? fnVal : "__custom__";
            fnCustom.value = fnVal;
            toggleFilenameTemplateInput();
        }
        form.apple_api_auto_start.checked = s.apple_api_auto_start !== "false";
        form.apple_api_port.value = s.apple_api_port || "45604";
        form.apple_storefront.value = s.apple_storefront || "";
        form.apple_lossless_format.value = s.apple_lossless_format || "alac";
        form.apple_quality_priority.value = s.apple_quality_priority || "alac,aac";
        form.apple_cache_dir.value = s.apple_cache_dir || "";
        // 音质按平台独立设置（后端未单独设置时已回填旧全局 level）
        form.level_netease.value = s.level_netease || "exhigh";
        form.level_qq.value = s.level_qq || "exhigh";
        form.level_kugou.value = s.level_kugou || "exhigh";
        form.enable_quality_fallback.checked = s.enable_quality_fallback !== "false";
        form.max_retries.value = s.max_retries || "3";
        form.default_playlist_limit.value = s.default_playlist_limit || "50";
        form.exclude_keywords.value = s.exclude_keywords || "";
        // 加载过滤范围（兼容旧版 'both'）
        let scopes = [];
        const rawScope = s.exclude_scope || "playlist,search";
        if (rawScope === "both") {
            scopes = ["playlist", "search"];
        } else {
            scopes = rawScope.split(",").map(item => item.trim()).filter(item => item);
        }
        form.scope_playlist.checked = scopes.includes("playlist");
        form.scope_search.checked = scopes.includes("search");
        form.hourly_limit_per_account.value = s.hourly_limit_per_account || "50";
        form.download_mode.value = s.download_mode || "fallback";
        form.prefer_non_vip.checked = s.prefer_non_vip === "true";
        form.sync_times.value = s.sync_times || "03:00,09:00,21:00";
        form.sync_jitter.value = s.sync_jitter || "600";

        form.write_metadata.checked = s.write_metadata === "true";
        form.write_lyric.checked = s.write_lyric === "true";
        form.filename_include_album.checked = s.filename_include_album !== "false";
        form.overwrite_existing.checked = s.overwrite_existing === "true";
        form.existing_file_policy.value = s.existing_file_policy || "smart";
        form.delete_old_on_upgrade.checked = s.delete_old_on_upgrade !== "false";
        form.auto_sync_enabled.checked = s.auto_sync_enabled === "true";
    } catch (e) {
        showToast(e.message, "错误");
    }
}

// 保存设置
document.getElementById("settings-form").addEventListener("submit", async function(e) {
    e.preventDefault();
    const form = this;
    const payload = {
        web_port: form.web_port.value.trim(),
        ncm_api_port: form.ncm_api_port.value.trim(),
        ncm_api_auto_start: form.ncm_api_auto_start.checked ? "true" : "false",
        use_custom_api_url: form.use_custom_api_url.checked ? "true" : "false",
        custom_api_url: form.use_custom_api_url.checked ? form.custom_api_url.value.trim() : "",
        qq_api_port: form.qq_api_port.value.trim(),
        qq_api_auto_start: form.qq_api_auto_start.checked ? "true" : "false",
        use_custom_qq_api_url: form.use_custom_qq_api_url.checked ? "true" : "false",
        qq_api_base_url: form.use_custom_qq_api_url.checked ? form.qq_api_base_url.value.trim() : "",
        kugou_api_port: form.kugou_api_port.value.trim(),
        kugou_api_auto_start: form.kugou_api_auto_start.checked ? "true" : "false",
        use_custom_kugou_api_url: form.use_custom_kugou_api_url.checked ? "true" : "false",
        kugou_api_base_url: form.use_custom_kugou_api_url.checked ? form.kugou_api_base_url.value.trim() : "",
        output_dir: form.output_dir.value.trim(),
        path_template: form.path_template_preset.value === "__custom__"
            ? form.path_template.value.trim()
            : form.path_template_preset.value,
        filename_template: form.filename_template_preset.value === "__custom__"
            ? form.filename_template.value.trim()
            : form.filename_template_preset.value,
        apple_api_auto_start: form.apple_api_auto_start.checked ? "true" : "false",
        apple_api_port: form.apple_api_port.value.trim(),
        apple_storefront: form.apple_storefront.value.trim(),
        apple_lossless_format: form.apple_lossless_format.value,
        apple_quality_priority: form.apple_quality_priority.value.trim(),
        apple_cache_dir: form.apple_cache_dir.value.trim(),
        level_netease: form.level_netease.value,
        level_qq: form.level_qq.value,
        level_kugou: form.level_kugou.value,
        enable_quality_fallback: form.enable_quality_fallback.checked ? "true" : "false",
        max_retries: form.max_retries.value,
        default_playlist_limit: form.default_playlist_limit.value,
        exclude_keywords: form.exclude_keywords.value.trim(),
        // 收集 checkbox 选中项拼接为逗号分隔字符串
        exclude_scope: [
            form.scope_playlist.checked ? "playlist" : "",
            form.scope_search.checked ? "search" : "",
        ].filter(Boolean).join(","),
        hourly_limit_per_account: form.hourly_limit_per_account.value,
        download_mode: form.download_mode.value,
        prefer_non_vip: form.prefer_non_vip.checked ? "true" : "false",
        sync_times: form.sync_times.value.trim(),
        sync_jitter: form.sync_jitter.value,
        write_metadata: form.write_metadata.checked ? "true" : "false",
        write_lyric: form.write_lyric.checked ? "true" : "false",
        filename_include_album: form.filename_include_album.checked ? "true" : "false",
        overwrite_existing: form.overwrite_existing.checked ? "true" : "false",
        existing_file_policy: form.existing_file_policy.value,
        delete_old_on_upgrade: form.delete_old_on_upgrade.checked ? "true" : "false",
        auto_sync_enabled: form.auto_sync_enabled.checked ? "true" : "false",
    };

    try {
        const data = await api("/api/settings", {
            method: "PUT",
            body: JSON.stringify(payload),
        });
        showToast(data.msg, "成功");
        loadSettings();
        refreshNcmStatus();  // 端口修改后自动重启完成，立即刷新状态显示
        refreshQqStatus();
        refreshKugouStatus();
        refreshAppleStatus();
    } catch (e) {
        showToast(e.message, "错误");
    }
});

// 分类路径模板：选「自定义…」时启用文本框，选预设时回填并禁用
function togglePathTemplateInput() {
    const preset = document.getElementById("path-template-preset");
    const custom = document.getElementById("path-template-custom");
    if (!preset || !custom) return;
    const isCustom = preset.value === "__custom__";
    custom.classList.toggle("d-none", !isCustom);
    custom.disabled = !isCustom;
    if (!isCustom) custom.value = preset.value;
}

document.getElementById("path-template-preset").addEventListener("change", togglePathTemplateInput);

// 落盘路径实时预览：按当前分类路径模板与文件名规则，用两首示例歌曲
// 展示最终保存位置（仅界面提示，不参与后端校验；与后端渲染规则保持一致）
const PATH_PREVIEW_SAMPLES = [
    { artist: "周杰伦", artists: "周杰伦", album: "叶惠美", title: "晴天", year: "2003", platform: "qq", quality: "lossless", playlist: "我喜欢的音乐" },
    { artist: "陈奕迅", artists: "陈奕迅", album: "", title: "十年", year: "2003", platform: "netease", quality: "lossless", playlist: "我喜欢的音乐" },
];

function previewPathSegments(template, ctx) {
    const tpl = String(template || "").trim();
    if (tpl === "__flat__") return [];
    const out = [];
    for (const rawSeg of tpl.split("/")) {
        const names = [...rawSeg.matchAll(/\{([^{}]*)\}/g)].map(m => m[1]);
        if (names.some(n => !String(ctx[n] ?? "").trim())) continue;
        const raw = rawSeg.replace(/\{([^{}]*)\}/g, (_, n) => String(ctx[n] ?? "")).trim();
        if (!raw || raw === "." || raw === "..") continue;
        out.push(raw);
    }
    return out.length ? out : [ctx.artist || "群星"];
}

function currentPathTemplateValue() {
    const preset = document.getElementById("path-template-preset");
    const custom = document.getElementById("path-template-custom");
    if (!preset) return "{artist}";
    if (preset.value === "__custom__") return (custom ? custom.value : "").trim() || "{artist}";
    return preset.value;
}

function currentFilenameTemplateValue() {
    const preset = document.getElementById("filename-template-preset");
    const custom = document.getElementById("filename-template-custom");
    if (!preset) return "";
    if (preset.value === "__custom__") return (custom ? custom.value : "").trim();
    return preset.value;
}

function escapeRegExp(s) {
    return String(s).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

// 文件名模板预览：与后端 core/filename_template.py 同规则的简化实现，仅用于示例展示
function previewFilename(template, ctx, ext) {
    const tpl = String(template || "").trim();
    if (!tpl) return "";
    let work = tpl;
    for (const pair of [["[", "]"], ["(", ")"], ["（", "）"], ["【", "】"]]) {
        const left = pair[0], right = pair[1];
        const re = new RegExp(escapeRegExp(left) + "([^" + escapeRegExp(left) + escapeRegExp(right) + "]*)" + escapeRegExp(right), "g");
        work = work.replace(re, function(m, inner) {
            const names = [...inner.matchAll(/\{([^{}]*)\}/g)].map(x => x[1]);
            return names.length && names.some(n => !String(ctx[n] ?? "").trim()) ? "" : m;
        });
    }
    let s = work.replace(/\{([^{}]*)\}/g, (_, n) => String(ctx[n] ?? ""));
    s = s.replace(/\s+/g, " ").trim();
    s = s.replace(/[\[\(（【]\s*[\]\)）】]/g, "");
    s = s.replace(/(\s*)([-–—_|·,，、])(?:\s*[-–—_|·,，、])+(\s*)/g, (m, a, sep, b) => (a || "") + sep + (b || ""));
    s = s.replace(/\s+/g, " ").trim();
    s = s.replace(/^[\s\-–—_|·,，、]+|[\s\-–—_|·,，、]+$/g, "").trim();
    if (!s) return "";
    return s + "." + String(ext || "flac").replace(/^\./, "").toLowerCase();
}

function updateFilenameTemplateHints() {
    const tpl = currentFilenameTemplateValue();
    const form = document.getElementById("settings-form");
    const warn = document.getElementById("filename-template-warning");
    const includeAlbum = form ? form.elements["filename_include_album"] : null;
    if (warn) warn.classList.toggle("d-none", !tpl || tpl.includes("{album}"));
    if (includeAlbum) {
        includeAlbum.disabled = !!tpl;
        const check = includeAlbum.closest(".form-check");
        const label = check ? check.querySelector("label") : null;
        if (label) {
            label.textContent = tpl
                ? "文件名包含专辑（已使用文件名模板，此开关不生效）"
                : "文件名包含专辑（歌手 - 歌名 [专辑].ext，区分同名不同版本）";
        }
    }
}

function toggleFilenameTemplateInput() {
    const preset = document.getElementById("filename-template-preset");
    const custom = document.getElementById("filename-template-custom");
    if (!preset || !custom) return;
    const isCustom = preset.value === "__custom__";
    custom.classList.toggle("d-none", !isCustom);
    custom.disabled = !isCustom;
    if (!isCustom) custom.value = preset.value;
    updateFilenameTemplateHints();
    updatePathPreview();
}

function updatePathPreview() {
    const box = document.getElementById("path-template-preview");
    if (!box) return;
    const form = document.getElementById("settings-form");
    const base = (form && form.output_dir ? form.output_dir.value.trim() : "") || "downloads";
    const template = currentPathTemplateValue();
    const fnTemplate = currentFilenameTemplateValue();
    const includeAlbum = !(form && form.filename_include_album && !form.filename_include_album.checked);
    box.textContent = "";
    const caption = document.createElement("div");
    caption.className = "text-muted";
    caption.textContent = "落盘路径预览（示例）：";
    box.appendChild(caption);
    for (const sample of PATH_PREVIEW_SAMPLES) {
        const segs = previewPathSegments(template, sample);
        let fname = previewFilename(fnTemplate, sample, "flac");
        if (!fname) {
            fname = `${sample.artists} - ${sample.title}`;
            if (includeAlbum && sample.album) fname += ` [${sample.album}]`;
            fname += ".flac";
        }
        const line = document.createElement("div");
        line.className = "font-monospace";
        line.textContent = [base, ...segs, fname].join("/").replace(/\/+/g, "/");
        box.appendChild(line);
    }
}

(function bindPathPreviewInputs() {
    const form = document.getElementById("settings-form");
    const targets = [
        document.getElementById("path-template-custom"),
        document.getElementById("filename-template-custom"),
        form ? form.elements["output_dir"] : null,
        form ? form.elements["filename_include_album"] : null,
    ];
    targets.forEach(function(el) {
        if (!el) return;
        el.addEventListener("input", updatePathPreview);
        el.addEventListener("change", updatePathPreview);
    });
})();
document.getElementById("path-template-preset").addEventListener("change", updatePathPreview);
document.getElementById("filename-template-preset").addEventListener("change", toggleFilenameTemplateInput);
document.getElementById("filename-template-custom").addEventListener("input", function() {
    updateFilenameTemplateHints();
    updatePathPreview();
});

// 自定义URL切换
function toggleCustomUrl() {
    const useCustom = document.getElementById("use-custom-api-url").checked;
    const customInput = document.getElementById("custom-api-url-input");
    const builtinSection = document.getElementById("ncm-builtin-section");

    if (useCustom) {
        customInput.disabled = false;
        customInput.required = true;
        customInput.focus();
        builtinSection.style.opacity = "0.5";
        builtinSection.style.pointerEvents = "none";
    } else {
        customInput.disabled = true;
        customInput.required = false;
        customInput.value = "";
        builtinSection.style.opacity = "";
        builtinSection.style.pointerEvents = "";
    }
}

document.getElementById("use-custom-api-url").addEventListener("change", toggleCustomUrl);

// QQ音乐自定义URL切换
function toggleCustomQqUrl() {
    const useCustom = document.getElementById("use-custom-qq-api-url").checked;
    const customInput = document.getElementById("qq-api-url-input");
    const builtinSection = document.getElementById("qq-builtin-section");

    if (useCustom) {
        customInput.disabled = false;
        customInput.required = true;
        customInput.focus();
        builtinSection.style.opacity = "0.5";
        builtinSection.style.pointerEvents = "none";
    } else {
        customInput.disabled = true;
        customInput.required = false;
        customInput.value = "";
        builtinSection.style.opacity = "";
        builtinSection.style.pointerEvents = "";
    }
}

document.getElementById("use-custom-qq-api-url").addEventListener("change", toggleCustomQqUrl);

// 酷狗音乐自定义URL切换
function toggleCustomKugouUrl() {
    const useCustom = document.getElementById("use-custom-kugou-api-url").checked;
    const customInput = document.getElementById("kugou-api-url-input");
    const builtinSection = document.getElementById("kugou-builtin-section");

    if (useCustom) {
        customInput.disabled = false;
        customInput.required = true;
        customInput.focus();
        builtinSection.style.opacity = "0.5";
        builtinSection.style.pointerEvents = "none";
    } else {
        customInput.disabled = true;
        customInput.required = false;
        customInput.value = "";
        builtinSection.style.opacity = "";
        builtinSection.style.pointerEvents = "";
    }
}

document.getElementById("use-custom-kugou-api-url").addEventListener("change", toggleCustomKugouUrl);

// 初始化
loadSettings();

// ======================================================================
// 网易云API服务状态轮询与启停
// ======================================================================
const ncmStatusBadge = document.getElementById("ncm-status-badge");
const ncmStatusDetail = document.getElementById("ncm-status-detail");

function renderNcmStatus(data) {
    // 自定义URL模式下显示特殊状态
    const useCustom = document.getElementById("use-custom-api-url").checked;
    const portInput = document.querySelector('[name="ncm_api_port"]');
    if (useCustom) {
        ncmStatusBadge.className = "badge bg-info";
        ncmStatusBadge.textContent = "自定义URL";
        ncmStatusDetail.textContent = "当前使用自定义API服务URL，内置服务已禁用";
        return;
    }
    if (!data) {
        ncmStatusBadge.className = "badge bg-secondary";
        ncmStatusBadge.textContent = "未知";
        ncmStatusDetail.textContent = "";
        return;
    }
    if (data.running) {
        ncmStatusBadge.className = "badge bg-success";
        ncmStatusBadge.textContent = "运行中";
        // 运行中禁止修改端口
        portInput.disabled = true;
        portInput.title = "请先停止API服务再修改端口";
    } else {
        ncmStatusBadge.className = "badge bg-danger";
        ncmStatusBadge.textContent = "已停止";
        // 停止后允许修改端口
        portInput.disabled = false;
        portInput.title = "";
    }
    const parts = [];
    if (data.port) parts.push(`端口 ${data.port}`);
    if (data.preferred_port && data.preferred_port !== data.port) parts.push(`配置端口 ${data.preferred_port}`);
    if (data.pid) parts.push(`PID ${data.pid}`);
    if (data.bin_exists === false) parts.push("未找到二进制");
    ncmStatusDetail.textContent = parts.join(" · ");
}

async function refreshNcmStatus() {
    try {
        const resp = await api("/api/ncm/status", { timeout: 5000 });
        renderNcmStatus(resp.data);
    } catch (e) {
        // 轮询失败保持上次状态即可，不打断操作
    }
}

document.getElementById("btn-ncm-start").addEventListener("click", async function() {
    const useCustom = document.getElementById("use-custom-api-url").checked;
    if (useCustom) {
        showToast("自定义URL模式下不可操作内置服务", "提示");
        return;
    }
    const btn = this;
    btn.disabled = true;
    ncmStatusBadge.className = "badge bg-warning";
    ncmStatusBadge.textContent = "启动中";
    try {
        // 首次启动最长可达 60s，覆盖默认 15s 超时
        const resp = await api("/api/ncm/start", { method: "POST", timeout: 70000 });
        showToast(resp.msg, "成功");
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        btn.disabled = false;
        refreshNcmStatus();
    }
});

document.getElementById("btn-ncm-stop").addEventListener("click", async function() {
    const useCustom = document.getElementById("use-custom-api-url").checked;
    if (useCustom) {
        showToast("自定义URL模式下不可操作内置服务", "提示");
        return;
    }
    const btn = this;
    btn.disabled = true;
    try {
        const resp = await api("/api/ncm/stop", { method: "POST" });
        showToast(resp.msg, "成功");
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        btn.disabled = false;
        refreshNcmStatus();
    }
});

// 3s 轮询状态（页面在后台时不发无谓请求）
refreshNcmStatus();
setInterval(() => {
    if (document.hidden) return;
    refreshNcmStatus();
}, 3000);

// ======================================================================
// QQ音乐API服务状态轮询与启停
// ======================================================================
const qqStatusBadge = document.getElementById("qq-status-badge");
const qqStatusDetail = document.getElementById("qq-status-detail");

function renderQqStatus(data) {
    // 自定义URL模式下显示特殊状态
    const useCustom = document.getElementById("use-custom-qq-api-url").checked;
    const portInput = document.querySelector('[name="qq_api_port"]');
    if (useCustom) {
        qqStatusBadge.className = "badge bg-info";
        qqStatusBadge.textContent = "自定义URL";
        qqStatusDetail.textContent = "当前使用自定义API服务URL，内置服务已禁用";
        return;
    }
    if (!data) {
        qqStatusBadge.className = "badge bg-secondary";
        qqStatusBadge.textContent = "未知";
        qqStatusDetail.textContent = "";
        return;
    }
    if (data.running) {
        qqStatusBadge.className = "badge bg-success";
        qqStatusBadge.textContent = "运行中";
        // 运行中禁止修改端口
        portInput.disabled = true;
        portInput.title = "请先停止API服务再修改端口";
    } else {
        qqStatusBadge.className = "badge bg-danger";
        qqStatusBadge.textContent = "已停止";
        // 停止后允许修改端口
        portInput.disabled = false;
        portInput.title = "";
    }
    const parts = [];
    if (data.port) parts.push(`端口 ${data.port}`);
    if (data.preferred_port && data.preferred_port !== data.port) parts.push(`配置端口 ${data.preferred_port}`);
    if (data.pid) parts.push(`PID ${data.pid}`);
    if (data.bin_exists === false) parts.push("未找到二进制");
    qqStatusDetail.textContent = parts.join(" · ");
}

async function refreshQqStatus() {
    try {
        const resp = await api("/api/qq/status", { timeout: 5000 });
        renderQqStatus(resp.data);
    } catch (e) {
        // 轮询失败保持上次状态即可，不打断操作
    }
}

document.getElementById("btn-qq-start").addEventListener("click", async function() {
    const useCustom = document.getElementById("use-custom-qq-api-url").checked;
    if (useCustom) {
        showToast("自定义URL模式下不可操作内置服务", "提示");
        return;
    }
    const btn = this;
    btn.disabled = true;
    qqStatusBadge.className = "badge bg-warning";
    qqStatusBadge.textContent = "启动中";
    try {
        // 首次启动需自解压，最长可达 60s，覆盖默认 15s 超时
        const resp = await api("/api/qq/start", { method: "POST", timeout: 70000 });
        showToast(resp.msg, "成功");
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        btn.disabled = false;
        refreshQqStatus();
    }
});

document.getElementById("btn-qq-stop").addEventListener("click", async function() {
    const useCustom = document.getElementById("use-custom-qq-api-url").checked;
    if (useCustom) {
        showToast("自定义URL模式下不可操作内置服务", "提示");
        return;
    }
    const btn = this;
    btn.disabled = true;
    try {
        const resp = await api("/api/qq/stop", { method: "POST" });
        showToast(resp.msg, "成功");
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        btn.disabled = false;
        refreshQqStatus();
    }
});

// 3s 轮询状态（页面在后台时不发无谓请求）
refreshQqStatus();
setInterval(() => {
    if (document.hidden) return;
    refreshQqStatus();
}, 3000);

// ======================================================================
// 酷狗音乐API服务状态轮询与启停
// ======================================================================
const kugouStatusBadge = document.getElementById("kugou-status-badge");
const kugouStatusDetail = document.getElementById("kugou-status-detail");

function renderKugouStatus(data) {
    // 自定义URL模式下显示特殊状态
    const useCustom = document.getElementById("use-custom-kugou-api-url").checked;
    const portInput = document.querySelector('[name="kugou_api_port"]');
    if (useCustom) {
        kugouStatusBadge.className = "badge bg-info";
        kugouStatusBadge.textContent = "自定义URL";
        kugouStatusDetail.textContent = "当前使用自定义API服务URL，内置服务已禁用";
        return;
    }
    if (!data) {
        kugouStatusBadge.className = "badge bg-secondary";
        kugouStatusBadge.textContent = "未知";
        kugouStatusDetail.textContent = "";
        return;
    }
    if (data.running) {
        kugouStatusBadge.className = "badge bg-success";
        kugouStatusBadge.textContent = "运行中";
        // 运行中禁止修改端口
        portInput.disabled = true;
        portInput.title = "请先停止API服务再修改端口";
    } else {
        kugouStatusBadge.className = "badge bg-danger";
        kugouStatusBadge.textContent = "已停止";
        // 停止后允许修改端口
        portInput.disabled = false;
        portInput.title = "";
    }
    const parts = [];
    if (data.port) parts.push(`端口 ${data.port}`);
    if (data.preferred_port && data.preferred_port !== data.port) parts.push(`配置端口 ${data.preferred_port}`);
    if (data.pid) parts.push(`PID ${data.pid}`);
    if (data.bin_exists === false) parts.push("未找到二进制");
    kugouStatusDetail.textContent = parts.join(" · ");
}

async function refreshKugouStatus() {
    try {
        const resp = await api("/api/kugou/status", { timeout: 5000 });
        renderKugouStatus(resp.data);
    } catch (e) {
        // 轮询失败保持上次状态即可，不打断操作
    }
}

document.getElementById("btn-kugou-start").addEventListener("click", async function() {
    const useCustom = document.getElementById("use-custom-kugou-api-url").checked;
    if (useCustom) {
        showToast("自定义URL模式下不可操作内置服务", "提示");
        return;
    }
    const btn = this;
    btn.disabled = true;
    kugouStatusBadge.className = "badge bg-warning";
    kugouStatusBadge.textContent = "启动中";
    try {
        // 首次启动最长可达 60s，覆盖默认 15s 超时
        const resp = await api("/api/kugou/start", { method: "POST", timeout: 70000 });
        showToast(resp.msg, "成功");
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        btn.disabled = false;
        refreshKugouStatus();
    }
});

document.getElementById("btn-kugou-stop").addEventListener("click", async function() {
    const useCustom = document.getElementById("use-custom-kugou-api-url").checked;
    if (useCustom) {
        showToast("自定义URL模式下不可操作内置服务", "提示");
        return;
    }
    const btn = this;
    btn.disabled = true;
    try {
        const resp = await api("/api/kugou/stop", { method: "POST" });
        showToast(resp.msg, "成功");
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        btn.disabled = false;
        refreshKugouStatus();
    }
});

// 3s 轮询状态（页面在后台时不发无谓请求）
refreshKugouStatus();
setInterval(() => {
    if (document.hidden) return;
    refreshKugouStatus();
}, 3000);


// ======================================================================
// Apple Music（AMDL）状态轮询与启停（登录与账号管理在账号管理页）
// ======================================================================
const appleStatusBadge = document.getElementById("apple-status-badge");
const appleStatusDetail = document.getElementById("apple-status-detail");

function renderAppleStatus(data) {
    if (!appleStatusBadge || !appleStatusDetail) return;
    const portInput = document.querySelector('[name="apple_api_port"]');
    if (!data) {
        appleStatusBadge.className = "badge bg-secondary";
        appleStatusBadge.textContent = "未知";
        appleStatusDetail.textContent = "";
        return;
    }
    const br = data.bridge || {};
    if (br.running && data.healthy) {
        appleStatusBadge.className = "badge bg-success";
        appleStatusBadge.textContent = "运行中";
    } else if (br.running) {
        appleStatusBadge.className = "badge bg-warning";
        appleStatusBadge.textContent = "未就绪";
    } else {
        appleStatusBadge.className = "badge bg-danger";
        appleStatusBadge.textContent = "已停止";
    }
    // 运行中禁止修改端口（与 renderNcmStatus 同款）
    if (portInput) {
        if (br.running) {
            portInput.disabled = true;
            portInput.title = "请先停止 Apple 服务再修改端口";
        } else {
            portInput.disabled = false;
            portInput.title = "";
        }
    }
    const parts = [];
    if (data.version) parts.push(`版本 ${data.version}`);
    if (br.port) parts.push(`端口 ${br.port}`);
    parts.push(`区域 ${data.default_storefront || "cn"}`);
    if (data.logged_in) {
        const regs = Array.isArray(data.regions) && data.regions.length
            ? `（${data.regions.join(" / ")}）` : "";
        parts.push(`已登录${regs}`);
    } else {
        parts.push("未登录");
    }
    if (br.bin_exists === false) parts.push("未找到二进制");
    if (data.error) parts.push(data.error);
    if (br.config_error) parts.push(`配置下发: ${br.config_error}`);
    appleStatusDetail.textContent = parts.join(" · ");
}

async function refreshAppleStatus() {
    if (!appleStatusBadge) return;
    try {
        const resp = await api("/api/apple/status", { timeout: 5000 });
        renderAppleStatus(resp.data);
    } catch (e) {
        // 轮询失败保持上次状态
    }
}

// 启停按钮（仅管理员模板渲染；非管理员无此元素）
const btnAppleStart = document.getElementById("btn-apple-start");
if (btnAppleStart) {
    btnAppleStart.addEventListener("click", async function() {
        const btn = this;
        btn.disabled = true;
        appleStatusBadge.className = "badge bg-warning";
        appleStatusBadge.textContent = "启动中";
        try {
            // 首次启动最长可达 60s，覆盖默认 15s 超时
            const resp = await api("/api/apple/start", { method: "POST", timeout: 70000 });
            showToast(resp.msg, "成功");
        } catch (e) {
            showToast(e.message, "错误");
        } finally {
            btn.disabled = false;
            refreshAppleStatus();
        }
    });
}
const btnAppleStop = document.getElementById("btn-apple-stop");
if (btnAppleStop) {
    btnAppleStop.addEventListener("click", async function() {
        const btn = this;
        btn.disabled = true;
        try {
            const resp = await api("/api/apple/stop", { method: "POST" });
            showToast(resp.msg, "成功");
        } catch (e) {
            showToast(e.message, "错误");
        } finally {
            btn.disabled = false;
            refreshAppleStatus();
        }
    });
}

refreshAppleStatus();
setInterval(() => {
    if (document.hidden) return;
    refreshAppleStatus();
}, 3000);
