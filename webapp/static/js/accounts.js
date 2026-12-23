// 账号管理页逻辑

// 当前选中的平台（'all' / 'netease' / 'qq' / 'kugou'）
let currentPlatform = "all";
// 全量账号缓存（用于 Tab 切换时过滤）
let allAccounts = [];

// 平台中文名映射
const PLATFORM_NAMES = { netease: "网易云", qq: "QQ音乐", kugou: "酷狗音乐", apple: "Apple Music" };
const PLATFORM_COLORS = { netease: "#C20C0C", qq: "#31C27C", kugou: "#0062FF", apple: "#1D1D1F" };

// Apple Music 账号：AMDL 为真相源，本地 accounts 仅镜像展示
const APPLE_PLATFORM = "apple";
let appleRemoteMap = {};   // external_id -> AMDL 账号条目（state/needs_login 等）
let appleSyncHint = "";    // AMDL 未就绪/对账失败提示（非空 = 展示本地缓存）
let _appleLoginId = "";    // Apple 登录两步验证会话（仅内存，不落库）

function isAdminUser() {
    return window.IS_ADMIN !== false;
}

// Apple 账号状态徽章（不含「默认」，默认由排序列/卡片展示）
function appleStateBadge(a) {
    if (appleSyncHint) return '<span class="badge bg-secondary" style="font-size:0.7rem;">本地缓存</span>';
    const ext = a.external_id || "";
    const remote = ext ? appleRemoteMap[String(ext)] : null;
    if (!remote) return '<span class="badge bg-warning text-dark" style="font-size:0.7rem;">AMDL 侧已不存在</span>';
    if (remote.needs_login || remote.state === "missing") {
        return '<span class="badge bg-danger" style="font-size:0.7rem;">需重新登录</span>';
    }
    return "";
}

function isAppleDefault(a) {
    return Number(a.sort_order) === 0;
}

// 导出账号信息（含 cookie，敏感；按钮仅管理员可见，需判存在性——
// 普通用户页面无此元素，无条件绑定会使整个 accounts.js 崩溃）
const exportBtn = document.getElementById("btn-export-accounts");
if (exportBtn) exportBtn.addEventListener("click", function() {
    if (!confirm("导出文件包含 Cookie 等敏感信息，请妥善保管。是否继续？")) return;
    // 网关前缀下直接跳转绝对路径会脱前缀，需拼接 APP_BASE
    window.location.href = (window.APP_BASE || "") + "/api/accounts/export";
});

// 导入账号信息
document.getElementById("btn-import-accounts").addEventListener("click", function() {
    document.getElementById("import-file-input").click();
});

document.getElementById("import-file-input").addEventListener("change", async function(e) {
    const file = e.target.files[0];
    if (!file) return;
    try {
        const text = await file.text();
        const payload = JSON.parse(text);
        const count = (payload.accounts || []).length;
        if (count === 0) {
            showToast("文件中没有可导入的账号");
            this.value = "";
            return;
        }
        if (!confirm(`即将导入 ${count} 个账号（同平台+同名账号将自动跳过）。是否继续？`)) {
            this.value = "";
            return;
        }
        const data = await api("/api/accounts/import", {
            method: "POST",
            body: JSON.stringify(payload),
        });
        showToast(data.msg, "导入结果");
        loadAccounts();
    } catch (err) {
        showToast("导入失败：" + err.message, "错误");
    } finally {
        this.value = "";
    }
});

// 绑定平台 Tab 切换事件
document.querySelectorAll("#platform-tabs .nav-link").forEach(el => {
    el.addEventListener("click", function() {
        currentPlatform = this.dataset.platform;
        renderAccounts(allAccounts);
    });
});

// 加载账号列表
async function loadAccounts() {
    try {
        const data = await api("/api/accounts");
        allAccounts = data.data || [];

        // 更新各平台 Tab 上的计数
        const counts = { all: allAccounts.length, netease: 0, qq: 0, kugou: 0, apple: 0 };
        allAccounts.forEach(a => {
            if (counts[a.platform] !== undefined) counts[a.platform]++;
        });
        document.getElementById("count-all").textContent = counts.all;
        document.getElementById("count-netease").textContent = counts.netease;
        document.getElementById("count-qq").textContent = counts.qq;
        document.getElementById("count-kugou").textContent = counts.kugou;
        const countApple = document.getElementById("count-apple");
        if (countApple) countApple.textContent = counts.apple;

        renderAppleSyncHint();
        renderAccounts(allAccounts);
    } catch (e) {
        showToast(e.message, "错误");
    }
}

// 渲染账号列表（按 currentPlatform 过滤）
function renderAccounts(list) {
    const isAll = currentPlatform === "all";
    const filtered = isAll
        ? list
        : list.filter(a => a.platform === currentPlatform);

    const cardView = document.getElementById("accounts-card-view");
    const tableView = document.getElementById("accounts-table-view");

    if (!cardView || !tableView) return;

    if (isAll) {
        cardView.style.display = "";
        tableView.style.display = "none";
        renderCards(filtered);
    } else {
        cardView.style.display = "none";
        tableView.style.display = "";
        renderTable(filtered);
    }
}

