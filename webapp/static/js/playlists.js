// 歌单管理页逻辑（我的歌单 + 三平台共用的歌曲搜索）

let defaultPlaylistLimit = 50;  // 添加歌单时的默认下载数量（来自设置）

// 平台列表（模板注入：三平台 + 搜索平台 Apple Music）
const _AVAILABLE = Array.isArray(window._AVAILABLE_PLATFORMS) ? window._AVAILABLE_PLATFORMS : [];
const _SEARCH_EXTRA = Array.isArray(window._SEARCH_PLATFORMS) ? window._SEARCH_PLATFORMS : [];
const _PLATFORMS = _AVAILABLE.concat(
    _SEARCH_EXTRA.filter(x => !_AVAILABLE.some(y => y.key === x.key)));

function platformName(key) {
    if (key === "apple") return "Apple Music";
    const p = _PLATFORMS.find(x => x.key === key);
    return p ? p.name : key;
}

// 已关注歌单索引：键为 `platform:id`（跨平台 ID 会重号，必须带平台前缀），
// 供发现子页标记「已添加」。由 loadPlaylists 每次拉取后重建。
let _addedMap = new Map();

function _addedKey(platform, id) {
    return platform + ":" + String(id);
}

// 加载默认下载数量配置
async function loadDefaultPlaylistLimit() {
    try {
        const data = await api("/api/settings");
        const val = parseInt(data.data.default_playlist_limit);
        if (!isNaN(val) && val > 0) {
            defaultPlaylistLimit = val;
        }
    } catch (e) {
        console.error("加载默认下载数量失败:", e);
    }
}

// 弹窗打开时把默认下载数量填入输入框
document.getElementById("add-modal").addEventListener("show.bs.modal", function() {
    const input = document.getElementById("add-limit");
    input.value = defaultPlaylistLimit;
});

// ==================================================================
// 标签页切换（我的歌单 / 歌曲搜索）
// ==================================================================
document.querySelectorAll("#playlist-tabs .nav-link").forEach(el => {
    el.addEventListener("click", function(e) {
        e.preventDefault();
        const isMine = this.dataset.tab === "mine";
        document.querySelectorAll("#playlist-tabs .nav-link").forEach(n => n.classList.remove("active"));
        this.classList.add("active");
        document.getElementById("tab-mine").classList.toggle("d-none", !isMine);
        document.getElementById("tab-search").classList.toggle("d-none", isMine);
        // 切回「我的歌单」时重新拉取，保证弹窗新添加的歌单立即可见；
        // 「歌曲搜索」只切换显示、不重发请求，保留上次结果
        if (isMine) {
            loadPlaylists();
        }
    });
});

// ==================================================================
// 我的歌单
// ==================================================================
async function loadPlaylists() {
    try {
        const data = await api("/api/playlists");
        const tbody = document.getElementById("playlist-tbody");
        const list = data.data;
        // 导入批次对应的虚拟歌单：映射 playlist_id → 批次号，供「查看」入口使用
        let batchByPlaylist = {};
        try {
            const ib = await api("/api/import/batches");
            (ib.data || []).forEach(b => { if (b.playlist_id != null) batchByPlaylist[b.playlist_id] = b.id; });
        } catch (_) { /* 导入批次接口异常不影响歌单列表 */ }

        // 重建「已添加」索引：必须放在空列表早退之前，否则清空歌单后
        // 发现页仍把旧条目显示成「已添加」（标记永远不会被清）
        _addedMap = new Map();
        (list || []).forEach(p => {
            if (!p) return;
            // Apple 歌单以 external_id（pl.…）为发现页卡片判定键；三平台无 external_id 回退 p.id
            const keyId = p.platform === "apple" ? (p.external_id || p.id) : p.id;
            if (keyId !== undefined && keyId !== null) {
                _addedMap.set(_addedKey(p.platform || "netease", keyId), true);
            }
        });

        if (!list || list.length === 0) {
            tbody.innerHTML = '<tr><td colspan="7" class="text-center text-muted">暂无关注的歌单，点击右上角添加</td></tr>';
            return;
        }

        tbody.innerHTML = list.map(p => {
            // type 值域（0.11.0 R3-6 扩展）：official / user / favorites /
            // own / editorial / replay / shared。非 official 一律走「自定义」
            // 兜底，新值额外给出可读文案，避免布局异常（仍渲染为单个 badge）
            const typeText = _playlistTypeText(p.type);
            const checked = p.enabled ? "checked" : "";
            const syncTime = p.last_synced_at || "从未同步";
            const platformBadge = p.platform_name
                ? `<span class="badge-platform badge ${p.platform === 'qq' ? 'bg-info' : (p.platform === 'apple' ? 'bg-danger' : 'bg-primary')}">${escapeHtml(p.platform_name)}</span> `
                : "";
            if (p.type === "import") {
                // 导入批次是虚拟歌单：不能同步也没有下载数量，只提供「查看」与「删除批次」
                const bid = batchByPlaylist[p.id];
                const viewBtn = bid != null
                    ? `<a class="btn btn-sm btn-outline-primary" href="${(window.APP_BASE || "")}/import/${bid}"><i class="bi bi-eye"></i> 查看</a>`
                    : '<span class="small text-muted">批次记录不存在</span>';
                const delBtn = bid != null
                    ? `<button class="btn btn-sm btn-outline-danger btn-delete-batch" data-batch="${bid}" data-name="${escapeHtml(p.name)}"><i class="bi bi-trash"></i></button>`
                    : "";
                return `
                <tr>
                    <td><span class="small text-muted">—</span></td>
                    <td>${platformBadge}${escapeHtml(p.name)}</td>
                    <td><span class="badge bg-secondary">${typeText}</span></td>
                    <td><span class="small text-muted">—</span></td>
                    <td>${p.track_count || 0}</td>
                    <td><small class="text-muted">${syncTime}</small></td>
                    <td>${viewBtn} ${delBtn}</td>
                </tr>
            `;
            }
            return `
                <tr>
                    <td>
                        <div class="form-check form-switch">
                            <input class="form-check-input toggle-enabled" type="checkbox" ${checked} data-id="${p.id}" data-platform="${escapeHtml(p.platform)}">
                        </div>
                    </td>
                    <td>${platformBadge}${escapeHtml(p.name)}</td>
                    <td><span class="badge ${p.type === 'official' ? 'bg-info' : 'bg-secondary'}">${typeText}</span></td>
                    <td>
                        <input type="number" class="form-control form-control-sm limit-input" value="${p.limit_count}" data-id="${p.id}" data-platform="${escapeHtml(p.platform)}" min="1" max="9999" style="width:70px">
                    </td>
                    <td>${p.track_count || 0}</td>
                    <td><small class="text-muted">${syncTime}</small></td>
                    <td>
                        <button class="btn btn-sm btn-outline-primary btn-sync" data-id="${p.id}">
                            <i class="bi bi-arrow-repeat"></i> 同步
                        </button>
                        <button class="btn btn-sm btn-outline-danger btn-delete" data-id="${p.id}" data-name="${escapeHtml(p.name)}" data-platform="${escapeHtml(p.platform)}">
                            <i class="bi bi-trash"></i>
                        </button>
                    </td>
                </tr>
            `;
        }).join("");

        bindPlaylistEvents();
    } catch (e) {
        showToast(e.message, "错误");
    }
}

