// 弹窗公告（0.9.1）
//
// 拉取服务端已判定的「最新一期」公告并渲染（是否展示由服务端判定，前端不实现
// 第二套日期逻辑）。「每次登录只弹一次」也由服务端 session 控制，前端无状态。
//
// 交互约定（0.9.1 交互调整）：
//   1. 唯一出口是 footer 的「知道了」——遮罩(static) / ESC / × 均不可关闭；
//   2. 「不再显示此广告」checkbox 只记录意图，点「知道了」时才提交；
//      提交成功/失败都关闭弹窗（不能被网络问题卡住）；
//   3. 总览页【查看最新公告】走 force=1，绕过已读与本次登录已展示标记；
//   4. 弹窗右上角【获取最新公告】重新抓取源站（所有登录用户），服务端全局
//      60s 节流；前端同一冷却窗口内禁用按钮、不发起新请求（服务端为最终权威）。
//
// 安全边界：
//   1. 全站唯一一处 innerHTML，且必须先经 DOMPurify 白名单清洗；
//   2. 链接再过 https + host 白名单（白名单由服务端按公告源 URL 推导后随接口下发）；
//   3. 图片、iframe、script、style 等标签一律剥离。

const ANN_LEVELS = ["info", "warning", "danger"];
// 【获取最新公告】冷却（与服务端 MANUAL_REFRESH_INTERVAL_SECONDS 同口径）
const ANN_REFRESH_COOLDOWN_MS = 60000;

// 刷新按钮状态（仅本页生命周期内的 UI 冷却；跨页/跨标签由服务端 429 兜底）
let annRefreshUntil = 0;        // 冷却截止时间戳（ms）
let annRefreshTimer = null;     // UI 倒计时定时器（只刷新文案，不发请求）
let annRefreshLoading = false;  // 请求进行中
let annCurrentData = null;      // 当前弹窗展示的数据（用于比较是否有变化）

const ANN_PURIFY_CONFIG = {
    ALLOWED_TAGS: ["h2", "h3", "h4", "p", "br", "hr", "strong", "em", "del",
                   "code", "pre", "blockquote", "ul", "ol", "li",
                   "table", "thead", "tbody", "tr", "th", "td", "a"],
    ALLOWED_ATTR: ["href", "title"],
    FORBID_TAGS: ["img", "iframe", "object", "embed", "form", "input",
                  "style", "script", "svg", "math"],
    ALLOWED_URI_REGEXP: /^https?:\/\//i,
};

// Markdown → 安全 HTML；marked / DOMPurify 缺失或渲染异常时返回 null（走纯文本兜底）
function annRenderMarkdown(md) {
    if (typeof marked === "undefined" || typeof DOMPurify === "undefined") {
        return null;
    }
    let html;
    try {
        html = marked.parse(md, { gfm: true, breaks: true });
    } catch (e) {
        console.warn("公告 Markdown 渲染失败:", e);
        return null;
    }
    return DOMPurify.sanitize(html, ANN_PURIFY_CONFIG);
}

// 链接二次校验：非 https 或 host 不在白名单 → 降级为纯文本（保留文字）
function annSanitizeLinks(container, allowedHosts) {
    const hosts = (allowedHosts || []).map(function (h) {
        return String(h).toLowerCase();
    });
    container.querySelectorAll("a[href]").forEach(function (a) {
        let url;
        try {
            url = new URL(a.getAttribute("href"), window.location.origin);
        } catch (e) {
            annUnlink(a);
            return;
        }
        if (url.protocol !== "https:" || hosts.indexOf(url.hostname.toLowerCase()) < 0) {
            annUnlink(a);
            return;
        }
        a.setAttribute("target", "_blank");
        a.setAttribute("rel", "noopener noreferrer");
    });
}

function annUnlink(a) {
    const span = document.createElement("span");
    span.textContent = a.textContent;
    a.replaceWith(span);
}