// 卡片视图（全部标签页，按平台分组显示）
function renderCards(list) {
    const container = document.getElementById("accounts-cards");
    if (!container) return;

    if (!list || list.length === 0) {
        container.innerHTML = '<div class="text-center text-muted py-3">暂无账号，点击右上角添加</div>';
        return;
    }

    const PLATFORM_ORDER = ["netease", "qq", "kugou", "apple"];
    const grouped = {};
    list.forEach(a => {
        if (!grouped[a.platform]) grouped[a.platform] = [];
        grouped[a.platform].push(a);
    });

    container.innerHTML = PLATFORM_ORDER.filter(p => grouped[p]).map(platform => {
        const items = grouped[platform];
        const platformName = PLATFORM_NAMES[platform] || platform;
        const platformColor = PLATFORM_COLORS[platform] || "#6c757d";

        const cardsHtml = items.map(a => {
            const enabled = a.enabled;
            // Apple 卡片只读：Apple ID / 区域 / 订阅状态 / 是否默认 / 需重新登录；
            // 不显示额度与本月已下载（Apple 账号不参与额度统计）
            if (platform === APPLE_PLATFORM) {
                const stateBadge = appleStateBadge(a);
                const defaultBadge = isAppleDefault(a)
                    ? '<span class="badge bg-primary" style="font-size:0.65rem;">默认</span>'
                    : "";
                return `
                    <div class="account-card-col">
                        <div class="card account-card">
                            <div class="card-body">
                                <div class="d-flex align-items-center gap-2 mb-2">
                                    <span class="badge" style="background-color:${platformColor};color:#ffffff;font-size:0.75rem;">${platformName}</span>
                                    <span class="fw-semibold text-truncate" style="font-size:0.875rem;" title="${escapeHtml(a.name)}">${escapeHtml(a.name)}</span>
                                </div>
                                <hr class="my-1" style="opacity:0.5;">
                                <div class="d-flex align-items-center gap-2 mb-1 flex-wrap" style="font-size:0.8rem;">
                                    <span class="badge ${a.vip_type > 0 ? 'bg-warning' : 'bg-secondary'}" style="font-size:0.7rem;">${escapeHtml(a.vip_text)}</span>
                                    <span style="color:#6c757d;">区域 ${escapeHtml(a.region || "未知")}</span>
                                    ${defaultBadge}
                                </div>
                                <div class="d-flex align-items-center gap-2 flex-wrap" style="font-size:0.8rem;">
                                    <span style="color:${enabled ? '#198754' : '#6c757d'};">${enabled ? '● 已启用' : '○ 已禁用'}</span>
                                    ${stateBadge ? `<span style="color:#dee2e6;">|</span>${stateBadge}` : ""}
                                </div>
                            </div>
                        </div>
                    </div>
                `;
            }
            const quotaText = a.quota_limit > 0
                ? `${a.monthly_downloaded} / ${a.quota_limit}`
                : `${a.monthly_downloaded}（不限）`;
            const quotaColor = a.quota_limit > 0 && a.monthly_downloaded >= a.quota_limit
                ? "color:#dc3545;" : "color:#198754;";

            let expireText;
            if (a.vip_type > 0) {
                if (a.vip_expire_at) {
                    const d = a.vip_expire_at.split(" ")[0];
                    const expireDate = new Date(d);
                    const today = new Date();
                    today.setHours(0, 0, 0, 0);
                    const expired = expireDate < today;
                    expireText = `<span style="color:${expired ? '#dc3545' : '#198754'}">${d}</span>`;
                } else {
                    // 酷狗上游 /user/detail 未返回到期时间字段（vip_expire_ts 恒 0）
                    expireText = a.platform === "kugou"
                        ? '<span style="color:#6c757d;">酷狗未提供</span>'
                        : '<span style="color:#6c757d;">未知</span>';
                }
            } else {
                expireText = '<span style="color:#6c757d;">—</span>';
            }

            return `
                <div class="account-card-col">
                    <div class="card account-card">
                        <div class="card-body">
                            <div class="d-flex align-items-center gap-2 mb-2">
                                <span class="badge" style="background-color:${platformColor};color:#ffffff;font-size:0.75rem;">${platformName}</span>
                                <span class="fw-semibold text-truncate" style="font-size:0.875rem;" title="${escapeHtml(a.name)}">${escapeHtml(a.name)}</span>
                            </div>
                            <hr class="my-1" style="opacity:0.5;">
                            <div class="d-flex align-items-center gap-2 mb-1" style="font-size:0.8rem;">
                                <span class="badge ${a.vip_type > 0 ? 'bg-warning' : 'bg-secondary'}" style="font-size:0.7rem;">${a.vip_text}</span>
                                <span style="color:#6c757d;">到期</span>
                                ${expireText}
                            </div>
                            <div class="d-flex align-items-center gap-2" style="font-size:0.8rem;">
                                <span style="color:${enabled ? '#198754' : '#6c757d'};">${enabled ? '● 已启用' : '○ 已禁用'}</span>
                                <span style="color:#dee2e6;">|</span>
                                <span style="${quotaColor};">${quotaText}</span>
                            </div>
                        </div>
                    </div>
                </div>
            `;
        }).join("");

        return `
            <div class="platform-group mb-3">
                <div class="d-flex align-items-center gap-2 mb-2 px-1">
                    <span class="fw-bold" style="font-size:0.95rem;">${platformName}</span>
                    <span class="text-muted" style="font-size:0.8rem;">共 ${items.length} 个账号</span>
                </div>
                <div class="row g-2">${cardsHtml}</div>
            </div>
        `;
    }).join("");
}