function bindPlaylistEvents() {
    document.querySelectorAll(".btn-delete-batch").forEach(el => {
        el.addEventListener("click", async function() {
            const bid = this.dataset.batch;
            const name = this.dataset.name || ("批次 " + bid);
            if (!confirm(`删除导入批次「${name}」？\n批次条目与虚拟歌单会删除；已下载的歌曲和文件默认保留。`)) return;
            const delFiles = confirm("是否同时删除该批次已下载的歌曲文件与下载记录？\n确定 = 同时删除文件；取消 = 仅删除批次记录，保留文件。");
            try {
                const r = await api(`/api/import/batches/${bid}?delete_files=${delFiles ? 1 : 0}`, { method: "DELETE" });
                showToast(r.msg || "批次已删除", "已删除");
                loadPlaylists();
            } catch (e) { showToast(e.message, "删除失败"); }
        });
    });

    document.querySelectorAll(".toggle-enabled").forEach(el => {
        el.addEventListener("change", async function() {
            const id = this.dataset.id;
            try {
                await api(`/api/playlists/${id}`, {
                    method: "PUT",
                    body: JSON.stringify({ enabled: this.checked, platform: this.dataset.platform }),
                });
                showToast(this.checked ? "已启用" : "已禁用");
            } catch (e) {
                showToast(e.message, "错误");
                loadPlaylists();
            }
        });
    });

    document.querySelectorAll(".limit-input").forEach(el => {
        el.addEventListener("change", async function() {
            const id = this.dataset.id;
            try {
                await api(`/api/playlists/${id}`, {
                    method: "PUT",
                    body: JSON.stringify({ limit_count: parseInt(this.value), platform: this.dataset.platform }),
                });
                showToast("已更新下载数量");
            } catch (e) {
                showToast(e.message, "错误");
            }
        });
    });

    document.querySelectorAll(".btn-sync").forEach(el => {
        el.addEventListener("click", async function() {
            const id = this.dataset.id;
            this.disabled = true;
            this.innerHTML = '<span class="loading-spinner"></span>';
            try {
                // 同步含上游分页 + 逐首去重，15s 默认预算不足（服务端不会因中止
                // 而停止）；放宽到 3 分钟覆盖常见规模，超时文案另行改写
                const data = await api(`/api/sync/${id}`, { method: "POST", timeout: 180000 });
                showToast(data.msg, "同步结果");
            } catch (e) {
                if (isTimeoutError(e)) {
                    // 事实层：服务端同步不受客户端中止影响，仍在后台执行
                    showToast("同步仍在后台执行，请稍后刷新查看结果", "同步进行中");
                } else {
                    showToast(e.message, "错误");
                }
            } finally {
                this.disabled = false;
                this.innerHTML = '<i class="bi bi-arrow-repeat"></i> 同步';
            }
        });
    });

    document.querySelectorAll(".btn-delete").forEach(el => {
        el.addEventListener("click", async function() {
            const id = this.dataset.id;
            const name = this.dataset.name;
            if (!confirm(`确定取消关注「${name}」吗？（已下载的歌曲不受影响）`)) return;
            try {
                await api(`/api/playlists/${id}?platform=${encodeURIComponent(this.dataset.platform)}`, { method: "DELETE" });
                showToast("已删除");
                loadPlaylists();
            } catch (e) {
                showToast(e.message, "错误");
            }
        });
    });
}

// 添加歌单（我的歌单弹窗使用）
// accountId 仅收藏歌单弹窗传入（记录添加时所用账号，供同步使用）
async function addPlaylist(source, type, limit, platform = "netease", accountId = null) {
    const body = { source, type, limit, platform };
    if (accountId !== null && accountId !== undefined && accountId !== "") {
        body.account_id = parseInt(accountId, 10) || 0;
    }
    return await api("/api/playlists", {
        method: "POST",
        body: JSON.stringify(body),
    });
}

document.getElementById("btn-add-confirm").addEventListener("click", async function() {
    const source = document.getElementById("add-source").value.trim();
    const type = document.getElementById("add-type").value;
    const limit = parseInt(document.getElementById("add-limit").value) || defaultPlaylistLimit;
    const platform = document.getElementById("add-platform").value;
    if (!source) { showToast("请输入歌单 ID 或链接"); return; }

    const btn = this;
    btn.disabled = true;
    btn.innerHTML = '<span class="loading-spinner"></span> 添加中...';
    try {
        const data = await addPlaylist(source, type, limit, platform);
        showToast(data.msg, "添加成功");
        bootstrap.Modal.getInstance(document.getElementById("add-modal")).hide();
        document.getElementById("add-source").value = "";
        loadPlaylists();
    } catch (e) {
        showToast(e.message, "添加失败");
    } finally {
        btn.disabled = false;
        btn.textContent = "添加";
    }
});

// ==================================================================
// 获取收藏歌单（网易云；账号全部歌单 = 自建 + 收藏，本地分页 100 行/页）
// ==================================================================
let _favState = { platform: "", accountId: "", page: 1, pages: 0, total: 0 };
// 已勾选歌单：id → {name}（跨页保留，便于多页勾选后一次添加）
const _favSelected = new Map();
// 请求序号：切页/关弹窗时递增，响应回来若序号已变则丢弃（防旧响应覆盖）
let _favSeq = 0;
// 批量添加在途标记（期间禁止重复提交）
let _favAdding = false;

// 歌单类型文案（0.11.0）：official/user 为既有值域；其余为 Apple 媒体库
// playlist_kind 扩展值。未知值统一「自定义」，保证不产生布局异常。
const _PLAYLIST_TYPE_TEXT = {
    official: "官方榜单",
    user: "自定义",
    own: "自建歌单",
    favorites: "喜爱歌曲",
    editorial: "编辑精选",
    replay: "年度回顾",
    shared: "他人分享",
    import: "导入批次",
};

function _playlistTypeText(type) {
    return _PLAYLIST_TYPE_TEXT[type] || "自定义";
}

function _favTypeBadge(p) {
    if (Number(p.privacy) === 10) return '<span class="badge bg-danger">私密</span>';
    if (p.subscribed) return '<span class="badge bg-info">收藏</span>';
    return '<span class="badge bg-secondary">自建</span>';
}

function updateFavSelection() {
    document.getElementById("fav-count").textContent = `已选 ${_favSelected.size} 项`;
    document.getElementById("btn-fav-add").disabled =
        _favAdding || _favSelected.size === 0;
}

// 平台切换 → 重拉该平台账号别名
async function loadFavAccounts() {
    const platform = document.getElementById("fav-platform").value;
    const sel = document.getElementById("fav-account");
    const btn = document.getElementById("btn-fav-load");
    _favState.platform = platform;
    sel.innerHTML = '<option value="">加载中...</option>';
    btn.disabled = true;
    try {
        const data = await api("/api/accounts?" + new URLSearchParams({ platform }));
        const list = data.data || [];
        if (list.length === 0) {
            sel.innerHTML = '<option value="">该平台暂无账号</option>';
            btn.disabled = true;
            return;
        }
        // 显示「别名」（Account.name）
        sel.innerHTML = list.map(a =>
            `<option value="${escapeHtml(a.id)}">${escapeHtml(a.name)}</option>`).join("");
        sel.value = String(list[0].id);
        btn.disabled = false;
    } catch (e) {
        sel.innerHTML = '<option value="">加载失败</option>';
        btn.disabled = true;
        console.error("加载平台账号失败:", e);
    }
}

// 打开弹窗并加载第 1 页
document.getElementById("btn-fav-load").addEventListener("click", function() {
    const platform = document.getElementById("fav-platform").value;
    // 0.11.0（R3-8）：平台拦截已解除——四平台（含 Apple Music）均按平台分发，
    // 平台差异由后端 provider 层消化，前端仅透传平台与账号
    const sel = document.getElementById("fav-account");
    const accountId = sel.value;
    if (!accountId) { showToast("请先选择账户"); return; }

    _favState.platform = platform;
    _favState.accountId = accountId;
    _favState.page = 1;
    _favSelected.clear();
    updateFavSelection();
    const accName = sel.selectedIndex >= 0 ? sel.options[sel.selectedIndex].text : "";
    document.getElementById("fav-modal-sub").textContent =
        `${platformName(platform)} · ${accName}`;
    bootstrap.Modal.getOrCreateInstance(
        document.getElementById("fav-modal")).show();
    loadFavPlaylists(1);
});