// 登录后首次加载即拉取（无延迟）；是否展示由服务端 session 判定
async function annLoad() {
    const modalEl = document.getElementById("announcement-modal");
    if (!modalEl) {
        return;                       // 登录页/改密页无弹窗骨架
    }
    let data = null;
    try {
        const resp = await api("/api/announcement");
        data = resp && resp.data;
    } catch (e) {
        console.warn("获取公告失败:", e);   // 静默失败，不打扰用户
        return;
    }
    if (!data || !data.date) {
        return;
    }
    annShow(modalEl, data);
}

// 总览页【查看最新公告】：force=1 绕过已读与本次登录已展示标记
async function annOpenLatest() {
    const modalEl = document.getElementById("announcement-modal");
    if (!modalEl) {
        return;
    }
    let data = null;
    try {
        const resp = await api("/api/announcement?force=1");
        data = resp && resp.data;
    } catch (e) {
        showToast("获取公告失败，请检查网络或服务状态", "错误");
        return;
    }
    if (!data || !data.date) {
        showToast("暂无最新公告", "提示");
        return;
    }
    annShow(modalEl, data);
}

function annRenderRefreshBtn() {
    const btn = document.getElementById("announcement-refresh-btn");
    if (!btn) {
        return;
    }
    const label = document.getElementById("announcement-refresh-label");
    if (annRefreshLoading) {
        btn.disabled = true;
        if (label) label.textContent = "获取中...";
        return;
    }
    const remain = annRefreshRemainSeconds();
    if (remain > 0) {
        btn.disabled = true;
        if (label) label.textContent = "获取最新公告 (" + remain + "s)";
    } else {
        btn.disabled = false;
        if (label) label.textContent = "获取最新公告";
    }
}

function annRefreshRemainSeconds() {
    return Math.max(0, Math.ceil((annRefreshUntil - Date.now()) / 1000));
}

// 冷却倒计时：1s 刷新一次文案（纯 UI，不产生网络请求），到 0 自动停表
function annStartRefreshCountdown() {
    annRenderRefreshBtn();
    if (annRefreshTimer) {
        clearInterval(annRefreshTimer);
        annRefreshTimer = null;
    }
    if (annRefreshRemainSeconds() <= 0) {
        return;
    }
    annRefreshTimer = setInterval(function () {
        if (annRefreshRemainSeconds() <= 0) {
            clearInterval(annRefreshTimer);
            annRefreshTimer = null;
        }
        annRenderRefreshBtn();
    }, 1000);
}

function annContentChanged(a, b) {
    if (!a || !b) {
        return true;
    }
    return (a.date || "") !== (b.date || "")
        || (a.title || "") !== (b.title || "")
        || (a.level || "") !== (b.level || "")
        || (a.markdown || "") !== (b.markdown || "");
}

// 点击【获取最新公告】：重新抓取源站（服务端全局 60s 节流）
async function annHandleRefresh() {
    if (Date.now() < annRefreshUntil) {
        return;                       // 冷却期内：不发任何请求（按钮本已禁用）
    }
    const modalEl = document.getElementById("announcement-modal");
    if (!modalEl) {
        return;
    }
    // 点击即进入冷却：失败/网络异常同样生效，保证 60s 内最多一次
    annRefreshUntil = Date.now() + ANN_REFRESH_COOLDOWN_MS;
    annRefreshLoading = true;
    annRenderRefreshBtn();
    let resp = null;
    try {
        resp = await api("/api/announcement/refresh", { method: "POST", timeout: 30000 });
    } catch (e) {
        // 429 节流 / 网络超时 / 服务异常：保留当前内容，本地重新冷却 60s（不早于服务端）
        annRefreshUntil = Date.now() + ANN_REFRESH_COOLDOWN_MS;
        annRefreshLoading = false;
        showToast((e && e.message) || "获取公告失败，请稍后重试", "错误");
        annStartRefreshCountdown();
        return;
    }
    annRefreshLoading = false;
    const data = resp && resp.data;
    if (!data || data.ok !== true) {
        showToast((resp && resp.msg) || "刷新失败，详见日志", "错误");
        annStartRefreshCountdown();
        return;
    }
    const ann = data.announcement;
    if (!ann || !ann.date) {
        showToast("未识别到有效公告", "提示");
        annStartRefreshCountdown();
        return;
    }
    if (annContentChanged(annCurrentData, ann)) {
        annShow(modalEl, ann);        // 重渲染（modal.show() 对已显示弹窗是 no-op）
        annResetNever();              // 成功且内容变化：checkbox 恢复默认未勾选可用
        showToast("已更新为最新公告", "成功");
    } else {
        showToast("已是最新公告", "提示");
    }
    annStartRefreshCountdown();
}