// 表格视图（平台标签页，可编辑）
function renderTable(list) {
    const tbody = document.getElementById("account-tbody");

    if (!list || list.length === 0) {
        tbody.innerHTML = '<tr><td colspan="10" class="text-center text-muted">暂无账号，点击右上角添加</td></tr>';
        bindEvents();
        return;
    }

    tbody.innerHTML = list.map((a, idx) => {
        const checked = a.enabled ? "checked" : "";
        const checkTime = a.last_check_at || "从未校验";
        const platformName = a.platform_name || PLATFORM_NAMES[a.platform] || a.platform;
        const platformColor = PLATFORM_COLORS[a.platform] || "#6c757d";
        const quotaText = a.quota_limit > 0
            ? `${a.monthly_downloaded} / ${a.quota_limit}`
            : `${a.monthly_downloaded}（不限）`;
        const quotaColor = a.quota_limit > 0 && a.monthly_downloaded >= a.quota_limit
            ? "text-danger" : "text-success";

        let expireText;
        if (a.vip_type > 0) {
            if (a.vip_expire_at) {
                const d = a.vip_expire_at.split(" ")[0];
                const expireDate = new Date(d);
                const today = new Date();
                today.setHours(0, 0, 0, 0);
                const expired = expireDate < today;
                expireText = `<span class="${expired ? 'text-danger' : 'text-success'}">${d}</span>`;
            } else {
                // 酷狗上游 /user/detail 未返回到期时间字段（vip_expire_ts 恒 0）
                expireText = a.platform === "kugou"
                    ? '<span class="text-muted">酷狗未提供</span>'
                    : '<span class="text-muted">未知</span>';
            }
        } else {
            expireText = '<span class="text-muted">—</span>';
        }

        const isFirst = idx === 0;
        const isLast = idx === list.length - 1;
        const isApple = a.platform === APPLE_PLATFORM;
        const admin = isAdminUser();
        const testable = isApple || a.platform === "netease" || a.platform === "qq" || a.platform === "kugou";
        const testBtn = (testable && (!isApple || admin))
            ? `<button class="btn btn-sm btn-outline-success btn-test" data-id="${a.id}">
                   <i class="bi bi-check2-all"></i> 测试
               </button>`
            : "";
        const defaultBadge = isApple && isAppleDefault(a)
            ? '<span class="badge bg-primary">默认</span>' : "";
        let sortCell;
        if (isApple) {
            // Apple：禁用上下移（sort_order 与 AMDL position 语义不同），仅管理员可「设为默认」
            if (admin && !isAppleDefault(a)) {
                sortCell = `<button class="btn btn-sm btn-outline-primary btn-apple-default" data-ext="${escapeHtml(a.external_id || "")}">
                        <i class="bi bi-star"></i> 设为默认
                    </button>`;
            } else {
                sortCell = defaultBadge || '<span class="text-muted">—</span>';
            }
        } else {
            sortCell = `<div class="btn-group btn-group-sm">
                        <button class="btn btn-outline-secondary btn-move" data-id="${a.id}" data-direction="up" ${isFirst ? 'disabled' : ''} title="上移">
                            <i class="bi bi-arrow-up"></i>
                        </button>
                        <button class="btn btn-outline-secondary btn-move" data-id="${a.id}" data-direction="down" ${isLast ? 'disabled' : ''} title="下移">
                            <i class="bi bi-arrow-down"></i>
                        </button>
                    </div>`;
        }
        const enabledCell = (isApple && !admin)
            ? `<span class="badge ${a.enabled ? 'bg-success' : 'bg-secondary'}">${a.enabled ? '已启用' : '已禁用'}</span>`
            : `<div class="form-check form-switch">
                        <input class="form-check-input toggle-enabled" type="checkbox" ${checked} data-id="${a.id}">
                    </div>`;
        const nicknameCell = isApple
            ? (a.region ? `区域 ${escapeHtml(a.region)}` : '<span class="text-muted">—</span>')
            : (escapeHtml(a.nickname) || '<span class="text-muted">未获取</span>');
        const appleState = isApple ? appleStateBadge(a) : "";
        let quotaCell;
        if (isApple) {
            quotaCell = '<span class="text-muted" title="Apple 账号不参与额度统计">—（不适用）</span>';
        } else {
            quotaCell = `<strong class="${quotaColor}">${quotaText}</strong>`;
        }
        const actionCell = isApple
            ? (admin
                ? `${testBtn}
                    <button class="btn btn-sm btn-outline-warning btn-apple-logout" data-ext="${escapeHtml(a.external_id || "")}" data-name="${escapeHtml(a.name)}">
                        <i class="bi bi-box-arrow-right"></i> 登出
                    </button>
                    <button class="btn btn-sm btn-outline-danger btn-delete" data-id="${a.id}" data-name="${escapeHtml(a.name)}" data-apple="1">
                        <i class="bi bi-trash"></i>
                    </button>`
                : '<span class="text-muted">只读</span>')
            : `${testBtn}
                    <button class="btn btn-sm btn-outline-primary btn-edit" data-id="${a.id}">
                        <i class="bi bi-pencil"></i> 编辑
                    </button>
                    <button class="btn btn-sm btn-outline-danger btn-delete" data-id="${a.id}" data-name="${escapeHtml(a.name)}">
                        <i class="bi bi-trash"></i>
                    </button>`;
        return `
            <tr>
                <td>
                    ${sortCell}
                </td>
                <td>
                    ${enabledCell}
                </td>
                <td><span class="badge" style="background-color:${platformColor};color:#ffffff;">${platformName}</span></td>
                <td>${escapeHtml(a.name)}</td>
                <td>${nicknameCell}</td>
                <td>
                    <span class="badge ${a.vip_type > 0 ? 'bg-warning' : 'bg-secondary'}">${escapeHtml(a.vip_text)}</span>
                    ${appleState}
                </td>
                <td><small>${expireText}</small></td>
                <td>${quotaCell}</td>
                <td><small class="text-muted">${checkTime}</small></td>
                <td>
                    ${actionCell}
                </td>
            </tr>
        `;
    }).join("");

    bindEvents();
}

function bindEvents() {
    // 排序：上移/下移
    document.querySelectorAll(".btn-move").forEach(el => {
        el.addEventListener("click", async function() {
            if (this.disabled) return;
            const id = this.dataset.id;
            const direction = this.dataset.direction;
            try {
                await api(`/api/accounts/${id}/move`, {
                    method: "POST",
                    body: JSON.stringify({ direction }),
                });
                loadAccounts();
            } catch (e) {
                showToast(e.message, "错误");
            }
        });
    });
    // 启用/禁用
    document.querySelectorAll(".toggle-enabled").forEach(el => {
        el.addEventListener("change", async function() {
            const id = this.dataset.id;
            try {
                await api(`/api/accounts/${id}`, {
                    method: "PUT",
                    body: JSON.stringify({ enabled: this.checked }),
                });
                showToast(this.checked ? "已启用" : "已禁用");
            } catch (e) {
                showToast(e.message, "错误");
                loadAccounts();
            }
        });
    });

    // 测试登录
    document.querySelectorAll(".btn-test").forEach(el => {
        el.addEventListener("click", async function() {
            if (this.classList.contains("disabled")) return;
            const id = this.dataset.id;
            this.disabled = true;
            this.innerHTML = '<span class="loading-spinner"></span>';
            try {
                const data = await api(`/api/accounts/${id}/test`, { method: "POST" });
                showToast(data.msg, "登录测试");
                loadAccounts();
            } catch (e) {
                showToast(e.message, "错误");
            } finally {
                this.disabled = false;
                this.innerHTML = '<i class="bi bi-check2-all"></i> 测试';
            }
        });
    });

    // 编辑
    document.querySelectorAll(".btn-edit").forEach(el => {
        el.addEventListener("click", async function() {
            const id = this.dataset.id;
            try {
                const data = await api("/api/accounts");
                const acc = data.data.find(x => x.id == id);
                if (!acc) return;
                // 打开编辑弹窗前停掉全部扫码轮询，并清空 QR 面板残留
                stopAllQrPollingEverywhere();
                resetEditQrState();
                document.getElementById("edit-id").value = acc.id;
                document.getElementById("edit-platform-key").value = acc.platform || "";
                document.getElementById("edit-platform").value = acc.platform_name || PLATFORM_NAMES[acc.platform] || acc.platform;
                document.getElementById("edit-last-check-hint").textContent =
                    `上次校验：${acc.last_check_at || "从未校验"}；Cookie 失效可用下方扫码重新登录`;
                document.getElementById("edit-name").value = acc.name;
                document.getElementById("edit-cookie").value = "";
                document.getElementById("edit-quota").value = acc.quota_limit;
                updateEditPlatformUI(acc.platform || "");
                bootstrap.Modal.getOrCreateInstance(document.getElementById("edit-account-modal")).show();
            } catch (e) {
                showToast(e.message, "错误");
            }
        });
    });

    // 删除
    document.querySelectorAll(".btn-delete").forEach(el => {
        el.addEventListener("click", async function() {
            const id = this.dataset.id;
            const name = this.dataset.name;
            const isAppleRow = this.dataset.apple === "1";
            const confirmText = isAppleRow
                ? `确定删除 Apple 账号「${name}」吗？将从内置 AMDL 服务移除该账号登录并删除本地记录；已下载文件与下载历史保留。是否继续？`
                : `确定删除账号「${name}」吗？（已下载的歌曲不受影响）`;
            if (!confirm(confirmText)) return;
            try {
                await api(`/api/accounts/${id}`, { method: "DELETE" });
                showToast("已删除");
                if (isAppleRow) {
                    await refreshAppleAndAccounts();
                } else {
                    loadAccounts();
                }
            } catch (e) {
                showToast(e.message, "错误");
            }
        });
    });

    // Apple：设为默认（AMDL PATCH position=0；仅管理员渲染）
    document.querySelectorAll(".btn-apple-default").forEach(el => {
        el.addEventListener("click", async function() {
            const ext = this.dataset.ext || "";
            if (!ext) { showToast("缺少 Apple 账号 ID"); return; }
            const btn = this;
            btn.disabled = true;
            try {
                await api(`/api/apple/accounts/${encodeURIComponent(ext)}`, {
                    method: "PATCH",
                    body: JSON.stringify({ position: 0 }),
                });
                showToast("已设为默认");
                await refreshAppleAndAccounts();
            } catch (e) {
                showToast(e.message, "错误");
                btn.disabled = false;
            }
        });
    });

    // Apple：仅登出（本地行保留，需重新登录才能使用）
    document.querySelectorAll(".btn-apple-logout").forEach(el => {
        el.addEventListener("click", async function() {
            const ext = this.dataset.ext || "";
            const name = this.dataset.name || "";
            if (!ext) { showToast("缺少 Apple 账号 ID"); return; }
            if (!confirm(`确定登出 Apple 账号「${name}」吗？登录状态将失效，本地记录保留；重新登录后才能继续使用。`)) return;
            const btn = this;
            btn.disabled = true;
            try {
                const resp = await api(`/api/apple/accounts/${encodeURIComponent(ext)}/logout`, {
                    method: "POST",
                    timeout: 30000,
                });
                showToast(resp.msg || "已登出");
                await refreshAppleAndAccounts();
            } catch (e) {
                showToast(e.message, "错误");
                btn.disabled = false;
            }
        });
    });
}