// 加载指定页（每页 100 行）
async function loadFavPlaylists(page) {
    const seq = ++_favSeq;
    const accountId = _favState.accountId;
    const tbody = document.getElementById("fav-tbody");
    tbody.innerHTML = '<tr><td colspan="5" class="text-center text-muted"><span class="loading-spinner"></span> 加载中...</td></tr>';
    try {
        const qs = new URLSearchParams({ page, per_page: 100 });
        // 上游全量拉取 + 本地分页，服务端可能较慢，放宽到 60s
        const data = await api(`/api/accounts/${accountId}/playlists?` + qs.toString(),
                               { timeout: 60000 });
        if (seq !== _favSeq) return;   // 过期响应：丢弃

        const d = data.data || {};
        const items = d.items || [];
        const total = d.total || 0;
        const pages = d.pages || 0;
        const curPage = d.page || 1;
        _favState.page = curPage;
        _favState.pages = pages;
        _favState.total = total;

        if (items.length === 0) {
            tbody.innerHTML = '<tr><td colspan="5" class="text-center text-muted">该账号暂无歌单</td></tr>';
        } else {
            tbody.innerHTML = items.map(p => {
                const id = String(p.id);
                // 平台取当前弹窗平台（原硬编码 netease 会让其他平台误判「未添加」）
                const added = _addedMap.has(_addedKey(_favState.platform, id));
                const checked = _favSelected.has(id) ? " checked" : "";
                const disabledAttr = added ? ' disabled title="已存在于我的歌单"' : "";
                const addedBadge = added
                    ? ' <span class="badge bg-success">已添加</span>' : "";
                return `
                    <tr>
                        <td><input type="checkbox" class="form-check-input fav-check"
                            data-id="${escapeHtml(id)}" data-name="${escapeHtml(p.name)}"${checked}${disabledAttr}></td>
                        <td>${escapeHtml(p.name)}${addedBadge}</td>
                        <td>${_favTypeBadge(p)}</td>
                        <td>${p.track_count || 0}</td>
                        <td><small class="text-muted">${escapeHtml(p.creator || "--")}</small></td>
                    </tr>
                `;
            }).join("");
        }

        const info = document.getElementById("fav-page-info");
        info.textContent = `第 ${curPage} 页 / 共 ${pages} 页（总 ${total} 个）`;
        document.getElementById("btn-fav-prev").disabled = curPage <= 1;
        document.getElementById("btn-fav-next").disabled =
            pages === 0 || curPage >= pages;
        updateFavSelection();
    } catch (e) {
        if (seq !== _favSeq) return;
        tbody.innerHTML = `<tr><td colspan="5" class="text-center text-danger">加载失败：${escapeHtml(e.message)}</td></tr>`;
        showToast(e.message, "收藏歌单");
    }
}

// 勾选：事件委托绑定一次（列表每次重绘）
document.getElementById("fav-tbody").addEventListener("change", e => {
    const box = e.target.closest(".fav-check");
    if (!box) return;
    if (box.checked) {
        _favSelected.set(box.dataset.id, { name: box.dataset.name });
    } else {
        _favSelected.delete(box.dataset.id);
    }
    updateFavSelection();
});

// 全选本页（跳过已添加；包含私密歌单）
document.getElementById("btn-fav-select-all").addEventListener("click", () => {
    const boxes = Array.from(
        document.querySelectorAll("#fav-tbody .fav-check:not(:disabled)"));
    if (boxes.length === 0) return;
    const allChecked = boxes.every(b => b.checked);
    boxes.forEach(b => {
        b.checked = !allChecked;
        if (b.checked) {
            _favSelected.set(b.dataset.id, { name: b.dataset.name });
        } else {
            _favSelected.delete(b.dataset.id);
        }
    });
    updateFavSelection();
});

// 翻页（_favSelected 跨页保留）
document.getElementById("btn-fav-prev").addEventListener("click", () => {
    if (_favState.page > 1) loadFavPlaylists(_favState.page - 1);
});
document.getElementById("btn-fav-next").addEventListener("click", () => {
    if (_favState.page < _favState.pages) loadFavPlaylists(_favState.page + 1);
});

// 批量添加：逐条顺序添加（避免并发打上游）
document.getElementById("btn-fav-add").addEventListener("click", async function() {
    if (_favAdding || _favSelected.size === 0) return;
    const entries = Array.from(_favSelected.entries());
    const btn = this;
    const total = entries.length;
    _favAdding = true;
    updateFavSelection();
    let added = 0, existed = 0, failed = 0;
    let i = 0;
    for (const [id, meta] of entries) {
        i++;
        btn.textContent = `添加中 ${i}/${total}`;
        try {
            // type 固定 user（自定义歌单；official 仅用于榜单）；
            // 平台取弹窗当前平台（原硬编码 netease 会把 QQ/酷狗/Apple 歌单错平台入库）
            await addPlaylist(String(id), "user", defaultPlaylistLimit,
                              _favState.platform, _favState.accountId);
            added++;
            _addedMap.set(_addedKey(_favState.platform, id), true);
        } catch (e) {
            if (/已存在/.test(e.message)) existed++;
            else failed++;
        }
    }
    _favAdding = false;
    btn.textContent = "添加选中";
    updateFavSelection();
    showToast(`成功添加${added} 个，已存在${existed} 个，失败${failed} 个`, "收藏歌单");
    _favSelected.clear();
    await loadPlaylists();                 // 刷新我的歌单 + 重建 _addedMap
    await loadFavPlaylists(_favState.page); // 刷新弹窗内「已添加」标记
});

// 平台切换（0.11.0 R3-8）：重置选择与分页状态，再重载该平台账号
document.getElementById("fav-platform").addEventListener("change", () => {
    ++_favSeq;                       // 作废在途请求，防旧平台响应覆盖
    _favSelected.clear();            // 跨平台勾选无意义（ID 体系不同）
    _favState.page = 1;
    _favState.pages = 0;
    _favState.total = 0;
    updateFavSelection();
    const tbody = document.getElementById("fav-tbody");
    if (tbody) {
        tbody.innerHTML = '<tr><td colspan="5" class="text-center text-muted">请点击「获取收藏歌单」加载</td></tr>';
    }
    const info = document.getElementById("fav-page-info");
    if (info) info.textContent = "";
    loadFavAccounts();
});

// 关闭弹窗：作废在途请求 + 清空勾选
document.getElementById("fav-modal").addEventListener("hidden.bs.modal", () => {
    ++_favSeq;
    _favSelected.clear();
    updateFavSelection();
});

// ==================================================================
// 歌曲搜索（三平台共用一套界面，平台由下拉框选择）
// ==================================================================

// 搜索状态：表单即状态（平台/关键词/类型/每页共享一份，不再按平台记忆）
let _searchState = {
    platform: document.getElementById("search-platform").value || "netease",
    keyword: "",
    type: "song",     // song | album | playlist（仅 apple）
    limit: 50,
    page: 1,
    offset: 0,
};

// 请求序号：切换平台/重复搜索时递增，响应回来若序号已变则丢弃（防旧平台
// 的慢响应覆盖新平台结果，酷狗聚合搜索尤其慢）
let _searchSeq = 0;
// 请求在途标记：期间禁用搜索/全部下载/翻页，避免重复提交
let _searchBusy = false;
// 最近一次分页数据（单一数据源：忙碌态切换后据此重算按钮禁用态，
// 避免「请求结束时 updateSearchPagination 已按忙碌态算过一次」导致翻页永久禁用）
let _pageState = { curPage: 1, pages: 0, total: 0, hasMore: null, nextOffset: null };

function _setSearchBusy(busy) {
    _searchBusy = busy;
    document.getElementById("btn-search").disabled = busy;
    document.getElementById("btn-search-download-all").disabled = busy;
    const prev = document.getElementById("btn-search-prev");
    const next = document.getElementById("btn-search-next");
    const moreMode = _pageState.hasMore !== null && _pageState.hasMore !== undefined;
    prev.disabled = busy || _pageState.curPage <= 1;
    next.disabled = busy || (moreMode ? !_pageState.hasMore
        : (_pageState.curPage >= _pageState.pages || _pageState.pages === 0));
}

// Apple 平台 UI 切换：显示歌单类型；仅隐藏「官方排行榜」子页、排序下拉与「全部下载」
// （「热门歌单」子页保留为关键词聚合伪榜单；子页跳转由 _onDiscoverPlatformChanged 处理）
function _syncSearchPlatformUI(platform) {
    const isApple = platform === "apple";
    const plOpt = document.getElementById("search-type-playlist");
    if (plOpt) plOpt.style.display = isApple ? "" : "none";
    const typeSel = document.getElementById("search-type");
    if (!isApple && typeSel && typeSel.value === "playlist") {
        typeSel.value = "song";
        _searchState.type = "song";
    }
    document.querySelectorAll("#search-subtabs .nav-link").forEach(n => {
        if (n.dataset.subtab === "toplists") n.classList.toggle("d-none", isApple);
    });
    const orderWrap = document.getElementById("discover-order-wrap");
    if (orderWrap) orderWrap.style.display = isApple ? "none" : "";
    const hotNotice = document.getElementById("apple-hot-notice");
    if (hotNotice) hotNotice.classList.toggle("d-none", !isApple);
    _syncDownloadAllVisibility();
}

