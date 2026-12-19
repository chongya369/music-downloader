// 下载页逻辑（下载任务 + 下载历史）

let currentPage = 1;
let currentSubTab = "tasks";
let taskPage = 1;              // 下载任务当前页
let taskPerPage = 50;          // 下载任务每页条数（与服务端默认一致）
let _lastTaskFetchAt = 0;      // 上次成功拉取任务列表的时间（10s 兜底用）
let _lastCountsKey = "";       // 上次任务计数快照（变化才重拉列表）

// ============================================================
// 下载历史批量操作：选择集（pk → {status, name, songId}）
// ============================================================
let _selected = new Map();

// 在途状态（0.11.0 R1-9）：**已放开勾选**。下载历史页对在途记录不再硬阻断，
// 删除会路由到任务删除语义（后端 _delete_song_record 先判本行是否为在途）。
// 保留常量仅供「行级删除按钮」的文案与确认提示区分使用。
const ACTIVE_STATUSES = ["pending", "downloading", "paused"];

// 同步批量操作栏：计数文案、按钮可用态、「全选/取消全选」文案
function updateBatchBar() {
    const n = _selected.size;
    document.getElementById("batch-count").textContent = `已选 ${n} 项`;
    document.getElementById("btn-batch-delete").disabled = n === 0;
    document.getElementById("btn-batch-redownload").disabled = n === 0;
    // 当前页全部可选行均已勾选 → 显示「取消全选」，否则「全选」
    const boxes = Array.from(
        document.querySelectorAll("#song-tbody .row-check:not(:disabled)"));
    const allChecked = boxes.length > 0 && boxes.every(b => b.checked);
    document.getElementById("btn-select-all").innerHTML = allChecked
        ? '<i class="bi bi-square"></i> 取消全选'
        : '<i class="bi bi-check2-square"></i> 全选';
}

// 请求进行中禁用批量相关按钮，避免重复提交
function setBatchBusy(busy) {
    document.getElementById("btn-select-all").disabled = busy;
    document.getElementById("btn-batch-delete").disabled = busy || _selected.size === 0;
    document.getElementById("btn-batch-redownload").disabled = busy || _selected.size === 0;
}

// 子标签页切换
document.querySelectorAll("#download-tabs .nav-link").forEach(el => {
    el.addEventListener("click", function() {
        currentSubTab = this.dataset.tab;
        const tabTasks = document.getElementById("tab-tasks");
        const tabHistory = document.getElementById("tab-history");
        if (currentSubTab === "tasks") {
            tabTasks.style.display = "";
            tabHistory.style.display = "none";
            // 任务页可见时提高全局状态轮询频率（唯一轮询器在 app.js）
            setTaskStatusInterval(1000);
            loadTasks();
        } else {
            tabTasks.style.display = "none";
            tabHistory.style.display = "";
            setTaskStatusInterval(2000);
            loadSongs(1);
        }
    });
});

// 任务项骨架（名称/歌手静态渲染一次，动态字段由 updateTaskItem 更新）
function buildTaskItem(t) {
    const div = document.createElement("div");
    div.className = "task-item mb-2";
    div.dataset.pk = t.pk;
    // 操作按钮一次性建好，状态/文案由 updateTaskItem 按需刷新；
    // 点击事件统一走 #task-list 上的事件委托（见文件末尾），
    // 避免增量更新后重复绑定导致一次点击触发多次请求
    div.innerHTML = `
        <div class="d-flex justify-content-between align-items-center mb-1">
            <span class="text-truncate me-2">${escapeHtml(t.artists)} - ${escapeHtml(t.song_name)}</span>
            <span class="d-flex align-items-center gap-2 flex-shrink-0">
                <span class="badge task-status"></span>
                <button class="btn btn-sm btn-outline-warning task-priority" data-action="prioritize"
                        title="优先下载（插队）">
                    <i class="bi bi-arrow-up-circle"></i>
                </button>
                <button class="btn btn-sm btn-outline-secondary task-toggle" data-action="pause">
                    <i class="bi bi-pause-fill"></i> 暂停
                </button>
                <button class="btn btn-sm btn-outline-danger task-del" data-action="delete" title="删除任务">
                    <i class="bi bi-trash"></i>
                </button>
            </span>
        </div>
        <div class="task-error"></div>
        <div class="progress">
            <div class="progress-bar" style="width: 0%">0%</div>
        </div>
    `;
    return div;
}