// ======================================================================
// 添加账号弹窗：平台 UI（placeholder / 提示文案 / 酷狗扫码入口可见性）
// ======================================================================
// 平台 -> {placeholder, hint} 文案表（C：三平台完整覆盖，消除硬编码残留）
const PLATFORM_ADD_HINTS = {
    netease: {
        placeholder: "MUSIC_U=xxxx; os=pc（也可点下方扫码自动填入）",
        hint: "网易云：点下方「扫码登录」用网易云APP扫码自动填入；或浏览器登录 music.163.com → F12 → Application → Cookies → 复制 MUSIC_U",
    },
    qq: {
        placeholder: "uin=xxxx; eas_sid=xxxx; ...（完整 Cookie，也可点下方扫码自动填入）",
        hint: "QQ音乐：点下方「QQ扫码登录/微信扫码登录」自动填入；或浏览器登录 y.qq.com → F12 → Network → 任选 y.qq.com 请求 → 复制完整 Cookie（须含 uin，昵称还需 eas_sid）",
    },
    kugou: {
        placeholder: "token=xxx;userid=xxx（也可点下方扫码自动填入）",
        hint: "酷狗音乐：点下方「扫码登录」用酷狗APP扫码自动填入；或手动填入 token=xxx;userid=xxx",
    },
    apple: {
        placeholder: "Apple ID（如 name@example.com）",
        hint: "Apple Music：输入 Apple ID 与密码登录内置 AMDL 服务（需服务已启动）；密码仅转发本机 AMDL，不落库、不写日志",
    },
};

// ======================================================================
// 扫码登录（添加弹窗 / 编辑弹窗共用同一套轮询逻辑）：
// scope 取 "add" / "edit"，DOM id 由 QR_UI 显式映射表给出，禁止按前缀拼接
// （add 弹窗的面板/图片/状态 id 无 add- 前缀，仅 cookie 回填框为 add-cookie）
// 注意：必须定义在 updateAddPlatformUI 之前——页面加载时顶层调用
// updateAddPlatformUI → stopNcmQrPolling，若 let 变量声明在其后
// 会触发 TDZ ReferenceError 中断整个脚本，导致所有事件绑定失效
// ======================================================================
const QR_UI = {
    add: {
        cookie: "add-cookie",
        ncm: { section: "ncm-qr-section", btn: "btn-ncm-qr", panel: "ncm-qr-panel", img: "ncm-qr-img", status: "ncm-qr-status" },
        kugou: { section: "kugou-qr-section", btn: "btn-kugou-qr", panel: "kugou-qr-panel", img: "kugou-qr-img", status: "kugou-qr-status" },
        qq: { section: "qq-qr-section", btnQq: "btn-qq-qr", btnWx: "btn-qq-wx-qr", panel: "qq-qr-panel", img: "qq-qr-img", status: "qq-qr-status" },
    },
    edit: {
        cookie: "edit-cookie",
        ncm: { section: "edit-ncm-qr-section", btn: "edit-ncm-qr-btn", panel: "edit-ncm-qr-panel", img: "edit-ncm-qr-img", status: "edit-ncm-qr-status" },
        kugou: { section: "edit-kugou-qr-section", btn: "edit-kugou-qr-btn", panel: "edit-kugou-qr-panel", img: "edit-kugou-qr-img", status: "edit-kugou-qr-status" },
        qq: { section: "edit-qq-qr-section", btnQq: "edit-qq-qr-btn", btnWx: "edit-qq-wx-qr-btn", panel: "edit-qq-qr-panel", img: "edit-qq-qr-img", status: "edit-qq-qr-status" },
    },
};

function qrUi(scope) {
    return QR_UI[scope] || QR_UI.add;
}

// 酷狗扫码登录：定时器为模块级单例（两弹窗不会同时轮询）
let _kugouQrTimer = null;
let _kugouQrKey = "";

function stopKugouQrPolling(scope) {
    if (_kugouQrTimer) {
        clearInterval(_kugouQrTimer);
        _kugouQrTimer = null;
    }
    _kugouQrKey = "";
    const panel = document.getElementById(qrUi(scope).kugou.panel);
    if (panel) panel.classList.add("d-none");
}