function _syncDownloadAllVisibility() {
    const btn = document.getElementById("btn-search-download-all");
    if (!btn) return;
    const type = document.getElementById("search-type").value;
    const platform = document.getElementById("search-platform").value || _searchState.platform;
    const hide = type === "album" || type === "playlist" || platform === "apple";
    btn.style.display = hide ? "none" : "";
}

// 清空结果区（同步执行，不等新响应）：切换平台/类型时立即调用，
// 避免「下拉已切到 B 平台、表格还是 A 平台数据」时点下载导致错平台入队
function _resetSearchView(text = "输入关键词后点击搜索") {
    const row = (colspan) => `<tr><td colspan="${colspan}" class="text-center text-muted">${text}</td></tr>`;
    document.getElementById("search-tbody-song").innerHTML = row(7);
    document.getElementById("search-tbody-album").innerHTML = row(6);
    document.getElementById("search-title").textContent = "搜索结果";
    document.getElementById("search-title-album").textContent = "搜索结果";
    updateSearchPagination(1, 0, 0);
}

// 作废在途请求（递增序号 + 解除忙碌态），供切换平台时使用
function _invalidateSearch() {
    _searchSeq++;
    _setSearchBusy(false);
}

// 切换平台：作废旧请求 → 清空结果/网格 → 按当前子页用新平台重拉
document.getElementById("search-platform").addEventListener("change", function() {
    const platform = this.value;
    if (platform === _searchState.platform) return;
    _searchState.platform = platform;
    _searchState.page = 1;
    _searchState.offset = 0;
    _searchState.type = document.getElementById("search-type").value || "song";
    _syncSearchPlatformUI(platform);
    _invalidateSearch();
    _resetSearchView();
    document.getElementById("search-title").textContent = `搜索结果（${platformName(platform)}）`;
    if (_searchState.keyword) {
        loadSearchResults();
    }
    _onDiscoverPlatformChanged(platform);
});

// 同步每页数量下拉框到状态
document.getElementById("search-limit").addEventListener("change", function() {
    _searchState.limit = parseInt(this.value) || 50;
    _searchState.page = 1;
    _searchState.offset = 0;
});

// 搜索按钮（以表单当前值提交）
document.getElementById("btn-search").addEventListener("click", () => {
    if (_searchBusy) return;
    const kw = document.getElementById("search-keyword").value.trim();
    if (!kw) { showToast("请输入搜索关键词"); return; }
    _searchState.platform = document.getElementById("search-platform").value;
    _searchState.type = document.getElementById("search-type").value;
    _searchState.limit = parseInt(document.getElementById("search-limit").value) || 50;
    _searchState.keyword = kw;
    _searchState.page = 1;
    _searchState.offset = 0;
    loadSearchResults();
});

// 回车搜索
document.getElementById("search-keyword").addEventListener("keypress", function(e) {
    if (e.key === "Enter") {
        e.preventDefault();
        document.getElementById("btn-search").click();
    }
});

// 切换搜索类型：重置页码、清空结果、切换表格显示
document.getElementById("search-type").addEventListener("change", function() {
    _searchState.type = this.value;
    _searchState.page = 1;
    _searchState.offset = 0;
    const isCollection = this.value === "album" || this.value === "playlist";
    document.getElementById("search-result-song").classList.toggle("d-none", isCollection);
    document.getElementById("search-result-album").classList.toggle("d-none", !isCollection);
    // "全部下载"按钮仅歌曲/歌手模式显示
    _syncDownloadAllVisibility();
    _invalidateSearch();
    _resetSearchView();
});

// 全部下载（应用排除过滤，仅歌曲/歌手模式，下载当前页）
document.getElementById("btn-search-download-all").addEventListener("click", async function() {
    const kw = _searchState.keyword;
    if (!kw) { showToast("请先输入搜索关键词"); return; }
    if (_searchBusy) return;
    const platform = _searchState.platform;
    const limit = _searchState.limit;
    const offset = _searchState.offset || ((_searchState.page - 1) * limit);
    if (!confirm(`将在【${platformName(platform)}】下载当前页搜索结果（第 ${_searchState.page} 页），并应用排除关键字过滤。确定继续？`)) return;
    const btn = this;
    btn.disabled = true;
    btn.innerHTML = '<span class="loading-spinner"></span> 下载中...';
    try {
        // 服务端逐首建连入队，耗时随页内曲目数增长：放宽到 3 分钟，
        // 与歌单同步入口取值一致（默认 15s 会在服务端仍在执行时误报超时）
        const data = await api("/api/discover/search-download", {
            method: "POST",
            body: JSON.stringify({ keyword: kw, limit, offset, platform }),
            timeout: 180000,
        });
        showToast(data.msg, "下载结果");
        // 下载后刷新当前页状态（等刷新结束，避免按钮文案与忙碌态错位）
        await loadSearchResults();
    } catch (e) {
        if (isTimeoutError(e)) {
            // 事实层：客户端中止不影响服务端，任务仍在后台入队
            showToast("下载仍在后台执行，请稍后刷新查看结果", "下载中");
        } else {
            showToast(e.message, "错误");
        }
    } finally {
        // 成功/失败都要恢复文案：否则会一直停在 spinner + 「下载中...」
        // 超时同样走这里：本按钮是页面级动作（可翻页复用），须恢复可用
        btn.innerHTML = '<i class="bi bi-cloud-arrow-down"></i> 全部下载';
        btn.disabled = _searchBusy;   // 刷新仍在途时保持禁用
    }
});

// 分页：上一页
document.getElementById("btn-search-prev").addEventListener("click", () => {
    if (_searchBusy) return;
    const limit = _searchState.limit;
    if (_searchState.offset > 0) {
        _searchState.offset = Math.max(0, _searchState.offset - limit);
        _searchState.page = Math.floor(_searchState.offset / limit) + 1;
        loadSearchResults();
    } else if (_searchState.page > 1) {
        _searchState.page--;
        loadSearchResults();
    }
});

// 分页：下一页（Apple 按 next_offset 翻页，保持 limit 不变）
document.getElementById("btn-search-next").addEventListener("click", () => {
    if (_searchBusy) return;
    const limit = _searchState.limit;
    if (_pageState.hasMore !== null && _pageState.hasMore !== undefined) {
        if (!_pageState.hasMore || _pageState.nextOffset === null || _pageState.nextOffset === undefined) return;
        _searchState.offset = _pageState.nextOffset;
        _searchState.page = Math.floor(_searchState.offset / limit) + 1;
    } else {
        _searchState.page++;
        _searchState.offset = (_searchState.page - 1) * limit;
    }
    loadSearchResults();
});