// 任务状态 -> 徽章样式（paused 为 0.7.0 新增：用户暂停）
const TASK_STATUS_META = {
    downloading: { text: "下载中", cls: "bg-primary" },
    pending: { text: "等待中", cls: "bg-info" },
    paused: { text: "已暂停", cls: "bg-secondary" },
};

// 任务项动态字段的定点绘制：每类字段各自缓存上次值，值未变不写 DOM。
// 高频轮询下 DOM 写入是主要成本，且 className 写入会让该子树样式失效、
// 触发整页样式重算与布局
function paintTaskStatus(el, status, force) {
    const cache = el._ts || (el._ts = {});
    if (!force && cache.status === status) return;
    const meta = TASK_STATUS_META[status] || { text: status, cls: "bg-secondary" };
    const badge = el.querySelector(".task-status");
    badge.className = `badge task-status ${meta.cls}`;
    badge.textContent = meta.text;

    // 暂停/继续按钮随状态切换。状态可能由「暂停全部」或另一个浏览器页签改变，
    // 故每次轮询都按服务端状态校正；仅在确实变化时改 DOM，避免轮询抖动
    const toggle = el.querySelector(".task-toggle");
    const paused = status === "paused";
    const action = paused ? "resume" : "pause";
    if (toggle.dataset.action !== action) {
        toggle.dataset.action = action;
        toggle.innerHTML = paused
            ? '<i class="bi bi-play-fill"></i> 继续'
            : '<i class="bi bi-pause-fill"></i> 暂停';
        toggle.classList.toggle("btn-outline-success", paused);
        toggle.classList.toggle("btn-outline-secondary", !paused);
    }

    // 置顶按钮（0.11.0 §7.3）：pending 可点击；downloading/paused 置灰并说明原因。
    // 已置顶时图标换实心、title 改为「取消优先下载」——与删除按钮一致的图标-only 风格
    const prio = el.querySelector(".task-priority");
    if (prio) {
        const canPrioritize = status === "pending";
        const prioritized = canPrioritize && !!el._prioritized;
        prio.disabled = !canPrioritize;
        prio.dataset.action = prioritized ? "unprioritize" : "prioritize";
        prio.innerHTML = prioritized
            ? '<i class="bi bi-arrow-up-circle-fill"></i>'
            : '<i class="bi bi-arrow-up-circle"></i>';
        prio.title = prioritized
            ? "取消优先下载"
            : (canPrioritize ? "优先下载（插队）"
                             : (status === "downloading" ? "任务正在下载中，无需置顶"
                                                         : "已暂停的任务请先「继续」再置顶"));
    }
    cache.status = status;
}

function paintTaskProgress(el, pct) {
    const cache = el._ts || (el._ts = {});
    if (cache.progress === pct) return;
    const bar = el.querySelector(".progress-bar");
    bar.style.width = pct + "%";
    bar.textContent = pct + "%";
    cache.progress = pct;
}

function paintTaskError(el, msg) {
    const text = msg || "";
    const cache = el._ts || (el._ts = {});
    if (cache.error === text) return;
    el.querySelector(".task-error").innerHTML = text
        ? `<small class="text-warning d-block mb-1">${escapeHtml(text)}</small>`
        : "";
    cache.error = text;
}

// 更新任务项全部动态字段（状态 → 错误 → 进度，各自值未变即跳过）
function updateTaskItem(el, t) {
    // priority 需在 paintTaskStatus 之前写入：按钮形态由它决定
    const newPrio = !!t.priority;
    if (el._prioritized !== newPrio) el._prioritized = newPrio;
    paintTaskStatus(el, t.status);
    paintTaskError(el, t.error_msg);
    paintTaskProgress(el, t.progress || 0);
}

// 请求进行中禁用该任务项的所有按钮，避免重复点击产生并发请求
function setTaskItemBusy(el, busy) {
    el.querySelectorAll("button").forEach(b => { b.disabled = busy; });
    el.classList.toggle("opacity-50", busy);
    if (!busy) {
        // 解除忙碌时按状态重绘按钮可用性：置顶按钮仅在 pending 可点，
        // 一律 disabled=false 会破坏「downloading/paused 置灰」的语义
        const st = (el._ts && el._ts.status) || "";
        // force=true：解除忙碌后必须重绘按钮可用性（缓存里 status 未变，
        // 走缓存短路会让按钮停留在"全部可点"的错误状态）
        paintTaskStatus(el, st || "pending", true);
    }
}