// QQ音乐扫码登录（QQ/微信）：状态与清理函数
let _qqQrTimer = null;
let _qqQrIdentifier = "";

function stopQqQrPolling(scope) {
    if (_qqQrTimer) {
        clearInterval(_qqQrTimer);
        _qqQrTimer = null;
    }
    _qqQrIdentifier = "";
    const panel = document.getElementById(qrUi(scope).qq.panel);
    if (panel) panel.classList.add("d-none");
}

// 网易云扫码登录：状态与清理函数
let _ncmQrTimer = null;
let _ncmQrKey = "";

function stopNcmQrPolling(scope) {
    if (_ncmQrTimer) {
        clearInterval(_ncmQrTimer);
        _ncmQrTimer = null;
    }
    _ncmQrKey = "";
    const panel = document.getElementById(qrUi(scope).ncm.panel);
    if (panel) panel.classList.add("d-none");
}

// 仅停止轮询、保留面板（800 过期等场景需要让提示保持可见）
function stopNcmQrPollingKeepPanel(scope) {
    if (_ncmQrTimer) {
        clearInterval(_ncmQrTimer);
        _ncmQrTimer = null;
    }
    _ncmQrKey = "";
}

// 停止某一弹窗范围内的三类轮询（隐藏对应面板）
function stopAllQrPolling(scope) {
    stopNcmQrPolling(scope);
    stopKugouQrPolling(scope);
    stopQqQrPolling(scope);
}

// 打开任一弹窗前 / 关闭任一弹窗后，停掉全部轮询（定时器为模块级单例）
function stopAllQrPollingEverywhere() {
    stopAllQrPolling("add");
    stopAllQrPolling("edit");
}

// 按平台显隐某一弹窗（scope）的扫码区块；隐藏时停止对应轮询
function updateQrSections(scope, platform) {
    const ui = qrUi(scope);
    const ncmSection = document.getElementById(ui.ncm.section);
    if (ncmSection) {
        if (platform === "netease") {
            ncmSection.classList.remove("d-none");
        } else {
            ncmSection.classList.add("d-none");
            stopNcmQrPolling(scope);
        }
    }
    const kugouSection = document.getElementById(ui.kugou.section);
    if (kugouSection) {
        if (platform === "kugou") {
            kugouSection.classList.remove("d-none");
        } else {
            kugouSection.classList.add("d-none");
            stopKugouQrPolling(scope);
        }
    }
    const qqSection = document.getElementById(ui.qq.section);
    if (qqSection) {
        if (platform === "qq") {
            qqSection.classList.remove("d-none");
        } else {
            qqSection.classList.add("d-none");
            stopQqQrPolling(scope);
        }
    }
}

// A：抽函数统一管理「平台 -> UI」刷新逻辑（添加弹窗）
function updateAddPlatformUI(platform) {
    const cfg = PLATFORM_ADD_HINTS[platform] || PLATFORM_ADD_HINTS.netease;
    const cookieInput = document.getElementById("add-cookie");
    const hint = document.getElementById("add-cookie-hint");
    if (cookieInput) cookieInput.placeholder = cfg.placeholder;
    if (hint) hint.textContent = cfg.hint;
    updateQrSections("add", platform);
    // Apple Music：隐藏别名/Cookie/扫码/额度区，显示 Apple ID 登录表单
    const isApplePlatform = platform === APPLE_PLATFORM;
    const stdFields = document.getElementById("add-standard-fields");
    const appleSection = document.getElementById("add-apple-section");
    if (stdFields) stdFields.classList.toggle("d-none", isApplePlatform);
    if (appleSection) appleSection.classList.toggle("d-none", !isApplePlatform);
    if (!isApplePlatform) resetAppleAddForm();
    const addBtn = document.getElementById("btn-add-account");
    if (addBtn && !addBtn.disabled) {
        addBtn.textContent = isApplePlatform ? "登录并添加" : "添加";
    }
}

// 编辑弹窗按平台刷新扫码区与 Cookie 提示（复用同一文案表）
function updateEditPlatformUI(platform) {
    const cfg = PLATFORM_ADD_HINTS[platform];
    const hint = document.getElementById("edit-cookie-hint");
    if (hint) hint.textContent = "留空表示不修改 Cookie。" + (cfg ? cfg.hint : "");
    updateQrSections("edit", platform);
}

// 编辑弹窗打开时清空扫码面板残留（图片与状态文案）
function resetEditQrState() {
    const ui = qrUi("edit");
    for (const key of ["ncm", "kugou", "qq"]) {
        const img = document.getElementById(ui[key].img);
        const status = document.getElementById(ui[key].status);
        if (img) img.removeAttribute("src");
        if (status) {
            status.textContent = key === "ncm"
                ? "请使用网易云音乐APP扫描二维码登录"
                : (key === "kugou" ? "请使用酷狗音乐APP扫描二维码登录" : "请扫描二维码登录");
        }
    }
}

// 手动切换平台 → 刷新 UI
document.getElementById("add-platform").addEventListener("change", function() {
    updateAddPlatformUI(this.value);
});

// 页面加载即同步一次：select 初始即非默认平台（如 kugou）时不依赖 change 事件
updateAddPlatformUI(document.getElementById("add-platform").value);