// 加载搜索结果（根据 _searchState.type 渲染不同表格）
async function loadSearchResults() {
    const keyword = _searchState.keyword;
    const type = _searchState.type;
    const limit = _searchState.limit;
    const platform = _searchState.platform;
    const offset = _searchState.offset || 0;
    const page = Math.floor(offset / limit) + 1;
    const isAlbum = type === "album";
    const isPlaylist = type === "playlist";
    const isCollection = isAlbum || isPlaylist;
    const seq = ++_searchSeq;

    // 同步下拉框状态（防止外部调用未同步）
    document.getElementById("search-type").value = type;
    document.getElementById("search-result-song").classList.toggle("d-none", isCollection);
    document.getElementById("search-result-album").classList.toggle("d-none", !isCollection);
    _syncDownloadAllVisibility();

    const tbody = document.getElementById(isCollection ? "search-tbody-album" : "search-tbody-song");
    const titleEl = document.getElementById(isCollection ? "search-title-album" : "search-title");
    titleEl.textContent = `搜索结果: ${keyword}（${platformName(platform)} · 第 ${page} 页）`;
    const colspan = isCollection ? 6 : 7;
    tbody.innerHTML = `<tr><td colspan="${colspan}" class="text-center text-muted"><span class="loading-spinner"></span> 搜索中...</td></tr>`;
    _setSearchBusy(true);

    try {
        const data = await api("/api/discover/search", {
            method: "POST",
            body: JSON.stringify({ keyword, type, limit, offset, platform }),
        });
        if (seq !== _searchSeq) return;   // 过期响应：丢弃，不写 DOM
        const d = data.data || {};
        const list = d.items || [];
        const total = d.total || 0;
        const pages = d.pages || 0;
        const curPage = d.page || page;
        const hasMore = (typeof d.has_more === "boolean") ? d.has_more : null;
        const nextOffset = (d.next_offset !== undefined && d.next_offset !== null)
            ? d.next_offset : null;
        _searchState.page = curPage;  // 同步后端返回的实际页码

        if (list.length === 0) {
            tbody.innerHTML = `<tr><td colspan="${colspan}" class="text-center text-muted">无搜索结果</td></tr>`;
            updateSearchPagination(curPage, pages, total, hasMore, nextOffset);
            return;
        }

        if (isCollection) {
            const kind = isPlaylist ? "playlist" : "album";
            const kindLabel = isPlaylist ? "歌单" : "专辑";
            tbody.innerHTML = list.map((a, idx) => {
                const pubTime = a.publish_time
                    ? new Date(a.publish_time).toLocaleDateString("zh-CN")
                    : "—";
                return `
                    <tr>
                        <td>${offset + idx + 1}</td>
                        <td>${escapeHtml(a.artist)}</td>
                        <td>${escapeHtml(a.name)}</td>
                        <td>${a.size || "—"}</td>
                        <td><small class="text-muted">${pubTime}</small></td>
                        <td>
                            <button class="btn btn-sm btn-outline-info btn-preview-album"
                                data-id="${escapeHtml(String(a.id))}" data-kind="${kind}" data-name="${escapeHtml(a.name)}">
                                <i class="bi bi-eye"></i> 预览
                            </button>
                            <button class="btn btn-sm btn-success btn-dl-album"
                                data-id="${escapeHtml(String(a.id))}" data-kind="${kind}" data-name="${escapeHtml(a.name)}">
                                <i class="bi bi-cloud-arrow-down"></i> 下载${kindLabel}
                            </button>
                        </td>
                    </tr>
                `;
            }).join("");
            bindAlbumPreview(platform);
            bindAlbumDownload(platform);
        } else {
            tbody.innerHTML = list.map((s, idx) => {
                const feeText = s.fee === 1
                    ? '<span class="badge bg-warning">VIP</span>'
                    : '<span class="badge bg-success">免费</span>';
                const statusText = s.downloaded
                    ? '<span class="badge bg-secondary">已下载</span>'
                    : '<span class="badge bg-light text-dark">未下载</span>';
                const btnDisabled = s.downloaded ? "disabled" : "";
                return `
                    <tr>
                        <td>${offset + idx + 1}</td>
                        <td>${escapeHtml(s.name)}</td>
                        <td>${escapeHtml(s.artists)}</td>
                        <td><small class="text-muted">${escapeHtml(s.album || "—")}</small></td>
                        <td>${feeText}</td>
                        <td>${statusText}</td>
                        <td>
                            <button class="btn btn-sm btn-outline-primary btn-dl-single" ${btnDisabled}
                                data-id="${escapeHtml(String(s.id))}" data-name="${escapeHtml(s.name)}"
                                data-artists="${escapeHtml(s.artists)}" data-fee="${s.fee}"
                                data-url="${escapeHtml(s.url || "")}">
                                <i class="bi bi-download"></i>
                            </button>
                        </td>
                    </tr>
                `;
            }).join("");
            bindSingleDownload(platform);
        }
        updateSearchPagination(curPage, pages, total, hasMore, nextOffset);
    } catch (e) {
        if (seq !== _searchSeq) return;   // 过期请求的错误同样忽略
        tbody.innerHTML = `<tr><td colspan="${colspan}" class="text-center text-danger">搜索失败: ${escapeHtml(e.message)}</td></tr>`;
        updateSearchPagination(1, 0, 0);
    } finally {
        if (seq === _searchSeq) _setSearchBusy(false);
    }
}

// 更新搜索分页控件（同时记录分页数据，供忙碌态切换后重算）
function updateSearchPagination(curPage, totalPages, total, hasMore = null, nextOffset = null) {
    _pageState = { curPage, pages: totalPages, total, hasMore, nextOffset };
    const info = document.getElementById("search-page-info");
    const prev = document.getElementById("btn-search-prev");
    const next = document.getElementById("btn-search-next");
    if (hasMore !== null && hasMore !== undefined) {
        // Apple：AMDL 不返回总数，按 has_more / next_offset 翻页
        info.textContent = `第 ${curPage} 页（本页 ${total} 个${hasMore ? "，还有下一页" : ""}）`;
    } else {
        info.textContent = `第 ${curPage} 页 / 共 ${totalPages} 页（总 ${total} 个）`;
    }
    prev.disabled = _searchBusy || curPage <= 1;
    next.disabled = _searchBusy || (hasMore !== null && hasMore !== undefined
        ? !hasMore : (curPage >= totalPages || totalPages === 0));
}

// 单首下载（不受排除过滤限制）；platform 取自渲染这批结果的平台，
// 不读当前下拉值，避免「切换平台后点旧行」造成错平台入队
function bindSingleDownload(platform) {
    document.querySelectorAll(".btn-dl-single").forEach(el => {
        el.addEventListener("click", async function() {
            if (this.disabled) return;
            const songId = this.dataset.id;
            const name = this.dataset.name;
            const artists = this.dataset.artists;
            const fee = parseInt(this.dataset.fee) || 0;
            const url = this.dataset.url || "";
            this.disabled = true;
            this.innerHTML = '<span class="loading-spinner"></span>';
            try {
                const body = { song_id: songId, name, artists, fee, platform };
                if (url) body.url = url;
                const data = await api("/api/discover/download-song", {
                    method: "POST",
                    body: JSON.stringify(body),
                });
                showToast(data.msg, "下载");
                // 更新按钮状态
                this.className = "btn btn-sm btn-secondary btn-dl-single";
                this.innerHTML = '<i class="bi bi-check2"></i>';
                this.disabled = true;
                // 更新状态徽章（歌曲模式：状态列索引不变）
                const statusCell = this.closest("tr").children[5];
                if (statusCell) statusCell.innerHTML = '<span class="badge bg-info">下载中</span>';
            } catch (e) {
                showToast(e.message, "错误");
                this.disabled = false;
                this.innerHTML = '<i class="bi bi-download"></i>';
            }
        });
    });
}

// 专辑/歌单下载（下载整张专辑或歌单，应用排除过滤）
function bindAlbumDownload(platform) {
    document.querySelectorAll(".btn-dl-album").forEach(el => {
        el.addEventListener("click", async function() {
            if (this.disabled) return;
            const albumId = this.dataset.id;
            const albumName = this.dataset.name;
            const kind = this.dataset.kind || "album";
            const kindLabel = kind === "playlist" ? "歌单" : "专辑";
            if (!confirm(`确定下载${kindLabel}「${albumName}」内的全部歌曲吗？\n（将应用排除关键字过滤）`)) return;
            this.disabled = true;
            const originalHtml = this.innerHTML;
            this.innerHTML = '<span class="loading-spinner"></span> 下载中...';
            try {
                const data = await api("/api/discover/album-download", {
                    method: "POST",
                    body: JSON.stringify({ album_id: albumId, album_name: albumName, platform, kind }),
                    timeout: 180000,
                });
                showToast(data.msg, kindLabel + "下载");
                this.className = "btn btn-sm btn-secondary btn-dl-album";
                this.innerHTML = '<i class="bi bi-check2"></i> 已入队';
                this.disabled = true;
            } catch (e) {
                if (isTimeoutError(e)) {
                    // 超时 ≠ 失败：服务端仍在入队，故与成功分支同一终态——
                    // 保持禁用并显示「后台处理中」（刷新页面即恢复）
                    showToast("下载仍在后台执行，请稍后刷新查看结果", "下载中");
                    this.className = "btn btn-sm btn-secondary btn-dl-album";
                    this.innerHTML = "后台处理中";
                    this.disabled = true;
                } else {
                    showToast(e.message, "错误");
                    this.disabled = false;
                    this.innerHTML = originalHtml;
                }
            }
        });
    });
}

// 专辑预览请求序号：连续点击不同专辑时丢弃过期响应（与 _searchSeq 同款）
let _previewSeq = 0;

