// 总览页逻辑

// 加载统计数据
async function loadStats() {
    try {
        const data = await api("/api/stats");
        const s = data.data;
        document.getElementById("stat-total").textContent = s.total;
        document.getElementById("stat-success").textContent = s.success;
        document.getElementById("stat-failed").textContent = s.failed;
        document.getElementById("stat-today").textContent = s.today;
        document.getElementById("stat-active-playlists").textContent = s.active_playlists;
        document.getElementById("stat-total-playlists").textContent = s.total_playlists;
    } catch (e) {
        console.error("加载统计失败:", e);
    }
}

// 同步全部
document.getElementById("btn-sync-all").addEventListener("click", async function() {
    const btn = this;
    btn.disabled = true;
    btn.innerHTML = '<span class="loading-spinner"></span> 同步中...';
    try {
        // 同步全部为「歌单数 × 上游页数」的串行耗时，15s 默认预算不足；
        // 放宽到 3 分钟后仍超时，按「后台继续执行」提示（服务端不会中止）
        const data = await api("/api/sync-all", { method: "POST", timeout: 180000 });
        showToast(data.msg, "同步结果");
    } catch (e) {
        if (isTimeoutError(e)) {
            showToast("同步仍在后台执行，请稍后刷新查看结果", "同步进行中");
        } else {
            showToast(e.message, "错误");
        }
    } finally {
        btn.disabled = false;
        btn.innerHTML = '<i class="bi bi-cloud-arrow-down"></i> 立即同步';
    }
});

// 加载账号状态
async function loadAccountsStats() {
    try {
        const data = await api("/api/accounts/stats");
        const list = data.data || [];
        const container = document.getElementById("accounts-stats");
        if (list.length === 0) {
            container.innerHTML = '<div class="col-12 text-center text-muted">暂无启用账号，请到「账号管理」添加</div>';
            return;
        }
        container.innerHTML = list.map(a => {
            const isApple = a.platform === "apple";
            const quotaText = isApple
                ? "—（Apple 账号不参与额度统计）"
                : (a.unlimited
                    ? `${a.monthly_downloaded} 首（不限）`
                    : `${a.monthly_downloaded} / ${a.quota_limit} 首`);
            const pct = (isApple || a.unlimited) ? 0 : (a.quota_limit > 0 ? Math.min(100, a.monthly_downloaded * 100 / a.quota_limit) : 0);
            const barColor = (isApple || a.unlimited) ? "bg-success" : (pct >= 100 ? "bg-danger" : (pct >= 80 ? "bg-warning" : "bg-success"));
            return `
                <div class="col-md-4 col-sm-6">
                    <div class="card border-light">
                        <div class="card-body p-3">
                            <div class="d-flex justify-content-between align-items-center mb-1">
                                <strong>${escapeHtml(a.name)}</strong>
                                <span class="badge ${a.vip_type > 0 ? 'bg-warning' : 'bg-secondary'}">${escapeHtml(a.vip_text)}</span>
                            </div>
                            <small class="text-muted d-block mb-2">${escapeHtml(a.nickname || (a.platform === "apple" ? (a.region ? "区域 " + a.region : "Apple ID") : '未获取昵称'))}</small>
                            <div class="d-flex justify-content-between mb-1">
                                <small>本月已下载</small>
                                <small class="fw-bold">${quotaText}</small>
                            </div>
                            ${(isApple || a.unlimited) ? '' : `<div class="progress" style="height:6px"><div class="progress-bar ${barColor}" style="width:${pct}%"></div></div>`}
                        </div>
                    </div>
                </div>
            `;
        }).join("");
    } catch (e) {
        console.error("加载账号状态失败:", e);
    }
}

// 初始化
loadStats();
loadAccountsStats();

// 每 30 秒刷新统计和账号状态（页面在后台时不发无谓请求）
setInterval(() => {
    if (document.hidden) return;
    loadStats();
}, 30000);
setInterval(() => {
    if (document.hidden) return;
    loadAccountsStats();
}, 30000);