async function startKugouQrLogin(scope) {
    const ui = qrUi(scope);
    const btn = document.getElementById(ui.kugou.btn);
    if (btn) btn.disabled = true;
    // 先清理残留轮询（内部会隐藏面板），必须在显示面板之前调用，
    // 否则面板显示后又被隐藏，二维码生成后也不可见
    stopKugouQrPolling("add");
    stopKugouQrPolling("edit");
    // 冷启内置 kugou-api 最长可达 60s（onefile/node pkg 解压），覆盖默认 15s
    const initStatus = document.getElementById(ui.kugou.status);
    if (initStatus) initStatus.textContent = "正在生成二维码，请稍候…";
    const initPanel = document.getElementById(ui.kugou.panel);
    if (initPanel) initPanel.classList.remove("d-none");
    try {
        const data = await api("/api/kugou/qr/create", { method: "POST", timeout: 70000 });
        _kugouQrKey = data.data.key;
        const imgEl = document.getElementById(ui.kugou.img);
        if (imgEl) imgEl.src = data.data.qr_img;
        const readyStatus = document.getElementById(ui.kugou.status);
        if (readyStatus) readyStatus.textContent = "请使用酷狗音乐APP扫描二维码登录";
        // 2.5s 轮询扫码状态
        _kugouQrTimer = setInterval(async () => {
            try {
                const resp = await api("/api/kugou/qr/check", {
                    method: "POST",
                    body: JSON.stringify({ key: _kugouQrKey }),
                    timeout: 30000,
                });
                const st = resp.data.status;
                const statusEl = document.getElementById(ui.kugou.status);
                if (st === 1) {
                    if (statusEl) statusEl.textContent = "等待扫码…";
                } else if (st === 2) {
                    if (statusEl) statusEl.textContent = "已扫码，请在手机上确认登录";
                } else if (st === 4) {
                    stopKugouQrPolling(scope);
                    const cookieInput = document.getElementById(ui.cookie);
                    if (cookieInput) cookieInput.value = resp.data.cookie || "";
                    if (statusEl) statusEl.textContent = "✅ 登录成功，Cookie 已自动填入";
                    showToast("酷狗扫码登录成功，Cookie 已填入", "成功");
                } else if (st === 3) {
                    stopKugouQrPolling(scope);
                    if (statusEl) statusEl.textContent = "用户已取消授权，请重新点击「扫码登录」";
                } else if (st === 0) {
                    stopKugouQrPolling(scope);
                    if (statusEl) statusEl.textContent = "二维码已过期，请重新点击「扫码登录」";
                }
            } catch (e) {
                // 轮询失败（服务重启中/网络抖动）：给出可见提示，下一轮继续
                const statusEl = document.getElementById(ui.kugou.status);
                if (statusEl) statusEl.textContent = `状态查询失败（${e.message}），重试中…`;
            }
        }, 2500);
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        if (btn) btn.disabled = false;
    }
}

// 网易云扫码登录（后端已把上游 code 映射为酷狗语义 status：
// 0=过期 1=等待扫码 2=已扫码待确认 4=成功（含 cookie）；
// 网易云无"用户拒绝"态，status 3 不会出现）
async function startNcmQrLogin(scope) {
    const ui = qrUi(scope);
    const btn = document.getElementById(ui.ncm.btn);
    if (btn) btn.disabled = true;
    // 先清理残留轮询（内部会隐藏面板），必须在显示面板之前调用，
    // 否则面板显示后又被隐藏，二维码生成后也不可见
    stopNcmQrPolling("add");
    stopNcmQrPolling("edit");
    // 冷启内置 ncm-api 最长可达 60s（onefile 解压），覆盖默认 15s
    const initStatus = document.getElementById(ui.ncm.status);
    if (initStatus) initStatus.textContent = "正在生成二维码，请稍候…";
    const initPanel = document.getElementById(ui.ncm.panel);
    if (initPanel) initPanel.classList.remove("d-none");
    try {
        const data = await api("/api/ncm/qr/create", { method: "POST", timeout: 70000 });
        _ncmQrKey = data.data.key;
        const imgEl = document.getElementById(ui.ncm.img);
        if (imgEl) imgEl.src = data.data.qr_img;
        const readyStatus = document.getElementById(ui.ncm.status);
        if (readyStatus) readyStatus.textContent = "请使用网易云音乐APP扫描二维码登录";
        // 2.5s 轮询扫码状态
        _ncmQrTimer = setInterval(async () => {
            try {
                const resp = await api("/api/ncm/qr/check", {
                    method: "POST",
                    body: JSON.stringify({ key: _ncmQrKey }),
                    timeout: 30000,
                });
                const st = resp.data.status;
                const statusEl = document.getElementById(ui.ncm.status);
                if (st === 1) {
                    if (statusEl) statusEl.textContent = "等待扫码…";
                } else if (st === 2) {
                    if (statusEl) statusEl.textContent = "已扫码，请在手机上确认登录";
                } else if (st === 4) {
                    stopNcmQrPolling(scope);
                    const cookieInput = document.getElementById(ui.cookie);
                    if (cookieInput) cookieInput.value = resp.data.cookie || "";
                    if (statusEl) statusEl.textContent = "✅ 登录成功，Cookie 已自动填入";
                    showToast("网易云扫码登录成功，Cookie 已填入", "成功");
                } else if (st === 0) {
                    // 仅停止轮询、保留面板：让"已过期"提示可见（隐藏面板会导致
                    // 成功前一轮的校验结果写到不可见元素上，用户什么都看不到）
                    stopNcmQrPollingKeepPanel(scope);
                    if (statusEl) statusEl.textContent = "二维码已过期，请重新点击「扫码登录」";
                }
            } catch (e) {
                // 轮询失败（服务重启中/网络抖动）：给出可见提示，下一轮继续
                const statusEl = document.getElementById(ui.ncm.status);
                if (statusEl) statusEl.textContent = `状态查询失败（${e.message}），重试中…`;
            }
        }, 2500);
    } catch (e) {
        showToast(e.message, "错误");
        stopNcmQrPolling(scope);
    } finally {
        if (btn) btn.disabled = false;
    }
}