// 专辑/歌单预览（只读展示，不下载、不应用排除过滤）
// platform 取自渲染这批结果的平台，不读当前下拉值（防「切换平台后点旧行」）
function bindAlbumPreview(platform) {
    document.querySelectorAll(".btn-preview-album").forEach(el => {
        el.addEventListener("click", async function() {
            const albumId = this.dataset.id;
            const albumName = this.dataset.name || "";
            const kind = this.dataset.kind || "album";
            const kindLabel = kind === "playlist" ? "歌单" : "专辑";
            const tbody = document.getElementById("album-preview-tbody");
            const countEl = document.getElementById("album-preview-count");
            const seq = ++_previewSeq;

            document.getElementById("album-preview-title").textContent =
                `${kindLabel}预览：${albumName}`;
            countEl.textContent = "";
            tbody.innerHTML = '<tr><td colspan="3" class="text-center text-muted"><span class="loading-spinner"></span> 加载中...</td></tr>';
            bootstrap.Modal.getOrCreateInstance(
                document.getElementById("album-preview-modal")).show();

            try {
                const qs = new URLSearchParams({ album_id: albumId, platform, kind });
                // QQ 专辑需分页聚合，默认 15s 预算不足
                const data = await api("/api/discover/album-songs?" + qs.toString(),
                                       { timeout: 60000 });
                if (seq !== _previewSeq) return;   // 过期响应：丢弃
                const items = (data.data && data.data.items) || [];
                if (items.length === 0) {
                    tbody.innerHTML = `<tr><td colspan="3" class="text-center text-muted">未获取到曲目（${kindLabel}可能为空或上游获取失败）</td></tr>`;
                } else {
                    tbody.innerHTML = items.map((t, idx) => `
                        <tr>
                            <td>${idx + 1}</td>
                            <td>${escapeHtml(t.name)}</td>
                            <td>${escapeHtml(t.artists)}</td>
                        </tr>
                    `).join("");
                }
                countEl.textContent = `共 ${items.length} 首`;
            } catch (e) {
                if (seq !== _previewSeq) return;
                tbody.innerHTML = `<tr><td colspan="3" class="text-center text-danger">获取失败：${escapeHtml(e.message)}</td></tr>`;
            }
        });
    });
}

// ==================================================================
// 发现子页（官方排行榜 / 热门歌单）——挂在「歌曲搜索」标签内
// 与搜索子页共用平台下拉；懒加载按平台隔离，切平台同步清空网格
// ==================================================================
// Apple 热门歌单默认关键词：必须与后端 api.py _APPLE_HOT_KEYWORDS[0] 一致
const APPLE_HOT_DEFAULT = "热门歌单";
// 发现页状态：子页、热门页码与筛选条件（不按平台记忆，服从「表单即状态」）
let _discoverState = {
    subtab: "search",     // search | toplists | hot
    hotPage: 1,
    cat: "全部",
    keyword: APPLE_HOT_DEFAULT,  // Apple 当前关键词（与 cat 同步）
    order: "hot",
    limit: 20,
    appleOffsets: [0],    // Apple offset 栈：第 N 页对应 appleOffsets[N-1]
};

// 发现页请求序号：切平台/切子页/改筛选条件时递增，响应回来若序号已变则丢弃
// （防跨平台误添加：QQ 响应慢，用户已切酷狗时旧响应覆盖网格会以错平台入库）
let _discoverSeq = 0;
// 分类请求独立序号：分类与网格是两个并发请求，若共用 _discoverSeq 会互相
// 作废（后发者递增后，先发的分类响应被误判为过期而丢弃 → 下拉永远只有「全部」）
let _catSeq = 0;
// 热门歌单请求在途标记：仅保护热门子页的查询/翻页按钮
let _hotBusy = false;
// 分页数据快照（忙碌态切换后据此重算按钮禁用态）
let _hotPageState = { curPage: 1, pages: 0, total: 0, hasMore: false };
// 懒加载标记：按平台隔离，切平台时清除目标平台标记以便重拉
const _toplistsLoaded = new Set();
const _hotLoaded = new Set();

function _currentPlatform() {
    return document.getElementById("search-platform").value || "netease";
}

// ---------- 子标签切换 ----------
function _switchSubtabs(subtab) {
    _discoverState.subtab = subtab;
    document.querySelectorAll("#search-subtabs .nav-link").forEach(n => {
        n.classList.toggle("active", n.dataset.subtab === subtab);
    });
    ["search", "toplists", "hot"].forEach(name => {
        const el = document.getElementById("subtab-" + name);
        if (el) el.classList.toggle("d-none", name !== subtab);
    });
    // 首次进入按当前平台懒加载（已加载过的平台直接复用网格）
    const platform = _currentPlatform();
    if (subtab === "toplists" && !_toplistsLoaded.has(platform)) {
        _toplistsLoaded.add(platform);
        loadToplists();
    } else if (subtab === "hot" && !_hotLoaded.has(platform)) {
        _hotLoaded.add(platform);
        _enterHot();
    }
}

// 进入热门子页：先取分类（据此校正 cat），再拉第一页网格。
// 串行是必要的——并行时网格可能用上一个平台的分类名请求新平台，
// 分类名在新平台不存在会静默回退「全部」，导致标题与内容不一致。
async function _enterHot() {
    await loadCategories();
    _discoverState.hotPage = 1;
    loadHotPlaylists();
}

document.querySelectorAll("#search-subtabs .nav-link").forEach(el => {
    el.addEventListener("click", function(e) {
        e.preventDefault();
        _switchSubtabs(this.dataset.subtab);
    });
});

// ---------- 平台切换后的发现页处理 ----------
function _onDiscoverPlatformChanged(platform) {
    // ① 作废在途请求（旧平台慢响应到达时 seq 已变，直接丢弃）
    _discoverSeq++;
    _catSeq++;
    _hotBusy = false;
    // ② 同步清空两块网格（防「下拉已切到 B 平台、网格还是 A 平台卡片」误添加）
    const toplistGrid = document.getElementById("toplist-grid");
    const hotGrid = document.getElementById("hot-grid");
    if (toplistGrid) toplistGrid.innerHTML = '<div class="col-12 text-center text-muted">请稍候…</div>';
    if (hotGrid) hotGrid.innerHTML = '<div class="col-12 text-center text-muted">请稍候…</div>';
    _hotPageState = { curPage: 1, pages: 0, total: 0, hasMore: false };
    _updateHotPagination(1, 0, 0);
    // ③ 清空目标平台懒加载标记（切回该平台时能重新拉取）
    _toplistsLoaded.delete(platform);
    _hotLoaded.delete(platform);
    // ④ Apple：重置关键词/offset 栈；「官方排行榜」不可用，切到 Apple 时跳「热门歌单」
    const subtab = _discoverState.subtab;
    if (platform === "apple") {
        _discoverState.appleOffsets = [0];
        _discoverState.hotPage = 1;
        _discoverState.cat = APPLE_HOT_DEFAULT;
        _discoverState.keyword = APPLE_HOT_DEFAULT;
        if (subtab === "toplists") {
            _switchSubtabs("hot");   // 唯一可用发现子页；由它触发 _enterHot（只发一次请求）
            return;
        }
    }
    // ⑤ 当前子页非搜索则按新平台重拉
    if (subtab === "toplists") {
        _toplistsLoaded.add(platform);
        loadToplists();
    } else if (subtab === "hot") {
        _hotLoaded.add(platform);
        _discoverState.hotPage = 1;
        _enterHot();
    }
}

// ---------- 分类 ----------
// Apple 词表加载失败/为空时兜底：下拉只留默认关键词，避免残留「全部」导致列表 400
function _applyAppleCatFallback(platform, sel) {
    if (platform !== "apple" || !sel) return;
    sel.innerHTML = `<option value="${APPLE_HOT_DEFAULT}">${APPLE_HOT_DEFAULT}</option>`;
    _discoverState.cat = APPLE_HOT_DEFAULT;
    _discoverState.keyword = APPLE_HOT_DEFAULT;
}