// 徽章与批量按钮改用服务端聚合值（counts 恒为全量在途计数，不随分页/筛选变化）：
//   徽章 = 三项之和；「暂停全部」可用 = pending + downloading > 0；
//   「继续全部」可用 = paused > 0 或处于全局暂停态（便于清除全局标记）
function applyTaskCounts(counts, pausedAll) {
    const c = counts || {};
    const pending = c.pending || 0;
    const downloading = c.downloading || 0;
    const paused = c.paused || 0;
    document.getElementById("task-count-badge").textContent = pending + downloading + paused;
    document.getElementById("btn-pause-all").disabled = (pending + downloading) === 0;
    document.getElementById("btn-resume-all").disabled = !(paused > 0 || pausedAll);
}

// 计数快照键：用于判断「成员/状态是否变化」（新入队/完成/删除/暂停/继续都会改变它）
function countsKey(counts) {
    const c = counts || {};
    return `${c.pending || 0}/${c.downloading || 0}/${c.paused || 0}`;
}

function renderTaskPagination(total, pages) {
    renderPagination(document.getElementById("task-pagination"), total, pages,
                     taskPage, p => loadTasks(p));
}

// 加载任务列表（分页 + 增量 DOM 更新）
// 顺序一致性：后端按「下载中置顶 + created_at + pk」排序，任务状态变化会改变行序。
// 增量更新从不移动已渲染元素，故先比对 pk 序列：不一致整页重建（最多 per_page 项，
// 成本可忽略），一致时才逐项定点更新
let _loadingTasks = false;
let _reloadTasksAfter = false;   // 请求期间被丢弃的刷新请求（页码点击/每页条数/钳制）
async function loadTasks(page) {
    if (page) taskPage = page;
    if (_loadingTasks) {         // 防重入：上一次请求未返回时记为待重拉，避免丢点击
        _reloadTasksAfter = true;
        return;
    }
    _loadingTasks = true;
    try {
        const params = new URLSearchParams({ page: taskPage, per_page: taskPerPage });
        const data = await api("/api/tasks?" + params.toString());
        _lastTaskFetchAt = Date.now();

        const tasks = data.data || [];
        const total = data.total || 0;
        const pages = data.pages || 0;

        // 删掉末页唯一项后页码越界：回退到最后一页，由 finally 重拉
        if (pages > 0 && taskPage > pages) {
            taskPage = pages;
            _reloadTasksAfter = true;
            return;
        }

        applyTaskCounts(data.counts, data.paused_all);
        _lastCountsKey = countsKey(data.counts);
        renderTaskPagination(total, pages);

        const list = document.getElementById("task-list");
        if (tasks.length === 0) {
            list.innerHTML = '<p class="text-muted text-center mb-0">暂无下载任务</p>';
            return;
        }

        const rendered = Array.from(list.querySelectorAll(".task-item"));
        const sameOrder = rendered.length === tasks.length &&
            rendered.every((el, i) => el.dataset.pk === String(tasks[i].pk));

        if (sameOrder) {
            // 顺序未变：逐项定点更新（值未变的字段不写 DOM）
            rendered.forEach((el, i) => updateTaskItem(el, tasks[i]));
            return;
        }

        // 顺序变化（下载中置顶 / 新增 / 删除）：整页重建，最多 per_page 项
        const frag = document.createDocumentFragment();
        tasks.forEach(t => {
            const el = buildTaskItem(t);
            updateTaskItem(el, t);
            frag.appendChild(el);
        });
        list.innerHTML = "";
        list.appendChild(frag);
    } catch (e) {
        console.error("加载任务失败:", e);
    } finally {
        _loadingTasks = false;
        if (_reloadTasksAfter) {
            _reloadTasksAfter = false;
            loadTasks();
        }
    }
}