// QQ音乐扫码登录：QQ/微信共用一套面板与轮询（login_type 区分）。
// 后端已把上游 event 码映射为酷狗语义 status：
// 0=过期 1=等待扫码 2=已扫码待确认 3=用户拒绝 4=成功（含 cookie）
async function startQqQrLogin(loginType, scope) {
    const ui = qrUi(scope);
    const btnQq = document.getElementById(ui.qq.btnQq);
    const btnWx = document.getElementById(ui.qq.btnWx);
    const btn = loginType === "wx" ? btnWx : btnQq;
    if (btnQq) btnQq.disabled = true;
    if (btnWx) btnWx.disabled = true;
    // 先清理残留轮询（内部会隐藏面板），必须在显示面板之前调用，
    // 否则面板显示后又被隐藏，二维码生成后也不可见
    stopQqQrPolling("add");
    stopQqQrPolling("edit");
    // 冷启内置 qqmusic-api 最长可达 60s（onefile 自解压），覆盖默认 15s
    const initStatus = document.getElementById(ui.qq.status);
    if (initStatus) initStatus.textContent = "正在生成二维码，请稍候…";
    const initPanel = document.getElementById(ui.qq.panel);
    if (initPanel) initPanel.classList.remove("d-none");
    try {
        const data = await api("/api/qq/qr/create", {
            method: "POST",
            body: JSON.stringify({ login_type: loginType }),
            timeout: 70000,
        });
        _qqQrIdentifier = data.data.identifier;
        const imgEl = document.getElementById(ui.qq.img);
        if (imgEl) imgEl.src = data.data.qr_img;
        const readyStatus = document.getElementById(ui.qq.status);
        if (readyStatus) {
            readyStatus.textContent = loginType === "wx"
                ? "请使用微信扫描二维码登录"
                : "请使用手机QQ扫描二维码登录";
        }
        // 2.5s 轮询扫码状态
        _qqQrTimer = setInterval(async () => {
            try {
                const resp = await api("/api/qq/qr/check", {
                    method: "POST",
                    body: JSON.stringify({ login_type: loginType, identifier: _qqQrIdentifier }),
                    timeout: 30000,
                });
                const st = resp.data.status;
                const statusEl = document.getElementById(ui.qq.status);
                if (st === 1) {
                    if (statusEl) statusEl.textContent = "等待扫码…";
                } else if (st === 2) {
                    if (statusEl) statusEl.textContent = "已扫码，请在手机上确认登录";
                } else if (st === 4) {
                    stopQqQrPolling(scope);
                    const cookieInput = document.getElementById(ui.cookie);
                    if (cookieInput) cookieInput.value = resp.data.cookie || "";
                    if (statusEl) statusEl.textContent = "✅ 登录成功，Cookie 已自动填入";
                    showToast("QQ音乐扫码登录成功，Cookie 已填入", "成功");
                } else if (st === 3) {
                    stopQqQrPolling(scope);
                    if (statusEl) statusEl.textContent = "用户已拒绝授权，请重新点击「扫码登录」";
                } else if (st === 0) {
                    stopQqQrPolling(scope);
                    if (statusEl) statusEl.textContent = "二维码已过期，请重新点击「扫码登录」";
                }
            } catch (e) {
                // 轮询失败（服务重启中/网络抖动）：给出可见提示，下一轮继续
                const statusEl = document.getElementById(ui.qq.status);
                if (statusEl) statusEl.textContent = `状态查询失败（${e.message}），重试中…`;
            }
        }, 2500);
    } catch (e) {
        showToast(e.message, "错误");
        stopQqQrPolling(scope);
    } finally {
        if (btnQq) btnQq.disabled = false;
        if (btnWx) btnWx.disabled = false;
    }
}

document.getElementById("btn-kugou-qr").addEventListener("click", function() {
    startKugouQrLogin("add");
});
document.getElementById("btn-ncm-qr").addEventListener("click", function() {
    startNcmQrLogin("add");
});
document.getElementById("btn-qq-qr").addEventListener("click", function() {
    startQqQrLogin("qq", "add");
});
document.getElementById("btn-qq-wx-qr").addEventListener("click", function() {
    startQqQrLogin("wx", "add");
});

// 编辑弹窗扫码入口（与添加弹窗共用同一套轮询函数）
const editNcmQrBtn = document.getElementById("edit-ncm-qr-btn");
if (editNcmQrBtn) {
    editNcmQrBtn.addEventListener("click", function() {
        startNcmQrLogin("edit");
    });
}
const editKugouQrBtn = document.getElementById("edit-kugou-qr-btn");
if (editKugouQrBtn) {
    editKugouQrBtn.addEventListener("click", function() {
        startKugouQrLogin("edit");
    });
}
const editQqQrBtn = document.getElementById("edit-qq-qr-btn");
if (editQqQrBtn) {
    editQqQrBtn.addEventListener("click", function() {
        startQqQrLogin("qq", "edit");
    });
}
const editQqWxQrBtn = document.getElementById("edit-qq-wx-qr-btn");
if (editQqWxQrBtn) {
    editQqWxQrBtn.addEventListener("click", function() {
        startQqQrLogin("wx", "edit");
    });
}

// 弹窗关闭时停止轮询
document.getElementById("add-account-modal").addEventListener("hidden.bs.modal", function() {
    stopAllQrPollingEverywhere();
    resetAppleAddForm();
});
document.getElementById("edit-account-modal").addEventListener("hidden.bs.modal", function() {
    stopAllQrPollingEverywhere();
});
document.getElementById("edit-account-modal").addEventListener("show.bs.modal", function() {
    stopAllQrPollingEverywhere();
});

// 重置 Apple 添加表单状态（密码/验证码只存在输入框，不落库）
function resetAppleAddForm() {
    _appleLoginId = "";
    const passwordInput = document.getElementById("add-apple-password");
    const codeInput = document.getElementById("add-apple-2fa-code");
    const twofaRow = document.getElementById("add-apple-2fa-row");
    if (passwordInput) passwordInput.value = "";
    if (codeInput) codeInput.value = "";
    if (twofaRow) twofaRow.classList.add("d-none");
}

// 关闭添加弹窗并清空表单
function closeAddModalAndReset() {
    const modalEl = document.getElementById("add-account-modal");
    const inst = bootstrap.Modal.getInstance(modalEl);
    if (inst) inst.hide();
    document.getElementById("add-name").value = "";
    document.getElementById("add-cookie").value = "";
    document.getElementById("add-quota").value = "0";
    document.getElementById("add-apple-username").value = "";
    resetAppleAddForm();
}

// 登录成功后触发 AMDL↔本地账号对账，返回可展示文案
async function syncAppleAccountsAfterLogin() {
    try {
        const resp = await api("/api/apple/accounts/sync", { method: "POST", timeout: 20000 });
        return (resp.data && resp.data.ok) ? (resp.msg || "已同步") : (resp.msg || "账号同步未完成，请稍后刷新");
    } catch (e) {
        return "登录成功，但账号同步失败：" + e.message;
    }
}

// 会话已被 AMDL 销毁、继续提交必然 login_not_found 的原因码
const APPLE_2FA_RESET_REASONS = new Set(["apple.login_expired", "apple.auth_rejected", "apple.store_not_activated"]);

