// 全局工具函数

// 显示 toast 提示
function showToast(msg, title = "提示") {
    const toastEl = document.getElementById("global-toast");
    document.getElementById("toast-title").textContent = title;
    document.getElementById("toast-body").textContent = msg;
    const toast = bootstrap.Toast.getOrCreateInstance(toastEl, { delay: 3000 });
    toast.show();
}

// 中止（AbortController）统一文案：调用方靠它区分「超时」与真实网络/业务错误
const API_TIMEOUT_MSG = "请求超时，请检查网络或服务状态";

// 是否为 api() 的超时中止（而非上游/业务错误）；同步类长请求据此改写提示
function isTimeoutError(e) {
    return !!e && e.message === API_TIMEOUT_MSG;
}

// API 请求封装（默认 15 秒超时，401 自动跳转登录；options.timeout 可覆盖）
async function api(url, options = {}) {
    // 统一网关模式拼接前缀（window.APP_BASE 由 base.html 注入；普通模式为空串）
    const base = window.APP_BASE || "";
    const fullUrl = url.startsWith("/") ? base + url : url;
    const controller = new AbortController();
    const timeoutMs = options.timeout || 15000;
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    const isForm = typeof FormData !== "undefined" && options.body instanceof FormData;
    try {
        const fetchOpts = { ...options, signal: controller.signal };
        if (isForm) {
            // FormData 由浏览器自动带 boundary，不能手写 Content-Type
            const h = new Headers(options.headers || {});
            h.delete("Content-Type");
            fetchOpts.headers = h;
        } else {
            fetchOpts.headers = { "Content-Type": "application/json", ...(options.headers || {}) };
        }
        const resp = await fetch(fullUrl, fetchOpts);
        // 401 未登录：跳转登录页
        if (resp.status === 401) {
            window.location.href = base + "/login";
            return new Promise(() => {});  // 永不 resolve，避免后续逻辑报错
        }
        // 403 无权限：先识别"首登强制改密"拦截（后端带 must_change_password
        // 标记），跳改密页；其余按普通无权限抛错
        if (resp.status === 403) {
            let body403 = {};
            try { body403 = await resp.json(); } catch (_) {}
            if (body403.must_change_password) {
                window.location.href = base + "/change_password";
                return new Promise(() => {});  // 跳转后不 resolve，避免后续逻辑报错
            }
            throw new Error(body403.msg || "无权限执行此操作");
        }
        // 非 2xx：后端异常页（如 HTML 500）在此拦截。
        // 否则 resp.json() 抛 SyntaxError 掩盖真实原因；且若 5xx 恰好返回
        // {"code":0,...} 形状的 body 还会被误判为成功
        if (!resp.ok) {
            let detail = "";
            try { detail = (await resp.json()).msg || ""; } catch (_) {}
            throw new Error(detail || `服务异常 (HTTP ${resp.status})`);
        }
        const data = await resp.json();
        // 业务层 401 也跳转登录（兼容后端返回 200+code:401 的情况）
        if (data.code === 401) {
            window.location.href = base + "/login";
            return new Promise(() => {});
        }
        if (data.code !== 0) {
            const err = new Error(data.msg || "请求失败");
            err.data = data;      // 供调用方读取 reason_code 等附加字段
            throw err;
        }
        return data;
    } catch (e) {
        if (e.name === "AbortError") {
            throw new Error(API_TIMEOUT_MSG);
        }
        throw e;
    } finally {
        clearTimeout(timer);
    }
}

// 简单 HTML 转义（防 XSS）
// app.js 经 base.html 先于各页脚本加载，全局可用（页内不再各自定义）
function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

// 文件大小格式化
function formatSize(bytes) {
    if (!bytes) return "--";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    if (bytes < 1024 * 1024 * 1024) return (bytes / 1024 / 1024).toFixed(1) + " MB";
    return (bytes / 1024 / 1024 / 1024).toFixed(2) + " GB";
}

// 时长格式化
function formatDuration(ms) {
    if (!ms) return "--";
    const s = Math.floor(ms / 1000);
    const m = Math.floor(s / 60);
    return m + ":" + String(s % 60).padStart(2, "0");
}

// 状态徽章
function statusBadge(status) {
    const map = {
        success: '<span class="badge bg-success">成功</span>',
        failed: '<span class="badge bg-danger">失败</span>',
        skipped: '<span class="badge bg-secondary">已下载</span>',
        pending: '<span class="badge bg-warning">等待中</span>',
        downloading: '<span class="badge bg-primary">下载中</span>',
        paused: '<span class="badge bg-secondary">已暂停</span>',
        done: '<span class="badge bg-success">完成</span>',
    };
    return map[status] || '<span class="badge bg-secondary">' + status + '</span>';
}

// 更新同步指示器
function updateSyncIndicator(active) {
    const el = document.getElementById("sync-indicator");
    if (!el) return;
    if (active) {
        el.innerHTML = '<span class="badge bg-success sync-active">下载中...</span>';
    } else {
        el.innerHTML = '<span class="badge bg-secondary">空闲</span>';
    }
}

// ============================================================
// 全局下载状态轮询（所有页面通用，全站唯一的 /api/tasks/status 轮询器）
// ============================================================
// 任何页面都会显示导航栏的"下载中/空闲"指示器，因此轮询放在全局 app.js 中。
// 只请求轻量状态接口（响应体与在途任务数无关），结果同时以 deen:taskstatus
// 事件广播给订阅者（history.js 的「下载任务」页），避免两个轮询器并发请求。
let _taskStatusTimer = null;
let _taskStatusInterval = 2000;
let _refreshingTaskStatus = false;

async function refreshGlobalTaskStatus() {
    if (_refreshingTaskStatus) return;   // 防重入：服务端慢时请求不堆积
    _refreshingTaskStatus = true;
    try {
        const data = await api("/api/tasks/status");
        // 用服务端 has_active（存在未被暂停的在途任务）而非任务数量：
        // 「暂停全部」后任务仍在列表中，按数量判断会让导航栏恒显"下载中"，
        // 与用户刚点下的暂停语义冲突。判定逻辑放服务端可避免与后端语义漂移
        updateSyncIndicator(!!data.has_active);
        document.dispatchEvent(new CustomEvent("deen:taskstatus", { detail: data }));
    } catch (e) {
        // 静默失败：指示器是辅助信息，不应弹错提示
        console.error("刷新任务状态失败:", e);
    } finally {
        _refreshingTaskStatus = false;
    }
}

// 调整轮询间隔（任务子标签可见时 1s，其余页面 2s）。全站只保留这一个
// /api/tasks/status 轮询器；同值重复调用不重建，避免无谓的定时器抖动
function setTaskStatusInterval(ms) {
    const next = (typeof ms === "number" && ms > 0) ? ms : 2000;
    if (_taskStatusTimer !== null && next === _taskStatusInterval) return;
    _taskStatusInterval = next;
    if (_taskStatusTimer !== null) clearInterval(_taskStatusTimer);
    _taskStatusTimer = setInterval(() => {
        if (document.hidden) return;     // 页面在后台时不发无谓请求
        refreshGlobalTaskStatus();
    }, _taskStatusInterval);
}

// DOM 就绪后启动轮询（兼容已加载完和未加载完两种情况）
function startGlobalStatusPolling() {
    // 立即刷新一次，避免页面初始的"加载中..."停留过久
    refreshGlobalTaskStatus();
    // 页面脚本（history.js）可能已按子标签设过间隔，此时不覆盖
    if (_taskStatusTimer === null) setTaskStatusInterval(2000);
}

if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", startGlobalStatusPolling);
} else {
    startGlobalStatusPolling();
}