// 加载下载历史
async function loadSongs(page = 1) {
    currentPage = page;
    const status = document.getElementById("filter-status").value;
    const keyword = document.getElementById("filter-keyword").value.trim();
    const perPage = document.getElementById("filter-perpage").value;

    const params = new URLSearchParams({ page, per_page: perPage });
    if (status) params.set("status", status);
    if (keyword) params.set("keyword", keyword);

    try {
        const data = await api("/api/songs?" + params.toString());
        const tbody = document.getElementById("song-tbody");
        const list = data.data;

        // 列表数据成功返回后、重绘之前清空选择：请求失败时表格未重绘，
        // 若在函数开头清空会出现复选框仍勾选而选择集已空的不一致
        _selected.clear();
        updateBatchBar();

        const retryBar = document.getElementById("retry-bar");
        // retry-bar 显示逻辑：只要数据库存在失败记录就显示（不依赖当前筛选状态），
        // 让用户在任何视图下都能看到并清除失败记录
        try {
            const failedData = await api("/api/songs?status=failed&per_page=1");
            if (failedData.total > 0) {
                retryBar.classList.remove("d-none");
            } else {
                retryBar.classList.add("d-none");
            }
        } catch (e) {
            // 失败记录查询失败不影响主列表展示，默认隐藏
            retryBar.classList.add("d-none");
        }

        if (!list || list.length === 0) {
            tbody.innerHTML = '<tr><td colspan="10" class="text-center text-muted">无记录</td></tr>';
            renderPagination(document.getElementById("pagination"), 0, 1, 1, p => loadSongs(p));
            updateBatchBar();
            return;
        }

        // 平台样式映射
        const platformStyles = {
            'netease': 'background-color: #C20C0C; color: white;',
            'qq': 'background-color: #31C27C; color: white;',
            'kugou': 'background-color: #0062FF; color: white;',
            'apple': 'background-color: #FA2C56; color: white;',
        };
        const platformNames = {
            'netease': '网易云',
            'qq': 'QQ音乐',
            'kugou': '酷狗音乐',
            'apple': 'Apple Music',
        };

        tbody.innerHTML = list.map(s => {
            const time = s.downloaded_at || "--";
            const size = formatSize(s.file_size);
            const platform = s.platform || 'netease';

            // 行复选框（0.11.0 R1-9）：在途行同样可勾选，批量删除会按任务删除语义处理
            const isActive = ACTIVE_STATUSES.includes(s.status);
            const checkCell = `<input type="checkbox" class="form-check-input row-check"
                data-pk="${s.pk}" data-status="${s.status}"
                data-song="${escapeHtml(s.id)}" data-platform="${escapeHtml(platform)}"
                data-name="${escapeHtml(s.name)}"${isActive ? ' data-active="1"' : ""}>`;

            // 平台信息
            const platformName = s.platform_name || platformNames[platform] || platform;
            const platformStyle = platformStyles[platform] || 'background-color: #6c757d; color: white;';
            
            const actions = [];
            let statusCell;
            if (s.status === "failed") {
                const reason = s.error_msg || "未记录原因（历史记录）";
                statusCell = `<button class="badge btn btn-danger btn-show-fail"
                    data-name="${escapeHtml(s.name)}"
                    data-artists="${escapeHtml(s.artists)}"
                    data-reason="${escapeHtml(reason)}"
                    title="点击查看失败原因">
                    <i class="bi bi-exclamation-triangle"></i> 失败
                </button>`;
            } else {
                statusCell = statusBadge(s.status);
            }
            if (s.status === "failed") {
                // 带平台提交：Song 是 (id, platform) 复合主键，同 id 双平台并存时
                // 仅按 id 重试会误命中另一平台的同号歌
                actions.push(`<button class="btn btn-sm btn-outline-warning btn-retry" data-id="${s.id}" data-platform="${escapeHtml(platform)}"><i class="bi bi-arrow-clockwise"></i> 重试</button>`);
            }
            // 按钮文案区分（0.11.0 R1-9）：在途行删的是「任务」，终态行删的是「记录」
            const delTitle = isActive ? "删除任务（中止下载并清理临时文件）" : "删除记录";
            actions.push(`<button class="btn btn-sm btn-outline-danger btn-delete-song" data-id="${s.pk}"
                data-status="${s.status}"
                data-name="${escapeHtml(s.name)}"
                data-artists="${escapeHtml(s.artists)}"
                title="${delTitle}"><i class="bi bi-trash"></i></button>`);
            return `
                <tr>
                    <td>${checkCell}</td>
                    <td><span class="badge" style="${platformStyle}">${escapeHtml(platformName)}</span></td>
                    <td>${escapeHtml(s.name)}</td>
                    <td>${escapeHtml(s.artists)}</td>
                    <td><small class="text-muted">${escapeHtml(s.playlist_name || '--')}</small></td>
                    <td>${s.quality || '--'}</td>
                    <td>${size}</td>
                    <td><small>${time}</small></td>
                    <td>${statusCell}</td>
                    <td>${actions.join(" ")}</td>
                </tr>
            `;
        }).join("");

        renderPagination(document.getElementById("pagination"), data.total, data.pages,
                         currentPage, p => loadSongs(p));
        bindSongEvents();
        updateBatchBar();
    } catch (e) {
        showToast(e.message, "错误");
    }
}