// Apple 账号添加：/api/apple/login →（needs_2fa）/api/apple/2fa → /api/apple/accounts/sync
async function addAppleAccount() {
    const twofaRow = document.getElementById("add-apple-2fa-row");
    const codeInput = document.getElementById("add-apple-2fa-code");
    const pending2fa = twofaRow && !twofaRow.classList.contains("d-none");
    if (pending2fa) {
        const code = (codeInput.value || "").trim();
        if (!/^\d{6}$/.test(code)) { showToast("请输入 6 位数字验证码"); return; }
        if (!_appleLoginId) {
            showToast("验证会话已失效，请重新输入 Apple ID 与密码登录");
            resetAppleAddForm();
            return;
        }
        try {
            await api("/api/apple/2fa", {
                method: "POST",
                body: JSON.stringify({ login_id: _appleLoginId, two_step_code: code }),
                timeout: 70000,
            });
        } catch (e) {
            if (APPLE_2FA_RESET_REASONS.has(e.data && e.data.reason_code)) {
                resetAppleAddForm();       // 清 _appleLoginId / 密码 / 验证码，隐藏 2FA 行
                showToast(e.message, "登录失败");
                return;
            }
            throw e;                        // 验证码错误、超时等：保留表单，交外层统一提示
        }
        _appleLoginId = "";
        const syncMsg = await syncAppleAccountsAfterLogin();
        showToast(syncMsg, "登录成功");
        closeAddModalAndReset();
        await refreshAppleAndAccounts();
        return;
    }
    const username = (document.getElementById("add-apple-username").value || "").trim();
    const passwordInput = document.getElementById("add-apple-password");
    const password = passwordInput.value || "";
    if (!username) { showToast("请填写 Apple ID"); return; }
    if (!password) { showToast("请填写 Apple ID 密码"); return; }
    const resp = await api("/api/apple/login", {
        method: "POST",
        body: JSON.stringify({ username, password }),
        timeout: 70000,
    });
    passwordInput.value = "";
    const res = resp.data || {};
    const needs2fa = res.status === "needs_2fa" || (!res.logged_in && res.login_id);
    if (needs2fa) {
        _appleLoginId = res.login_id || "";
        twofaRow.classList.remove("d-none");
        codeInput.focus();
        showToast("请输入两步验证码完成登录", "需要两步验证");
        return;
    }
    _appleLoginId = "";
    const syncMsg = await syncAppleAccountsAfterLogin();
    showToast(syncMsg, "登录成功");
    closeAddModalAndReset();
    await refreshAppleAndAccounts();
}

// 添加账号（Apple 走 AMDL 登录 + 2FA + 对账；其余平台保持原有 POST /api/accounts）
document.getElementById("btn-add-account").addEventListener("click", async function() {
    const platform = document.getElementById("add-platform").value;
    const btn = this;
    btn.disabled = true;
    btn.innerHTML = '<span class="loading-spinner"></span> 处理中...';
    try {
        if (platform === APPLE_PLATFORM) {
            await addAppleAccount();
        } else {
            const name = document.getElementById("add-name").value.trim();
            const cookie = document.getElementById("add-cookie").value.trim();
            const quota = parseInt(document.getElementById("add-quota").value) || 0;
            if (!name) { showToast("请填写账号别名"); return; }
            if (!cookie) { showToast("请填写 Cookie"); return; }
            const data = await api("/api/accounts", {
                method: "POST",
                body: JSON.stringify({ platform, name, cookie, quota_limit: quota }),
            });
            showToast(data.msg, "添加成功");
            closeAddModalAndReset();
            loadAccounts();
        }
    } catch (e) {
        showToast(e.message, platform === APPLE_PLATFORM ? "登录失败" : "添加失败");
    } finally {
        btn.disabled = false;
        btn.textContent = document.getElementById("add-platform").value === APPLE_PLATFORM
            ? "登录并添加" : "添加";
    }
});

// 添加弹窗打开时，自动选中当前 Tab 的平台 + 刷新平台 UI（B：程序赋值不触发
// change，必须显式调 updateAddPlatformUI，否则 UI 停留默认平台态）
document.getElementById("add-account-modal").addEventListener("show.bs.modal", function() {
    if (currentPlatform !== "all") {
        const select = document.getElementById("add-platform");
        const target = Array.from(select.options).find(o => o.value === currentPlatform);
        if (target && !target.disabled) select.value = currentPlatform;
    }
    stopAllQrPollingEverywhere();
    resetAppleAddForm();
    updateAddPlatformUI(document.getElementById("add-platform").value);
});

// 编辑账号保存
document.getElementById("btn-edit-account").addEventListener("click", async function() {
    const id = document.getElementById("edit-id").value;
    const name = document.getElementById("edit-name").value.trim();
    const cookie = document.getElementById("edit-cookie").value.trim();
    const quota = parseInt(document.getElementById("edit-quota").value) || 0;

    if (!name) { showToast("请填写账号别名"); return; }

    const payload = { name, quota_limit: quota };
    if (cookie) payload.cookie = cookie;

    const btn = this;
    btn.disabled = true;
    try {
        const data = await api(`/api/accounts/${id}`, {
            method: "PUT",
            body: JSON.stringify(payload),
        });
        showToast(data.msg || "已保存", "成功");
        bootstrap.Modal.getInstance(document.getElementById("edit-account-modal")).hide();
        loadAccounts();
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        btn.disabled = false;
    }
});

// 显示/隐藏 Apple 对账降级提示
function renderAppleSyncHint() {
    const el = document.getElementById("apple-sync-hint");
    if (!el) return;
    if (appleSyncHint) {
        el.textContent = appleSyncHint;
        el.classList.remove("d-none");
    } else {
        el.textContent = "";
        el.classList.add("d-none");
    }
}

// 加载 Apple 远端状态：管理员触发一次 AMDL↔本地对账；普通用户只读拉取列表
async function loadAppleRemote() {
    try {
        if (isAdminUser()) {
            const resp = await api("/api/apple/accounts/sync", { method: "POST", timeout: 20000 });
            const d = resp.data || {};
            appleRemoteMap = {};
            (d.remote || []).forEach(it => {
                if (it && it.id) appleRemoteMap[String(it.id)] = it;
            });
            appleSyncHint = d.ok
                ? ""
                : (resp.msg || d.message || "Apple 服务未就绪，显示本地缓存");
        } else {
            const resp = await api("/api/apple/accounts");
            const d = resp.data || {};
            appleRemoteMap = {};
            (d.accounts || []).forEach(it => {
                if (it && it.id) appleRemoteMap[String(it.id)] = it;
            });
            appleSyncHint = d.healthy
                ? ""
                : (d.message || "Apple 服务未就绪，显示本地缓存");
        }
    } catch (e) {
        appleRemoteMap = {};
        appleSyncHint = "Apple 服务状态获取失败（" + e.message + "），显示本地缓存";
    }
}

async function refreshAppleAndAccounts() {
    await loadAppleRemote();
    renderAppleSyncHint();
    await loadAccounts();
}

// 初始化
(async function initAccountsPage() {
    // 非管理员不能通过登录接口添加 Apple 账号：隐藏 Apple 选项
    if (!isAdminUser()) {
        const opt = document.querySelector('#add-platform option[value="apple"]');
        if (opt) { opt.disabled = true; opt.hidden = true; }
    }
    await loadAppleRemote();
    renderAppleSyncHint();
    await loadAccounts();
})();