// 【获取最新公告】成功且内容变化后：checkbox 恢复「未勾选且可勾选」默认态
// （覆盖 annShow 按 data.dismissed=true 预设的「已勾选 + 禁用」）
function annResetNever() {
    const neverEl = document.getElementById("announcement-never");
    if (neverEl) {
        neverEl.checked = false;
        neverEl.disabled = false;
    }
}

function annBindRefreshButton() {
    const btn = document.getElementById("announcement-refresh-btn");
    if (!btn) {
        return;
    }
    btn.addEventListener("click", annHandleRefresh);
}

function annShow(modalEl, data) {
    const contentEl = document.getElementById("announcement-content");
    const titleEl = document.getElementById("announcement-title");
    const bodyEl = document.getElementById("announcement-body");
    const neverEl = document.getElementById("announcement-never");
    const okBtn = document.getElementById("announcement-ok");

    titleEl.textContent = data.title || "公告";

    const level = ANN_LEVELS.indexOf(data.level) >= 0 ? data.level : "info";
    contentEl.classList.remove("border-info", "border-warning", "border-danger");
    contentEl.classList.add("border-" + level);

    const html = annRenderMarkdown(data.markdown || "");
    if (html === null) {
        bodyEl.textContent = data.markdown || "";
        bodyEl.classList.add("ann-md-plain");
    } else {
        bodyEl.innerHTML = html;      // 唯一 innerHTML 出口（已 DOMPurify 清洗）
        bodyEl.classList.remove("ann-md-plain");
        annSanitizeLinks(bodyEl, data.allowed_hosts);
    }

    // 每次展示都重置为初始态，避免上一期的勾选/禁用残留
    // （checkbox 无 change 处理器：勾选只记意图，提交发生在「知道了」）
    neverEl.checked = false;
    neverEl.disabled = false;
    if (data.dismissed === true) {
        // 仅 force 场景可能为 true：已屏蔽则显示为已勾选且不可取消
        neverEl.checked = true;
        neverEl.disabled = true;
    }

    okBtn.disabled = false;
    annCurrentData = data;
    annRenderRefreshBtn();            // 重入（新一期）时保持/同步冷却态，不误恢复按钮

    const modal = bootstrap.Modal.getOrCreateInstance(modalEl);

    okBtn.onclick = async function () {
        // 先禁用防连点；唯一出口不能被网络问题卡住：无论成功失败都关闭
        okBtn.disabled = true;
        if (neverEl.checked && !neverEl.disabled) {
            try {
                await api("/api/announcement/dismiss", { method: "POST" });
                showToast("该公告不再显示", "成功");
            } catch (e) {
                showToast("设置失败，下次登录仍会显示此公告", "错误");
            }
        }
        modal.hide();
    };

    modal.show();
}

// 总览页按钮（仅 dashboard.html 存在该元素）
function annBindLatestButton() {
    const btn = document.getElementById("btn-show-announcement");
    if (!btn) {
        return;
    }
    btn.addEventListener("click", function () {
        annOpenLatest();
    });
}

function annInit() {
    annBindLatestButton();
    annBindRefreshButton();
    annLoad();
}

if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", annInit);
} else {
    annInit();
}