// 通用分页控件（历史列表与任务列表共用）
//   el     —— 容器 <ul>
//   total  —— 记录总数（0 时直接清空，即使 pages 被算成 1）
//   pages  —— 总页数（≤1 不渲染）
//   cur    —— 当前页
//   onPage —— 点击页码的回调；用 data-page + 容器级事件委托传递（内联
//             onclick 无法携带函数引用，且共用控件不能写死某个加载函数）
function renderPagination(el, total, pages, cur, onPage) {
    if (!el) return;
    if (!total || pages <= 1) {
        el.innerHTML = "";
        return;
    }
    // 收集待渲染的分页项：{ p, label, type }
    //   type: "num" 可点击页码 | "prev"/"next" 上下页 | "gap" 省略号
    const items = [];
    const push = (p, label, type) => items.push({ p, label, type });

    push(cur - 1, "«", "prev");

    // 首页
    push(1, "1", "num");
    // 前省略号：当前页左侧距离首页超过一定范围时显示
    if (cur - 3 > 2) push(null, "…", "gap");

    // 当前页前后各 2 个页码（夹在首页与末页之间）
    const start = Math.max(2, cur - 2);
    const end = Math.min(pages - 1, cur + 2);
    for (let i = start; i <= end; i++) push(i, String(i), "num");

    // 后省略号：当前页右侧距离末页超过一定范围时显示
    if (cur + 3 < pages - 1) push(null, "…", "gap");

    // 末页
    if (pages > 1) push(pages, String(pages), "num");

    push(cur + 1, "»", "next");

    el.innerHTML = items.map(it => {
        if (it.type === "gap") {
            return `<li class="page-item disabled"><span class="page-link">${it.label}</span></li>`;
        }
        const disabled = (it.type === "prev" && cur <= 1) || (it.type === "next" && cur >= pages);
        if (disabled) {
            return `<li class="page-item disabled"><span class="page-link">${it.label}</span></li>`;
        }
        const active = it.p === cur ? "active" : "";
        return `<li class="page-item ${active}"><a class="page-link" href="#" data-page="${it.p}">${it.label}</a></li>`;
    }).join("");

    // 事件委托只绑定一次；回调随每次渲染更新（两个列表各用自己的容器，互不影响）
    el._onPage = onPage;
    if (!el._pagerBound) {
        el._pagerBound = true;
        el.addEventListener("click", e => {
            const a = e.target.closest("a[data-page]");
            if (!a) return;
            e.preventDefault();
            const p = parseInt(a.dataset.page, 10);
            if (!Number.isNaN(p) && typeof el._onPage === "function") el._onPage(p);
        });
    }
}

function bindSongEvents() {
    document.querySelectorAll(".btn-retry").forEach(el => {
        el.addEventListener("click", async function() {
            // song_id 字符串透传（QQ songmid 为非数字字符串，parseInt 会截断）
            const id = this.dataset.id;
            // platform 一并提交（空串 = 全部平台，与旧行为一致）
            const platform = this.dataset.platform || "";
            try {
                const data = await api("/api/retry", {
                    method: "POST",
                    body: JSON.stringify({ song_ids: [id], platform }),
                });
                showToast(data.msg, "重试");
                loadSongs(currentPage);
            } catch (e) {
                showToast(e.message, "错误");
            }
        });
    });

    document.querySelectorAll(".btn-delete-song").forEach(el => {
        el.addEventListener("click", function() {
            const id = this.dataset.id;
            const status = this.dataset.status;
            // 在途行（0.11.0 R1-9）：走任务删除语义——中止传输并清理 .part，
            // 不提供「同时删除文件」（尚无成品文件，后端亦忽略该参数）
            if (ACTIVE_STATUSES.includes(status)) {
                if (!confirm("确定删除该在途任务？\n正在下载的任务会立即停止，已下载的临时文件会被清理。")) return;
                handleDeleteSong(id, false);
                return;
            }
            if (status === "success") {
                // 成功记录：弹窗询问是否同时删除音乐文件
                document.getElementById("delete-song-name").textContent = this.dataset.name || "";
                document.getElementById("delete-song-artists").textContent = this.dataset.artists || "";
                deleteTarget = { id };
                bootstrap.Modal.getOrCreateInstance(document.getElementById("delete-song-modal")).show();
            } else {
                // 失败/跳过记录：无有效音乐文件，直接确认删除
                if (!confirm("确定删除这条记录？")) return;
                handleDeleteSong(id, false);
            }
        });
    });

    document.querySelectorAll(".btn-show-fail").forEach(el => {
        el.addEventListener("click", function() {
            document.getElementById("fail-song-name").textContent = this.dataset.name;
            document.getElementById("fail-song-artists").textContent = this.dataset.artists;
            document.getElementById("fail-reason-text").textContent = this.dataset.reason;
            bootstrap.Modal.getOrCreateInstance(document.getElementById("fail-reason-modal")).show();
        });
    });
}