async function loadCategories() {
    const platform = _currentPlatform();
    const seq = ++_catSeq;
    const sel = document.getElementById("discover-cat");
    try {
        const data = await api("/api/discover/categories?platform=" + encodeURIComponent(platform));
        if (seq !== _catSeq) return;           // 过期响应：不写 DOM
        const cats = data.data || [];
        if (cats.length === 0) {
            _applyAppleCatFallback(platform, sel);
            return;
        }
        sel.innerHTML = cats.map(c => `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
        // 保留用户已选分类（若新平台存在该分类）
        if (cats.includes(_discoverState.cat)) {
            sel.value = _discoverState.cat;
        } else {
            _discoverState.cat = sel.value || (platform === "apple" ? APPLE_HOT_DEFAULT : "全部");
        }
        if (platform === "apple") _discoverState.keyword = _discoverState.cat;
    } catch (e) {
        if (seq !== _catSeq) return;
        console.error("加载分类失败:", e);
        _applyAppleCatFallback(platform, sel);
    }
}

// ---------- 排行榜 ----------
async function loadToplists() {
    const platform = _currentPlatform();
    const seq = ++_discoverSeq;
    const grid = document.getElementById("toplist-grid");
    grid.innerHTML = '<div class="col-12 text-center text-muted"><span class="loading-spinner"></span> 加载中...</div>';
    try {
        const data = await api("/api/discover/toplists?platform=" + encodeURIComponent(platform));
        if (seq !== _discoverSeq) return;
        const list = data.data || [];
        if (list.length === 0) {
            grid.innerHTML = '<div class="col-12 text-center text-muted">暂无数据</div>';
            return;
        }
        grid.innerHTML = list.map(t => renderCard(t, "official", "toplist", platform)).join("");
        bindAddButtons(platform);
    } catch (e) {
        if (seq !== _discoverSeq) return;
        grid.innerHTML = `<div class="col-12 text-center text-danger">加载失败: ${escapeHtml(e.message)}</div>`;
    }
}

// ---------- 热门歌单 ----------
async function loadHotPlaylists() {
    const platform = _currentPlatform();
    const isApple = platform === "apple";
    const seq = ++_discoverSeq;
    const cat = _discoverState.cat;
    const keyword = isApple ? (_discoverState.keyword || cat) : cat;
    const order = _discoverState.order;
    const limit = _discoverState.limit;
    const page = _discoverState.hotPage;
    const grid = document.getElementById("hot-grid");
    const offset = isApple ? (_discoverState.appleOffsets[page - 1] || 0) : (page - 1) * limit;

    document.getElementById("hot-title").textContent = isApple
        ? `${keyword}（关键词聚合）`
        : (cat === "全部" ? "热门歌单" : cat + "歌单") + "（" + (order === "hot" ? "热门" : "最新") + "）";
    grid.innerHTML = '<div class="col-12 text-center text-muted"><span class="loading-spinner"></span> 加载中...</div>';
    _hotBusy = true;
    _updateHotPagination(page, _hotPageState.pages, _hotPageState.total, _hotPageState.hasMore);

    try {
        const url = `/api/discover/playlists?cat=${encodeURIComponent(cat)}&limit=${limit}`
            + `&order=${encodeURIComponent(order)}`
            + (isApple ? `&offset=${offset}` : `&page=${page}`)
            + `&platform=${encodeURIComponent(platform)}`;
        const data = await api(url);
        if (seq !== _discoverSeq) return;
        const list = data.data || [];
        const total = data.total || 0;
        const pages = data.pages || 0;
        const hasMore = data.has_more === true;
        // Apple 响应 page 由 offset//limit+1 推算，跳跃时与前端页计数不一致 ⇒ 不读响应 page
        const curPage = isApple ? page : (data.page || 1);
        if (isApple && hasMore && Number.isInteger(data.next_offset) && data.next_offset > offset) {
            _discoverState.appleOffsets[page] = data.next_offset;  // 下一页槽位
        }

        if (list.length === 0) {
            grid.innerHTML = isApple
                ? `<div class="col-12 text-center text-muted">未找到与「${escapeHtml(keyword)}」相关的歌单，可切换关键词或改用「歌曲搜索 → 歌单」</div>`
                : '<div class="col-12 text-center text-muted">暂无数据</div>';
        } else {
            grid.innerHTML = list.map((p, idx) => renderCard(
                p, "user", "hot", platform, isApple ? offset + idx + 1 : undefined)).join("");
            bindAddButtons(platform);
        }
        _updateHotPagination(curPage, pages, total, hasMore);
    } catch (e) {
        if (seq !== _discoverSeq) return;
        grid.innerHTML = `<div class="col-12 text-center text-danger">加载失败: ${escapeHtml(e.message)}</div>`;
        _updateHotPagination(1, 0, 0, false);
    } finally {
        if (seq === _discoverSeq) {
            _hotBusy = false;
            // 必须重算一次：try 内那次 _updateHotPagination 是在忙碌态下算的，
            // 会把 prev/next 全按 disabled 处理；此处不清除就会永久禁用翻页
            _updateHotPagination(_hotPageState.curPage, _hotPageState.pages,
                                 _hotPageState.total, _hotPageState.hasMore);
        }
    }
}

// 更新热门歌单翻页控件（文案对酷狗合成 total 加「约」；Apple 用 has_more 翻页）
function _updateHotPagination(curPage, totalPages, total, hasMore = false) {
    _hotPageState = { curPage, pages: totalPages, total, hasMore };
    const info = document.getElementById("hot-page-info");
    const prev = document.getElementById("btn-hot-prev");
    const next = document.getElementById("btn-hot-next");
    if (!info || !prev || !next) return;
    if (_currentPlatform() === "apple") {
        info.textContent = `第 ${curPage} 页（本页 ${total} 个${hasMore ? "，还有下一页" : ""}）`;
        prev.disabled = _hotBusy || curPage <= 1;
        next.disabled = _hotBusy || !hasMore;
        return;
    }
    const totalText = _currentPlatform() === "kugou" ? `约 ${total}` : `${total}`;
    info.textContent = `第 ${curPage} 页 / 共 ${totalPages} 页（总 ${totalText} 个）`;
    prev.disabled = _hotBusy || curPage <= 1;
    next.disabled = _hotBusy || curPage >= totalPages || totalPages === 0;
}

// ---------- 卡片渲染 ----------
// item 的全部字段（name/cover/meta/creator）均来自上游，必须 escapeHtml；
// platform 取自渲染该批结果的闭包，不读下拉实时值（防跨平台误添加）
function renderCard(item, type, source, platform, position) {
    const isApple = platform === "apple";
    const added = _addedMap.has(_addedKey(platform, item.id));
    // 非歌曲类榜单（专辑/有声/MV 销量榜，后端 get_toplists 返回 addable=false）
    // 置灰添加按钮；严格等判定保证无该字段的平台（网易云/酷狗）不受影响
    const notAddable = source === "toplist" && item.addable === false;
    const playCount = item.play_count ? formatPlayCount(item.play_count) : "";
    const cover = item.cover_img_url
        ? `<img src="${escapeHtml(item.cover_img_url)}" class="card-img-top discover-cover" alt="${escapeHtml(item.name)}">`
        : `<div class="discover-cover-placeholder"><i class="bi bi-music-note-beamed"></i></div>`;
    const meta = source === "toplist"
        ? (notAddable ? "非歌曲榜" : (item.update_frequency || "排行榜"))
        : (playCount ? "播放 " + playCount : "歌单");
    let metaHtml;
    if (isApple) {
        // Apple 热门歌单：仅页内序号 + 可选音质徽章；上游无曲目数/播放量，不渲染
        const traits = Array.isArray(item.audio_traits) ? item.audio_traits : [];
        const badges = [];
        if (traits.includes("lossless") || traits.includes("hi-res-lossless")) badges.push("无损");
        if (traits.includes("atmos") || traits.includes("spatial")) badges.push("空间音频");
        const seqHtml = Number.isFinite(position) ? `<span class="me-2">#${position}</span>` : "";
        const badgeHtml = badges.map(b => `<span class="badge bg-secondary me-1">${escapeHtml(b)}</span>`).join("");
        metaHtml = `<div class="small text-muted d-block">${seqHtml}${badgeHtml}</div>`;
    } else {
        metaHtml = `<small class="text-muted d-block text-truncate">${escapeHtml(meta)}</small>`;
    }
    const creator = source === "toplist" ? "" : (item.creator || (isApple ? "Apple Music" : ""));
    const creatorHtml = creator
        ? `<small class="text-muted d-block text-truncate">${escapeHtml(creator)}</small>`
        : "";
    return `
        <div class="col-lg-2 col-md-3 col-sm-4 col-6">
            <div class="card discover-card h-100">
                ${cover}
                <div class="card-body p-2">
                    <h6 class="card-title text-truncate mb-1" title="${escapeHtml(item.name)}">${escapeHtml(item.name)}</h6>
                    ${metaHtml}
                    ${creatorHtml}
                </div>
                <div class="card-footer p-2 text-center">
                    <button class="btn btn-sm ${added || notAddable ? 'btn-secondary' : 'btn-outline-primary'} w-100 btn-add-discover"
                        data-id="${escapeHtml(String(item.id))}" data-name="${escapeHtml(item.name)}" data-type="${type}"
                        ${added || notAddable ? 'disabled' : ''}
                        ${notAddable ? 'title="该榜单为专辑/非歌曲类榜单，无歌曲列表"' : ''}>
                        ${added ? '<i class="bi bi-check2"></i> 已添加'
                            : (notAddable ? '<i class="bi bi-slash-circle"></i> 非歌曲榜'
                                : '<i class="bi bi-plus"></i> 添加')}
                    </button>
                </div>
            </div>
        </div>
    `;
}

function formatPlayCount(n) {
    if (n >= 100000000) return (n / 100000000).toFixed(1) + "亿";
    if (n >= 10000) return (n / 10000).toFixed(1) + "万";
    return String(n);
}

// 添加按钮：platform 来自渲染闭包（与 bindSingleDownload(platform) 同款）
function bindAddButtons(platform) {
    document.querySelectorAll(".btn-add-discover").forEach(el => {
        el.addEventListener("click", async function() {
            if (this.disabled) return;
            const id = this.dataset.id;
            const name = this.dataset.name;
            const type = this.dataset.type;
            this.disabled = true;
            this.innerHTML = '<span class="loading-spinner"></span>';
            try {
                const data = await addPlaylist(id, type, defaultPlaylistLimit, platform);
                showToast(data.msg, "添加成功");
                this.className = "btn btn-sm btn-secondary w-100";
                this.innerHTML = '<i class="bi bi-check2"></i> 已添加';
                _addedMap.set(_addedKey(platform, id), true);
            } catch (e) {
                showToast(e.message, "添加失败");
                this.disabled = false;
                this.innerHTML = '<i class="bi bi-plus"></i> 添加';
            }
        });
    });
}

// ---------- 筛选 / 翻页事件 ----------
// 分类与排序变更：仅重置页码，不自动请求（点「查询」才拉）
document.getElementById("discover-cat").addEventListener("change", function() {
    _discoverState.cat = this.value;
    _discoverState.keyword = this.value;
    _discoverState.hotPage = 1;
    _discoverState.appleOffsets = [0];
});

document.getElementById("discover-order").addEventListener("change", function() {
    _discoverState.order = this.value;
    _discoverState.hotPage = 1;
});

// 每页数量变更：重置页码并立即重拉
document.getElementById("discover-limit").addEventListener("change", function() {
    _discoverState.limit = parseInt(this.value) || 20;
    _discoverState.hotPage = 1;
    _discoverState.appleOffsets = [0];
    loadHotPlaylists();
});

// 查询按钮：回到第 1 页重新查询
document.getElementById("btn-discover-search").addEventListener("click", () => {
    if (_hotBusy) return;
    _discoverState.hotPage = 1;
    _discoverState.appleOffsets = [0];
    loadHotPlaylists();
});

// 翻页按钮（忙碌态忽略）
document.getElementById("btn-hot-prev").addEventListener("click", () => {
    if (_hotBusy) return;
    if (_discoverState.hotPage > 1) {
        _discoverState.hotPage--;
        loadHotPlaylists();
    }
});

document.getElementById("btn-hot-next").addEventListener("click", () => {
    if (_hotBusy) return;
    if (_currentPlatform() === "apple" && !_hotPageState.hasMore) return;
    _discoverState.hotPage++;
    loadHotPlaylists();
});

// 初始化：加载我的歌单 + 默认下载数量 + 收藏歌单账号下拉
_syncSearchPlatformUI(document.getElementById("search-platform").value || "netease");
loadPlaylists();
loadDefaultPlaylistLimit();
loadFavAccounts();

// ==================================================================
// 「添加歌单」弹窗页签：添加歌单 / 导入歌单
// ==================================================================
(function initAddModalTabs() {
    const modalEl = document.getElementById("add-modal");
    if (!modalEl) return;
    const dialog = document.getElementById("add-modal-dialog");
    const tabAdd = document.getElementById("add-tab-add");
    const tabImport = document.getElementById("add-tab-import");
    const btnAdd = document.getElementById("btn-add-confirm");
    const btnImport = document.getElementById("btn-import-confirm");
    const srcFile = document.getElementById("import-source-file");
    const srcLink = document.getElementById("import-source-link");

    function switchAddTab(tab) {
        const isImport = tab === "import";
        modalEl.querySelectorAll("[data-add-tab]").forEach(el => {
            el.classList.toggle("active", el.dataset.addTab === tab);
        });
        tabAdd.classList.toggle("d-none", isImport);
        tabImport.classList.toggle("d-none", !isImport);
        btnAdd.classList.toggle("d-none", isImport);
        btnImport.classList.toggle("d-none", !isImport);
        if (dialog) dialog.classList.toggle("modal-lg", isImport);
    }
    modalEl.querySelectorAll("[data-add-tab]").forEach(el => {
        el.addEventListener("click", () => switchAddTab(el.dataset.addTab));
    });
    // 打开弹窗时回到「添加歌单」页签（保持既有行为）
    modalEl.addEventListener("show.bs.modal", () => switchAddTab("add"));

    function syncImportSource() {
        const isLink = document.getElementById("import-src-link").checked;
        srcFile.classList.toggle("d-none", isLink);
        srcLink.classList.toggle("d-none", !isLink);
    }
    document.getElementById("import-src-file").addEventListener("change", syncImportSource);
    document.getElementById("import-src-link").addEventListener("change", syncImportSource);

    const copyBtn = document.getElementById("btn-copy-ai-guide");
    if (copyBtn) {
        copyBtn.addEventListener("click", async function() {
            const text = window._IMPORT_AI_GUIDE || "";
            try {
                await navigator.clipboard.writeText(text);
                showToast("已复制 AI 填写说明，可连同模板一起发给 AI", "成功");
            } catch (_) {
                // 非安全上下文兜底：弹出可手动复制的文本框
                window.prompt("复制以下说明发给 AI：", text);
            }
        });
    }

    if (btnImport) {
        btnImport.addEventListener("click", async function() {
            const platform = document.getElementById("import-platform").value;
            const name = document.getElementById("import-name").value.trim();
            const isLink = document.getElementById("import-src-link").checked;
            const btn = this;
            btn.disabled = true;
            btn.innerHTML = '<span class="loading-spinner"></span> 处理中...';
            try {
                let data;
                if (isLink) {
                    const link = document.getElementById("import-link").value.trim();
                    if (!link) { showToast("请粘贴歌单分享链接"); return; }
                    data = await api("/api/import/batches", {
                        method: "POST",
                        body: JSON.stringify({ source_type: "link", link, platform, name }),
                        timeout: 60000,
                    });
                } else {
                    const fileInput = document.getElementById("import-file");
                    const text = document.getElementById("import-text").value.trim();
                    if (fileInput.files && fileInput.files.length > 0) {
                        const fd = new FormData();
                        fd.append("file", fileInput.files[0]);
                        fd.append("platform", platform);
                        fd.append("name", name);
                        data = await api("/api/import/batches", {
                            method: "POST", body: fd, timeout: 60000,
                        });
                    } else if (text) {
                        data = await api("/api/import/batches", {
                            method: "POST",
                            body: JSON.stringify({ source_type: "text", content: text, platform, name }),
                            timeout: 60000,
                        });
                    } else {
                        showToast("请选择清单文件或粘贴清单文本");
                        return;
                    }
                }
                if (data.data && data.data.same_platform) {
                    // 来源与下载平台相同：切回「添加歌单」页签并回填链接
                    switchAddTab("add");
                    document.getElementById("add-source").value = data.data.link || "";
                    const addPlatform = document.getElementById("add-platform");
                    if (addPlatform) addPlatform.value = data.data.source_platform;
                    showToast(data.msg, "提示");
                    return;
                }
                showToast(data.msg, "导入成功");
                const base = window.APP_BASE || "";
                window.location.href = base + "/import/" + data.data.batch_id;
            } catch (e) {
                showToast(e.message, "导入失败");
            } finally {
                btn.disabled = false;
                btn.textContent = "开始匹配";
            }
        });
    }
})();