// 删除下载记录（deleteFile=true 时同时删除本地音乐文件）
let deleteTarget = null; // 待删除记录 {id}

async function handleDeleteSong(id, deleteFile) {
    try {
        const url = deleteFile ? `/api/songs/${id}?delete_file=1` : `/api/songs/${id}`;
        const data = await api(url, { method: "DELETE" });
        showToast(data.msg || "已删除", "删除");
        loadSongs(currentPage);
    } catch (e) {
        showToast(e.message, "错误");
    }
}

// 删除确认弹窗按钮（弹窗为静态节点，绑定一次即可）
document.getElementById("btn-delete-record-only").addEventListener("click", function() {
    bootstrap.Modal.getOrCreateInstance(document.getElementById("delete-song-modal")).hide();
    if (deleteTarget) handleDeleteSong(deleteTarget.id, false);
    deleteTarget = null;
});
document.getElementById("btn-delete-with-file").addEventListener("click", function() {
    bootstrap.Modal.getOrCreateInstance(document.getElementById("delete-song-modal")).hide();
    if (deleteTarget) handleDeleteSong(deleteTarget.id, true);
    deleteTarget = null;
});

// 全部重试
document.getElementById("btn-retry-all").addEventListener("click", async function() {
    if (!confirm("确定重试所有失败歌曲？")) return;
    const btn = this;
    btn.disabled = true;
    try {
        const data = await api("/api/retry", { method: "POST", body: JSON.stringify({}) });
        showToast(data.msg, "重试");
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        btn.disabled = false;
    }
});

// 查询按钮
document.getElementById("btn-search").addEventListener("click", () => loadSongs(1));

// 清除所有失败记录
document.getElementById("btn-clear-failed").addEventListener("click", async function() {
    if (!confirm("确定清除所有失败记录？此操作不可恢复，清除后这些歌曲可重新下载。")) return;
    const btn = this;
    btn.disabled = true;
    try {
        const data = await api("/api/songs/failed", { method: "DELETE" });
        showToast(data.msg, "清除");
        loadSongs(currentPage);
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        btn.disabled = false;
    }
});

// 回车搜索
document.getElementById("filter-keyword").addEventListener("keypress", e => {
    if (e.key === "Enter") loadSongs(1);
});

// ============================================================
// 下载历史批量操作（行选择 / 全选 / 批量删除 / 批量重下）
// ============================================================
// 行选择：事件委托绑定一次（列表每次重绘，逐行绑定会重复或丢失）
document.getElementById("song-tbody").addEventListener("change", e => {
    const box = e.target.closest(".row-check");
    if (!box) return;
    if (box.checked) {
        _selected.set(box.dataset.pk, {
            status: box.dataset.status,
            name: box.dataset.name,
            songId: box.dataset.song,
            platform: box.dataset.platform,
        });
    } else {
        _selected.delete(box.dataset.pk);
    }
    updateBatchBar();
});

// 全选 / 取消全选当前页（跳过禁用行）
document.getElementById("btn-select-all").addEventListener("click", () => {
    const boxes = Array.from(
        document.querySelectorAll("#song-tbody .row-check:not(:disabled)"));
    if (boxes.length === 0) return;
    const allChecked = boxes.every(b => b.checked);
    boxes.forEach(b => {
        b.checked = !allChecked;
        if (b.checked) {
            _selected.set(b.dataset.pk, {
                status: b.dataset.status,
                name: b.dataset.name,
                songId: b.dataset.song,
                platform: b.dataset.platform,
            });
        } else {
            _selected.delete(b.dataset.pk);
        }
    });
    updateBatchBar();
});

// 批量删除：全部状态都经过弹窗确认（级联删文件不只影响成功记录，
// 失败记录所在的歌同样可能删文件）
document.getElementById("btn-batch-delete").addEventListener("click", () => {
    const n = _selected.size;
    if (n === 0) return;
    // 与后端一致按 (song_id, platform) 去重：Song 是复合主键，
    // 仅按 songId 去重会把跨平台撞号的两首歌算成一首
    const songs = new Set(Array.from(_selected.values())
        .map(v => `${v.platform || "netease"}:${v.songId}`));
    // 在途行（0.11.0 R1-9）：批量删除会按任务删除语义处理（中止 + 清理 .part）
    const activeN = Array.from(_selected.values())
        .filter(v => ACTIVE_STATUSES.includes(v.status)).length;
    let summary = `已选中 ${n} 条记录，涉及 ${songs.size} 首歌曲`;
    if (activeN > 0) summary += `（其中 ${activeN} 条在途任务将被中止并清理临时文件）`;
    document.getElementById("batch-delete-summary").textContent = summary;
    bootstrap.Modal.getOrCreateInstance(
        document.getElementById("batch-delete-modal")).show();
});

document.getElementById("btn-batch-record-only").addEventListener("click", () => {
    bootstrap.Modal.getOrCreateInstance(
        document.getElementById("batch-delete-modal")).hide();
    runBatchDelete(false);
});

document.getElementById("btn-batch-with-file").addEventListener("click", () => {
    bootstrap.Modal.getOrCreateInstance(
        document.getElementById("batch-delete-modal")).hide();
    runBatchDelete(true);
});

// 批量重新下载：保留 / 删除本地文件二选一
document.getElementById("btn-batch-redownload").addEventListener("click", () => {
    const n = _selected.size;
    if (n === 0) return;
    document.getElementById("batch-redownload-summary").textContent =
        `已选中 ${n} 条记录`;
    bootstrap.Modal.getOrCreateInstance(
        document.getElementById("batch-redownload-modal")).show();
});

document.getElementById("btn-redownload-keep-file").addEventListener("click", () => {
    bootstrap.Modal.getOrCreateInstance(
        document.getElementById("batch-redownload-modal")).hide();
    runRedownload(false);
});

document.getElementById("btn-redownload-delete-file").addEventListener("click", () => {
    bootstrap.Modal.getOrCreateInstance(
        document.getElementById("batch-redownload-modal")).hide();
    runRedownload(true);
});

async function runBatchDelete(deleteFile) {
    const pks = Array.from(_selected.keys());
    if (pks.length === 0) return;
    setBatchBusy(true);
    try {
        // 逐条处理且删文件分支含文件 IO：500 条上限下默认 15s 不够，
        // 与同步类长请求同款给 120s（服务端不因前端中止而中断）
        const data = await api("/api/songs/batch-delete", {
            method: "POST",
            body: JSON.stringify({ pks, delete_file: deleteFile }),
            timeout: 120000,
        });
        const d = data.data || {};
        let msg = data.msg || "已删除";
        if (d.failed > 0 && Array.isArray(d.details) && d.details.length > 0) {
            const first = d.details.slice(0, 3)
                .map(x => `${x.msg}（pk=${x.pk}）`).join("；");
            msg += `；失败示例：${first}`;
        }
        showToast(msg, "批量删除");
        await loadSongs(currentPage);
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        setBatchBusy(false);
        updateBatchBar();
    }
}

async function runRedownload(deleteFile) {
    const pks = Array.from(_selected.keys());
    if (pks.length === 0) return;
    setBatchBusy(true);
    try {
        // 删文件在服务端同一请求内先执行再入队（不借助 batch-delete，
        // 后者删文件分支会级联删除任务行导致无记录可重下）
        // 逐条删文件 + 入队：500 条上限下默认 15s 不够，给 120s
        const data = await api("/api/songs/redownload", {
            method: "POST",
            body: JSON.stringify({ pks, delete_file: deleteFile }),
            timeout: 120000,
        });
        showToast(data.msg || "已重新加入下载队列", "重新下载");
        await loadSongs(currentPage);
    } catch (e) {
        showToast(e.message, "错误");
    } finally {
        setBatchBusy(false);
        updateBatchBar();
    }
}

// escapeHtml / formatSize / statusBadge 已收敛至全局 app.js（L8），
// 此处不再定义本地副本。

// ============================================================
// 任务控制：暂停 / 继续 / 删除（单任务 + 批量）
// ============================================================
// 事件委托：任务项由轮询增量创建/销毁，逐个绑定会重复或者丢失；
// 统一挂在容器上，一次绑定长期有效
document.getElementById("task-list").addEventListener("click", async e => {
    const btn = e.target.closest("[data-action]");
    if (!btn || btn.disabled) return;
    const item = btn.closest(".task-item");
    if (!item) return;

    const pk = item.dataset.pk;
    const action = btn.dataset.action;
    if (action === "delete") {
        if (!confirm("确定删除该下载任务？\n正在下载的任务会立即停止，已下载的临时文件会被清理。")) return;
    }

    setTaskItemBusy(item, true);
    try {
        // 置顶 / 取消置顶（0.11.0 需求 2）：取消置顶用 DELETE，其余用 POST
        let data;
        if (action === "unprioritize") {
            data = await api(`/api/tasks/${pk}/prioritize`, { method: "DELETE" });
        } else if (action === "prioritize") {
            data = await api(`/api/tasks/${pk}/prioritize`, { method: "POST" });
        } else if (action === "delete") {
            data = await api(`/api/tasks/${pk}`, { method: "DELETE" });
        } else {
            data = await api(`/api/tasks/${pk}/${action}`, { method: "POST" });
        }
        showToast(data.msg, "下载任务");
        await loadTasks();
    } catch (err) {
        showToast(err.message, "错误");
    } finally {
        // loadTasks 可能已移除该元素（删除成功），hasAttribute 判断避免操作脱离节点
        if (item.isConnected) setTaskItemBusy(item, false);
    }
});

// 暂停全部：当前下载中的会立即停止，已下载部分保留（继续时断点续传）
document.getElementById("btn-pause-all").addEventListener("click", async function() {
    if (!confirm("确定暂停全部下载任务？\n当前正在下载的任务会立即停止，已下载部分保留，继续时可断点续传。")) return;
    this.disabled = true;
    try {
        const data = await api("/api/tasks/pause-all", { method: "POST" });
        showToast(data.msg, "暂停");
        await loadTasks();          // 由 loadTasks 重算按钮可用性
    } catch (e) {
        showToast(e.message, "错误");
        this.disabled = false;      // 出错时恢复可点击，交由下次轮询校正
    }
});

// 继续全部
document.getElementById("btn-resume-all").addEventListener("click", async function() {
    this.disabled = true;
    try {
        const data = await api("/api/tasks/resume-all", { method: "POST" });
        showToast(data.msg, "继续");
        await loadTasks();
    } catch (e) {
        showToast(e.message, "错误");
        this.disabled = false;
    }
});

// 每页条数变更：回到第 1 页重拉
document.getElementById("task-perpage").addEventListener("change", function() {
    taskPerPage = parseInt(this.value, 10) || 50;
    loadTasks(1);
});

// ============================================================
// 事件驱动的任务列表刷新（订阅 app.js 的唯一轮询器）
// ============================================================
// 每轮轻量状态只做两件事：①按 downloading.pk 定点改进度（不重拉列表）；
// ②counts 变化时重拉当前页。不改变 counts 的字段变化（如小时限额挂起时
// status 保持 pending 但写入 error_msg）由 10s 兜底覆盖。
document.addEventListener("deen:taskstatus", e => {
    const d = e.detail || {};

    // 徽章/批量按钮在两个子标签下都可见，始终更新
    applyTaskCounts(d.counts, d.paused_all);

    // ① 定点进度：仅当前页存在该任务时写，且值未变不写 DOM
    if (d.downloading) {
        const el = document.querySelector(
            `#task-list .task-item[data-pk="${d.downloading.pk}"]`);
        if (el) {
            paintTaskStatus(el, "downloading");
            paintTaskProgress(el, d.downloading.progress || 0);
        }
    }

    if (currentSubTab !== "tasks") return;   // 列表不可见时不重拉

    // ② counts 变化 → 成员/状态必有变化，重拉当前页
    const key = countsKey(d.counts);
    if (key !== _lastCountsKey) {
        _lastCountsKey = key;
        loadTasks();
        return;
    }
    // ③ 兜底：counts 未变但可能有个别字段变化，最多 10s 校正一次
    if (Date.now() - _lastTaskFetchAt >= 10000) loadTasks();
});

// 初始化：任务列表立即加载；下载历史懒加载（首次切到历史标签再 loadSongs，
// 省掉首屏 2 个请求）。任务子标签默认可见，故轮询间隔直接设为 1s。
loadTasks();
setTaskStatusInterval(1000);
