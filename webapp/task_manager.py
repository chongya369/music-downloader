"""下载任务调度器

职责：
1. APScheduler 定时扫描已启用的歌单，发现新歌入队
2. 后台下载工作线程串行处理任务队列（避免网易云风控）
3. 多账号管理：接力模式 / 轮询模式
4. 失败任务记录到 songs 表（status=failed），支持重试
5. 进度通过 DownloadTask 表实时更新，前端轮询读取

线程安全说明：
- 数据库改为 sqlite3 直连：每次操作在同一线程内新建连接并关闭
  （check_same_thread 默认 True），天然线程安全，无需 session 或 app_context
- 路径解析：HTTP 请求内取 current_app.config["DB_PATH"]；worker 线程与定时
  任务回落进程级兜底路径（见 models.get_db_path），因此本模块不再持有 app
"""

import inspect
import logging
import queue
import random
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler

import models
from models import (
    ACTIVE_TASK_STATUSES,
    APPLE_PLATFORM,
    PLATFORMS,
    RUNNABLE_TASK_STATUSES,
    Account,
    DownloadTask,
    Playlist,
    Setting,
    Song,
    db_conn,
    get_api_base_url,
)
from core.downloader import (
    DownloadAborted,
    Downloader,
    FileConflictError,
    build_filename,
    compute_target_path,
    sanitize_filename,
)
from core.audio_identity import quality_label, same_track
from core.metadata import write_tags
from core.path_template import (
    render as render_path_template,
    variables as path_template_vars,
)
from core.filename_template import (
    render as render_filename_template,
    variables as filename_template_vars,
)
from core.paths import resolve_output_dir as _paths_resolve_output_dir
from core.paths import runtime_root
from core.providers.netease import NeteaseProvider
from core.providers import get_provider
from core.apple.playlist_adapter import ApplePlaylistAdapter
from core.apple.media_library_adapter import (
    AppleLibraryPlaylistAdapter,
    is_library_playlist_id,
)
from failure_reasons import (
    ReasonCode,
    TERMINAL_REASONS,
    classify_fetch,
    classify_transfer,
    render,
)

logger = logging.getLogger(__name__)

# 项目根目录（code/client），用于解析相对路径的 output_dir
# frozen: PyInstaller 打包后用 exe 同级目录作为根目录
if getattr(sys, "frozen", False):
    _ROOT = Path(sys.executable).resolve().parent
else:
    _ROOT = Path(__file__).resolve().parent.parent

# 所有账号达每小时限额时，暂停下载的时长（秒）
_HOURLY_PAUSE_SECONDS = 1800

# 入队互斥锁（#17）：三处入队入口（_sync_playlist / download_single_song /
# retry_failed）的「查重 → 插入 → put 队列」临界区必须整体原子，否则定时同步
# 与手动重试并发时可产生同歌双 pending 任务（worker 串行处理两次）。
# 0.8.3 起 _sync_playlist 由「逐首一次性提交」改为「整批单事务提交」，临界区
# 相应扩大为一个歌单的全部写事务（200 首约数十毫秒，search/单曲入口会短暂
# 等待）；队列 put 仍在锁内且在事务提交之后，保证"已入队者必可被查重看到"。
_enqueue_lock = threading.Lock()

# 单事务最多落库行数：limit_count 上限 9999，超限拆多个事务以限制写锁持有时间
_SYNC_BATCH_ROWS = 5000

# 上游拉取失败的统一原因文案（供 API 组装「歌单「X」同步失败：...」）
_SYNC_FETCH_FAIL_REASON = "无法获取歌单详情（上游无响应或歌单不存在）"

# 待清理登记的轮询周期（秒）。清理是低频补漏动作（正常路径由删除接口即时
# 删行、worker 收尾即时清理），取 5s 既不拖慢「暂停后删除」的 .part 回收，
# 也不会成为数据库热点。
_CLEANUP_INTERVAL_SECONDS = 5.0


class SyncBusyError(RuntimeError):
    """同一歌单已有同步在执行（互斥拒绝；手动入口据此返回明确提示）"""


class _PriorityTaskQueue:
    """下载队列：两级优先级队列封装（0.11.0 需求 2）

    对外保持「元素即 pk」的既有语义（既有测试与 drain 工具直接 put/get pk），
    内部按 ``(-priority, 入队序号, pk)`` 三元组排序：

    - ``priority=1``（置顶）先于 ``priority=0``；
    - 同优先级按入队序号升序，等价于原 FIFO 行为（未置顶时零行为变更）；
    - ``pk`` 作最终 tie-breaker（入队序号唯一，实际不会走到）。

    惰性失效所需的「pk → 最新入队序号」映射由 ``TaskManager`` 持有并在统一
    入队封装内更新；本类只负责排序与取出，**不做失效判定**——判定必须在
    worker 的 ``try`` 块内进行，否则 ``task_done()`` 会漏调，破坏
    ``get`` / ``task_done`` 配对语义。
    """

    def __init__(self) -> None:
        self._pq: queue.PriorityQueue = queue.PriorityQueue()
        self._seq_lock = threading.Lock()
        self._seq = 0

    def put(self, pk: int, priority: int = 0) -> int:
        """入队并返回本次分配的入队序号（进程内单调递增）"""
        with self._seq_lock:
            self._seq += 1
            seq = self._seq
        self._pq.put((-_to_priority(priority), seq, int(pk)))
        return seq

    def get_entry(self, timeout: float | None = None) -> tuple[int, int]:
        """出队并返回 ``(入队序号, pk)``；空队列按 timeout 抛 ``queue.Empty``"""
        if timeout is None:
            _neg_pri, seq, pk = self._pq.get()
        else:
            _neg_pri, seq, pk = self._pq.get(timeout=timeout)
        return seq, pk

    def get(self, timeout: float | None = None) -> int:
        """出队只返回 pk（既有调用点兼容：``drain`` / 测试工具）"""
        return self.get_entry(timeout)[1]

    def get_nowait(self) -> int:
        _neg_pri, _seq, pk = self._pq.get_nowait()
        return pk

    def task_done(self) -> None:
        self._pq.task_done()

    def join(self) -> None:
        self._pq.join()

    def empty(self) -> bool:
        return self._pq.empty()

    def qsize(self) -> int:
        return self._pq.qsize()


def _to_priority(value) -> int:
    """优先级归一：仅两级，非 1 一律按 0（脏值不得破坏排序）"""
    try:
        return 1 if int(value or 0) > 0 else 0
    except (TypeError, ValueError):
        return 0


def _month_start() -> datetime:
    """本月 1 号 0 点（用于额度统计）"""
    now = datetime.now()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _hour_start() -> datetime:
    """当前自然小时的 0 分 0 秒（用于每小时限额统计）"""
    now = datetime.now()
    return now.replace(minute=0, second=0, microsecond=0)


def _setting_int(key: str, default: int) -> int:
    """读取整型设置项；坏值记日志并回退默认值。"""
    try:
        return int(Setting.get(key, str(default)))
    except (TypeError, ValueError):
        logger.warning("设置项 %s 值非法，回退默认 %s", key, default)
        return default


def _safe_int(value, default: int) -> int:
    """安全解析整数：非数字/None 返回 default

    fee 列在 SQLite 动态类型下可能存任意文本，重试统计不容忍脏值中断
    （int() 抛 ValueError 会穿透 retry_failed 的歌曲遍历，整个重试请求 500）。
    """
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _describe_download_failure(downloader, tried_n: int) -> tuple[str, str]:
    """downloader.download() 返回 None 时的 (reason_code, 失败文案)

    download() 重试耗尽只返回 None，末次原因在 downloader.last_error。
    分类与文案统一由 ``failure_reasons`` 生成（方案 0.8.5）：
    大小不足、HTTP 状态、超时、连接中断、本地写入等各自成码，
    本地写入（transfer.local_io）为终态，调用方据此不换号。
    """
    err = getattr(downloader, "last_error", None)   # 旧打桩对象无此属性
    code, detail = classify_transfer(err)
    return code, render(code, detail, tried_n=tried_n)


def _fetch_meta_with_retry(client, sid: str, write_lyric: bool, retries: int = 1,
                           abort_check=None):
    """获取歌曲详情与歌词；空结果短暂等待后重试（默认 1 次）

    上游接口偶发瞬时失败会静默返回空（设计上不阻断下载），导致封面/
    歌词等元数据缺失；此处对空结果做一次兜底重试，仍为空则按现状继续。

    ``abort_check``（0.11.0 需求 4，窗口 3）：重试前的 ``sleep(1)`` 改为分段
    等待，且 ``get_song_detail`` / ``get_lyric`` 经 provider 的 ``abort_check``
    透传走可放弃请求；命中即抛 ``DownloadAborted``（不当作元数据缺失）。

    Returns:
        (meta, lyric, tlyric)：meta 为详情 dict（可能为空），歌词为字符串
    """
    from core.abortable import check_abort, sleep_abortable
    from core.downloader import DownloadAborted

    def _exc():
        return DownloadAborted(None)

    meta, lyric, tlyric = {}, "", ""
    for attempt in range(retries + 1):
        if attempt:
            # 分段等待：整段 sleep(1) 会让暂停多等 1s
            sleep_abortable(1, abort_check, _exc)
        check_abort(abort_check, _exc)
        details = client.get_song_detail([sid], abort_check=abort_check)
        meta = details[0] if details else {}
        if write_lyric:
            info = client.get_lyric(sid, abort_check=abort_check)
            lyric = info.get("lrc", "")
            tlyric = info.get("tlyric", "")
        detail_ok = bool(meta.get("title") or meta.get("album") or meta.get("cover_url"))
        lyric_ok = (not write_lyric) or bool(lyric)
        if detail_ok and lyric_ok:
            break
    return meta, lyric, tlyric


def _parse_sync_times(raw: str) -> list[tuple[int, int]]:
    """解析 "03:00,09:00,21:00" 为 [(3,0),(9,0),(21,0)]

    非法格式会被跳过，返回去重后的列表（按时间顺序）。
    """
    result = []
    seen = set()
    for part in (raw or "").split(","):
        part = part.strip()
        m = re.match(r"^(\d{1,2}):(\d{1,2})$", part)
        if not m:
            continue
        h, mi = int(m.group(1)), int(m.group(2))
        if h > 23 or mi > 59:
            continue
        if (h, mi) in seen:
            continue
        seen.add((h, mi))
        result.append((h, mi))
    result.sort()
    return result


class AccountSelector:
    """账号选择器：管理多账号下载调度

    接力模式（fallback）：维护当前账号指针，达额度或失败时切换到下一个
    轮询模式（round_robin）：维护全局计数器，每个新任务按顺序分配账号

    账号会被跳过的条件（任一满足）：
    - 月额度已满（quota_limit>0 且本月成功数已达）
    - 小时限额已满（hourly_limit>0 且本自然小时成功数已达）
    """

    def __init__(self):
        self._lock = threading.Lock()
        # 接力模式：当前账号 ID 指针（None 表示尚未初始化）
        self._fallback_current_id: int | None = None
        # 轮询模式：全局计数器
        self._rr_counter = 0

    def _get_enabled_accounts(self, platform: str = "netease") -> list[Account]:
        """获取指定平台所有启用的账号（按 sort_order 升序排序）"""
        return models.list_accounts(platform=platform, only_enabled=True)

    def _filter_by_vip_preference(self, accounts: list[Account], prefer_non_vip: bool, fee: int) -> list[Account]:
        """按 VIP 偏好过滤账号列表

        - prefer_non_vip=False：不做过滤，返回原列表
        - prefer_non_vip=True + fee=1（VIP 歌曲）：只保留 VIP 账号（vip_type>0）
        - prefer_non_vip=True + fee!=1（非 VIP 歌曲）：优先非 VIP 账号；
          若无非 VIP 账号，回退到 VIP 账号（避免无账号可用）
        """
        if not prefer_non_vip:
            return accounts
        if fee == 1:
            # VIP 歌曲：只用 VIP 账号
            vip_acc = [a for a in accounts if a.vip_type > 0]
            return vip_acc if vip_acc else accounts  # 无 VIP 账号回退到全部
        # 非 VIP 歌曲：优先非 VIP 账号
        non_vip = [a for a in accounts if a.vip_type == 0]
        return non_vip if non_vip else accounts  # 无非 VIP 账号回退到全部

    def _hourly_limit(self) -> int:
        """读取每小时单账号下载限额配置（0=不限制）"""
        return _setting_int("hourly_limit_per_account", 50)

    def is_quota_exceeded(self, account_id: int) -> bool:
        """检查账号本月是否已达额度

        quota_limit == 0 表示不限制，永远不超
        """
        acc = models.get_account(account_id)
        if not acc or acc.quota_limit <= 0:
            return False
        count = models.count_monthly_success(account_id, _month_start())
        return count >= acc.quota_limit

    def is_hourly_exceeded(self, account_id: int) -> bool:
        """检查账号当前自然小时是否已达下载上限

        hourly_limit == 0 表示不限制
        """
        limit = self._hourly_limit()
        if limit <= 0:
            return False
        count = models.count_hourly_success(account_id, _hour_start())
        return count >= limit

    def _is_available(self, account_id: int) -> bool:
        """账号是否可用（月额度和小时限额均未满）"""
        return not self.is_quota_exceeded(account_id) and not self.is_hourly_exceeded(account_id)

    def any_monthly_available(self, platform: str = "netease") -> bool:
        """指定平台是否存在「启用且月额度未满」的账号

        用于区分两种无可用账号场景：
        - 全部启用账号月额度都满 → 任务应终态化（否则与 all_hourly_limited
          的 continue 语义组合成"等待→重入队→再等待"的无限循环）；
        - 存在月额度未满但小时限额满的账号 → 任务应等待恢复。
        无启用账号时返回 False（无论额度状态都无账号可用）。
        """
        accounts = self._get_enabled_accounts(platform=platform)
        if not accounts:
            return False
        for a in accounts:
            if not self.is_quota_exceeded(a.id):
                return True
        return False

    def all_hourly_limited(self, platform: str = "netease") -> bool:
        """指定平台所有启用账号是否都因小时限额满而不可用

        用于决定是否触发 30 分钟暂停。月额度满的账号不算"因小时限额满"。
        返回 False 的情况：无账号、或至少有一个账号月额度未满但小时限额也未满。
        """
        accounts = self._get_enabled_accounts(platform=platform)
        if not accounts:
            return False
        for a in accounts:
            # 月额度满的账号本来就不能用，不计入
            if self.is_quota_exceeded(a.id):
                continue
            # 月额度未满但小时限额未满 → 还有可用账号
            if not self.is_hourly_exceeded(a.id):
                return False
        # 所有"月额度未满"的账号都因小时限额满 → 触发暂停
        return True

    def pick_for_fallback(self, prefer_non_vip: bool = False, fee: int = 0, platform: str = "netease") -> Account | None:
        """接力模式：取当前账号，若不可用则切到下一个

        Args:
            prefer_non_vip: 是否优先非VIP账号
            fee: 歌曲费用类型（1=VIP歌曲）
            platform: 平台标识，默认 netease

        Returns:
            可用的 Account，全部不可用返回 None
        """
        with self._lock:
            accounts = self._get_enabled_accounts(platform=platform)
            if not accounts:
                return None
            # 按 VIP 偏好过滤
            accounts = self._filter_by_vip_preference(accounts, prefer_non_vip, fee)
            if not accounts:
                return None

            # 初始化指针
            if self._fallback_current_id is None:
                self._fallback_current_id = accounts[0].id

            # 从当前指针开始遍历一轮
            ids = [a.id for a in accounts]
            try:
                start_idx = ids.index(self._fallback_current_id)
            except ValueError:
                start_idx = 0
                self._fallback_current_id = ids[0]

            for offset in range(len(ids)):
                idx = (start_idx + offset) % len(ids)
                aid = ids[idx]
                if self._is_available(aid):
                    self._fallback_current_id = aid
                    return models.get_account(aid)
            return None

    def switch_to_next(self, current_id: int, prefer_non_vip: bool = False, fee: int = 0, platform: str = "netease",
                       exclude: set[int] | None = None) -> Account | None:
        """接力模式：强制切到下一个账号（失败时调用）

        Args:
            current_id: 当前账号 ID
            prefer_non_vip: 是否优先非VIP账号
            fee: 歌曲费用类型（1=VIP歌曲）
            platform: 平台标识，默认 netease
            exclude: 已尝试过的账号 ID 集合（防止接力链路无限递归）

        Returns:
            下一个可用账号，无则 None
        """
        with self._lock:
            accounts = self._get_enabled_accounts(platform=platform)
            if not accounts:
                return None
            accounts = self._filter_by_vip_preference(accounts, prefer_non_vip, fee)
            if not accounts:
                return None
            ids = [a.id for a in accounts]
            if exclude:
                ids = [i for i in ids if i not in exclude]
                if not ids:
                    return None
            try:
                idx = ids.index(current_id)
            except ValueError:
                idx = -1
            # 从下一个开始遍历一圈
            for offset in range(1, len(ids) + 1):
                next_idx = (idx + offset) % len(ids)
                aid = ids[next_idx]
                if self._is_available(aid):
                    self._fallback_current_id = aid
                    return models.get_account(aid)
            return None

    def pick_for_round_robin(self, prefer_non_vip: bool = False, fee: int = 0, platform: str = "netease") -> Account | None:
        """轮询模式：按计数器取下一个账号，跳过不可用的

        Args:
            prefer_non_vip: 是否优先非VIP账号
            fee: 歌曲费用类型（1=VIP歌曲）
            platform: 平台标识，默认 netease

        Returns:
            可用 Account，全部不可用返回 None
        """
        with self._lock:
            accounts = self._get_enabled_accounts(platform=platform)
            if not accounts:
                return None
            accounts = self._filter_by_vip_preference(accounts, prefer_non_vip, fee)
            if not accounts:
                return None
            ids = [a.id for a in accounts]
            n = len(ids)
            for offset in range(n):
                idx = (self._rr_counter + offset) % n
                aid = ids[idx]
                if self._is_available(aid):
                    self._rr_counter = (idx + 1) % n
                    return models.get_account(aid)
            return None


class TaskManager:
    """下载任务管理器：调度 + 下载工作线程 + 多账号"""

    def __init__(self):
        # 两级优先级队列（0.11.0 需求 2）：对外仍以 pk 为元素，内部按
        # (-priority, 入队序号, pk) 排序。所有入队点必须走 _enqueue 封装，
        # 以便同步维护「pk → 最新入队序号」映射（惰性失效依据）
        self._task_queue = _PriorityTaskQueue()
        # pk → 该 pk 最近一次入队序号。出堆时若条目的序号小于此值，说明同一
        # pk 有更新的条目（置顶/取消置顶/继续/限额挂起重入队），旧条目丢弃。
        # 缺此映射时，取消置顶会让残留的旧高优先级条目立刻执行，与
        # 「取消优先即放弃优先权」语义直接矛盾。
        self._seq_by_pk: dict[int, int] = {}
        self._seq_lock = threading.Lock()
        self._worker_thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._scheduler = BackgroundScheduler()
        self._started = False
        self._account_selector = AccountSelector()
        # ------------------------------------------------------------------
        # 用户任务控制（暂停 / 继续 / 删除）共享状态
        # ------------------------------------------------------------------
        # _control_lock 保护下面两个字段
        self._control_lock = threading.Lock()
        # pk -> 中止原因（"pause" / "delete"）。刻意按 pk 逐一登记，而不是只记
        # 一个"当前任务"：worker 在「原子认领数据库状态」与「进入传输循环」之间
        # 存在一个窗口，只按"当前任务"比对会把落在窗口内的暂停/删除请求丢掉。
        # 中止登记（供下载循环做成员判定 + worker 收尾）：pk -> 登记载荷 dict。
        # 载荷携带任务身份（song_id/platform/created_at），消费时按 R1-2
        # 三分支判定，防 SQLite 复用 rowid 时误伤复用同一 pk 的新任务。
        self._abort: dict[int, dict] = {}
        # 待清理登记（供独立清理执行点回收 .part）：pk -> 登记载荷 dict。
        # 与 _abort **物理独立**（R1-3）：worker 侧存在多处无条件清理中止登记
        # 的既有路径，若两类共用同一结构，worker 会抢消费待清理登记，清理
        # 执行点从此看不到它，.part 无人回收。
        self._pending_cleanup: dict[int, dict] = {}
        self._cleanup_thread: threading.Thread | None = None
        self._pause_all = False
        # ------------------------------------------------------------------
        # 歌单同步互斥（P4）：按 (platform, playlist_id) 各一把锁
        # ------------------------------------------------------------------
        # 粒度取「单歌单」而非全局单锁：不同歌单可并行（定时同步与手动同步
        # 撞同一歌单时才互斥）。_sync_locks_guard 只保护字典本身的并发创建。
        self._sync_locks_guard = threading.Lock()
        self._sync_locks: dict[tuple[str, int], threading.Lock] = {}
        # 当前任务所处阶段（schedule/fetch/meta/transfer），仅单 worker 线程读写；
        # 阶段边界在 _process_task/_download_with_account 内更新，
        # worker 兜底失败文案据此给出「阶段」而不外显 None（B19）
        self._cur_stage: str = "internal"
        # Apple Music 下载桥（由 app.py 注入；Apple 任务不进入 worker 队列）
        self._apple_manager = None

    def set_apple_manager(self, apple_manager) -> None:
        """注入 AppleManager（测试可注入桩对象）。"""
        self._apple_manager = apple_manager

    # ------------------------------------------------------------------
    # 统一入队封装（0.11.0 需求 2）
    # ------------------------------------------------------------------
    # 全仓 10 处入队点必须全部走这里，禁止散点 put：只有在此同步更新
    # 「pk → 最新入队序号」映射，惰性失效才能拦住「任务仍 pending 但旧条目
    # 优先级已过期」的重复条目（状态守门只能拦住已完成/已认领型重复条目）。
    def _enqueue(self, pk: int, priority: int | None = None) -> None:
        """入队单个 pk（priority 为 None 时按数据库当前值，默认 0）

        先取优先级再入队：调用方刚写完 priority 时能读到最新值；
        读库失败（行已删）按 0 入队，由 worker 的状态守门丢弃。
        """
        if priority is None:
            priority = self._task_priority(pk)
        seq = self._task_queue.put(pk, priority)
        with self._seq_lock:
            self._seq_by_pk[int(pk)] = seq

    def _task_priority(self, pk: int) -> int:
        """读任务行的持久化优先级（读不到按 0）"""
        try:
            task = models.get_task(pk)
        except Exception:
            logger.exception("读取任务 %s 优先级失败，按普通优先级入队", pk)
            return 0
        return _to_priority(getattr(task, "priority", 0) if task else 0)

    def _drop_seq_mapping(self, pk: int) -> None:
        """移除「pk → 最新入队序号」映射（任务终态 / 被删除时调用）

        不移除会让映射随历史任务数无限增长（R2-11）。移除时机与终态写入 /
        删行在同一路径上，不引入额外查询。
        """
        with self._seq_lock:
            self._seq_by_pk.pop(int(pk), None)

    def _is_stale_entry(self, seq: int, pk: int) -> bool:
        """出堆条目是否已过期（同 pk 有更新的入队序号）"""
        with self._seq_lock:
            latest = self._seq_by_pk.get(int(pk))
        return latest is not None and seq < latest

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def start(self) -> None:
        """启动调度器和工作线程"""
        if self._started:
            return
        self._started = True
        self._stop_event.clear()
        self._reset_control_state()
        # 重建下载队列（队列是进程内对象，不恢复会导致遗留任务永不处理）
        self._recover_tasks()

        self._worker_thread = threading.Thread(target=self._worker_loop, daemon=True, name="download-worker")
        self._worker_thread.start()
        # 独立清理执行点（R1-5）：.part 回收不依赖下载 worker，
        # 否则「worker 被卡住」场景下清理也会一起卡住
        self._cleanup_thread = threading.Thread(target=self._cleanup_loop, daemon=True,
                                                name="task-cleanup")
        self._cleanup_thread.start()

        self._scheduler.start()
        self._refresh_schedule()
        logger.info("TaskManager 已启动")

    def _reset_control_state(self) -> None:
        """重置内存控制状态（start 时调用）

        _abort / _pause_all 都是进程内状态，刻意不持久化：
        重启后视为「未暂停」，避免用户忘记解除而任务永久停摆。
        单任务的 paused 状态由数据库持久，重启后仍可通过「继续」恢复。
        """
        with self._control_lock:
            self._abort.clear()
            # 待清理登记同为进程内状态：进程启动时整体重置（R1-4 的第三条
            # 清理路径），避免上一轮进程遗留的登记在本轮误删文件
            self._pending_cleanup.clear()
            self._pause_all = False

    def _recover_tasks(self) -> None:
        """启动时重建下载队列

        队列是进程内对象（0.11.0 起为两级优先级队列），进程重启不会自动恢复。若不在此重建，
        上次退出时残留在库里的 pending/downloading 任务将永远不被处理
        （前端一直显示"等待中"）。

        - downloading：视为上次进程被中断的任务，回退为 pending 后重新入队
        - pending：直接重新入队
        - paused：**刻意排除**。它是用户的显式状态，重启后应保持暂停，
          等用户在界面上点「继续」（否则用户暂停的任务会被静默跑掉）
        """
        # 批量 UPDATE：downloading 回退为 pending（paused 刻意排除），
        # 同一写事务内完成，updated_at 由 update_tasks_where 自动补
        pks, reset = models.recover_runnable_tasks(
            exclude_platforms=(APPLE_PLATFORM,))
        # 恢复顺序由 models 保证（priority DESC + created_at + pk），
        # 此处按该顺序逐个入队，序号映射随 _enqueue 一并重建。
        # 优先级一次批量取回（逐首读库会让启动恢复多出 N 次建连）
        prio_map = models.get_task_priorities(pks) if pks else {}
        for pk in pks:
            self._enqueue(pk, prio_map.get(int(pk), 0))
        if pks:
            logger.info(
                "启动恢复：重新入队 %d 个任务（其中 %d 个中断任务回退为 pending；"
                "Apple 任务由 AppleManager 恢复）",
                len(pks), reset,
            )

    def stop(self) -> None:
        if not self._started:
            return
        self._stop_event.set()
        self._scheduler.shutdown(wait=False)
        self._started = False
        logger.info("TaskManager 已停止")

    def _refresh_schedule(self) -> None:
        """根据设置重建定时同步任务（多时间点 cron + 抖动延迟）

        - sync_times: "03:00,09:00,21:00" → 每个时间点一个 cron job
        - sync_jitter: 触发后随机延迟 0~N 秒再执行
        """
        enabled = Setting.get("auto_sync_enabled", "true") == "true"
        times_raw = Setting.get("sync_times", "03:00,09:00,21:00")
        jitter = _setting_int("sync_jitter", 600)

        # 清掉旧的同步任务（旧版单 job id=auto_sync + 新版多 job auto_sync_N）
        try:
            self._scheduler.remove_job("auto_sync")
        except Exception:
            pass
        for j in self._scheduler.get_jobs():
            if j.id.startswith("auto_sync_"):
                self._scheduler.remove_job(j.id)

        if not enabled:
            logger.info("定时同步已禁用")
            return

        time_points = _parse_sync_times(times_raw)
        if not time_points:
            logger.warning("定时同步已启用但 sync_times 解析为空，未添加任务: %s", times_raw)
            return

        for i, (h, mi) in enumerate(time_points):
            self._scheduler.add_job(
                self._sync_all_playlists_with_jitter,
                "cron",
                hour=h,
                minute=mi,
                second=0,
                args=[jitter],
                id=f"auto_sync_{i}",
                replace_existing=True,
            )
        logger.info(
            "定时同步已启用，共 %d 个时间点: %s，抖动 0~%ds",
            len(time_points),
            ", ".join(f"{h:02d}:{mi:02d}" for h, mi in time_points),
            jitter,
        )

    def _sync_all_playlists_with_jitter(self, jitter: int = 0) -> None:
        """带抖动延迟的同步入口（供 cron 调用）

        先随机延迟 0~jitter 秒（jitter<=0 时不延迟），再执行同步。
        延迟期间若服务停止会被打断（_stop_event 置位后线程退出）。
        """
        if jitter and jitter > 0:
            delay = random.randint(0, jitter)
            logger.info("定时同步触发，抖动延迟 %ds 后执行", delay)
            # 分段 sleep 以便及时响应停止
            end = time.time() + delay
            while time.time() < end:
                if self._stop_event.is_set():
                    logger.info("抖动延迟期间服务停止，放弃本次同步")
                    return
                time.sleep(min(1.0, end - time.time()))
        self._sync_all_playlists()

    # ------------------------------------------------------------------
    # 客户端构建
    # ------------------------------------------------------------------
    def _get_client_for_account(self, account: Account) -> NeteaseProvider:
        """用指定账号的 cookie 创建 provider（仅用已传入 cookie，不查库）

        P1 薄包装：返回已注入凭证与 API 地址的 provider。
        按账号所属平台分发（API 地址按平台分流：qq → 自定义URL或内置
        qqmusic-api bridge；netease → 自定义URL或内置 bridge）。
        """
        p = get_provider(account.platform or "netease")
        p.set_cookie(account.cookie or "")
        p.set_custom_base_url(get_api_base_url(account.platform or "netease"))
        return p

    def _get_client_default(self, platform: str = "netease") -> NeteaseProvider:
        """用第一个启用的指定平台账号 cookie 创建 provider

        用于同步歌单等公开接口。无启用账号时用空 cookie。
        后台线程无 request context，路径回落进程级兜底（models.get_db_path）。
        API 地址按平台分流：qq → 自定义URL或内置 qqmusic-api bridge；
        netease → 自定义 API/内置 bridge。
        """
        acc = models.get_first_enabled_account(platform)
        cookie = acc.cookie if acc else ""
        custom_url = get_api_base_url(platform)
        p = get_provider(platform)
        p.set_cookie(cookie or "")
        p.set_custom_base_url(custom_url)
        return p

    def _get_client_for_playlist(self, pl) -> NeteaseProvider:
        """按歌单绑定的账号取客户端，未绑定/绑定失效时回退默认账号

        绑定账号存在且平台一致 → 用其 Cookie（被禁用仍用：启用开关管的是下载
        选号，与歌单可见性无关）；账号已删除或平台不一致 → 默认账号 + 警告。
        """
        platform = (pl.platform or "netease") if pl else "netease"
        if platform == APPLE_PLATFORM:
            if self._apple_manager is None:
                raise RuntimeError("Apple Music 服务未初始化")
            ext = str(getattr(pl, "external_id", "") or "") or str(getattr(pl, "id", "") or "")
            sf = str(Setting.get("apple_storefront", "") or "").strip().lower() or None
            client = self._apple_manager.client()
            # 媒体库歌单（p. 前缀）与目录歌单（pl.）走两套适配器（R3-5）：
            # 前者读桥接侧媒体库缓存，后者读目录接口，不可互相复用
            if is_library_playlist_id(ext):
                return AppleLibraryPlaylistAdapter(
                    client, ext,
                    name=str(getattr(pl, "name", "") or ""),
                    catalog_ref=str(getattr(pl, "catalog_ref", "") or ""),
                    playlist_kind=str(getattr(pl, "type", "") or "own"),
                )
            return ApplePlaylistAdapter(client, ext, storefront=sf)
        aid = getattr(pl, "account_id", None) if pl else None
        if aid:
            acc = models.get_account(aid)
            if acc and (acc.platform or "netease") == platform:
                return self._get_client_for_account(acc)
            logger.warning(
                "歌单 [%s] 绑定的账号 %s 不存在或平台不一致，回退默认账号",
                getattr(pl, "name", "") if pl else "", aid)
        return self._get_client_default(platform=platform)

    def _get_downloader(self) -> tuple[Downloader, bool]:
        """构建下载器与文件名专辑开关

        Returns:
            (Downloader, include_album)。worker 线程无 app context，
            Setting.get 走进程级兜底路径（models.get_db_path），可直接调用
        """
        output_dir = Setting.get("output_dir", "downloads")
        max_retries = _setting_int("max_retries", 3)
        overwrite = Setting.get("overwrite_existing", "false") == "true"
        include_album = Setting.get("filename_include_album", "true") == "true"
        # 统一解析器：配置目录不存在/非目录时回退默认 downloads（每次调用
        # 会产生默认目录，与 Downloader.__init__ 现有 mkdir 语义一致）
        p = _paths_resolve_output_dir(output_dir, _ROOT,
                                      create_default=True).path
        return Downloader(output_dir=p, max_retries=max_retries, overwrite=overwrite), include_album

    # ------------------------------------------------------------------
    # 公开入口（import_manager / library 调用，避免跨模块依赖私有符号）
    # ------------------------------------------------------------------
    def get_default_client(self, platform: str = "netease"):
        """公开：取平台默认账号的 provider 客户端。"""
        return self._get_client_default(platform=platform)

    def enqueue_task(self, pk: int) -> None:
        """公开：把已落库的任务 pk 放入队列（入队锁随方法内聚）。"""
        with _enqueue_lock:
            self._enqueue(pk)

    def create_task_and_enqueue(self, task, *, sid: str, platform: str) -> int | None:
        """在入队锁内完成「在途校验 + 落库 + 入队」。

        Returns:
            新任务 pk；该 (歌曲, 平台) 已有在途任务时返回 None，由调用方记跳过原因。
        """
        with _enqueue_lock:
            with db_conn(write=True) as conn:
                if models.find_active_task(sid, platform, conn=conn):
                    return None
                pk = models.insert_task(conn, task)
            self._enqueue(pk)
        return int(pk)

    @staticmethod
    def _call_download(downloader, **kwargs):
        """调用 downloader.download()，按其实际签名过滤未声明的关键字参数。

        下载器协议见 ``core.downloader`` 模块 docstring。注入式替身可能只实现
        旧签名（例如固定 6 参、无 ``**kwargs``），直接透传新参数会抛
        ``TypeError: unexpected keyword argument``。这里用 ``inspect.signature``
        探测后只传它声明得下的参数，使协议扩张不再破坏替身与回归 gate。

        签名不可探测（内建/C 实现）时按完整协议调用。
        """
        fn = downloader.download
        try:
            params = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            return fn(**kwargs)
        if any(q.kind is inspect.Parameter.VAR_KEYWORD for q in params.values()):
            return fn(**kwargs)
        accepted = {k: v for k, v in kwargs.items() if k in params}
        dropped = sorted(set(kwargs) - set(accepted))
        if dropped:
            logger.debug("下载器未声明参数 %s，已按其签名过滤", dropped)
        return fn(**accepted)

    # ------------------------------------------------------------------
    # 同步歌单
    # ------------------------------------------------------------------
    def _acquire_sync_lock(self, platform: str, playlist_id: int):
        """尝试取「单歌单同步」锁（非阻塞）；成功返回锁对象，忙碌返回 None

        调用方必须 try/finally 释放，否则该歌单会永久停留在「正在同步中」。
        """
        key = (platform, int(playlist_id))
        with self._sync_locks_guard:
            lock = self._sync_locks.get(key)
            if lock is None:
                lock = threading.Lock()
                self._sync_locks[key] = lock
        return lock if lock.acquire(blocking=False) else None

    def _sync_all_playlists(self) -> None:
        """定时任务：扫描所有已启用的歌单，把新歌加入下载队列"""
        playlists = models.list_playlists(only_enabled=True)
        if not playlists:
            logger.info("没有已启用的歌单，跳过同步")
            return

        # 按 (平台, 绑定账号) 分组同步：绑定账号的歌单用该账号 Cookie，
        # 未绑定（account_id 为空）的歌单沿用平台默认账号（0 仅作分组占位）
        groups: dict[tuple[str, int], list] = {}
        for pl in playlists:
            groups.setdefault((pl.platform or "netease", pl.account_id or 0),
                              []).append(pl)
        for (platform, _aid), group in groups.items():
            client = None
            if platform != APPLE_PLATFORM:
                client = self._get_client_for_playlist(group[0])
            for pl in group:
                pl_id, pl_name = pl.id, pl.name
                # 与手动同步互斥：同一歌单正在同步时跳过本轮（无人值守路径不排队，
                # 避免两次同步叠加；下一轮定时同步自会补上）
                lock = self._acquire_sync_lock(platform, pl_id)
                if lock is None:
                    logger.info("歌单 [%s] 正在同步中，本轮定时同步跳过", pl_name)
                    continue
                try:
                    cur_client = (self._get_client_for_playlist(pl)
                                  if platform == APPLE_PLATFORM else client)
                    self._sync_playlist(cur_client, pl_id, platform=platform)
                except Exception as e:
                    logger.exception("同步歌单 %s 失败: %s", pl_name, e)
                finally:
                    lock.release()

    def _sync_playlist(self, client: NeteaseProvider, playlist_id: int, platform: str = "netease",
                       errors: list | None = None) -> int:
        """同步单个歌单：拉取歌曲列表，过滤已下载，入队

        Args:
            client: Provider 实例
            playlist_id: 歌单 ID
            platform: 平台标识，默认 netease
            errors: 可选出参；拉取上游失败时追加 (歌单名, 原因)。仍返回 0，
                以保持「返回新增数」的既有 int 契约与定时路径的单歌单容错

        0.8.3 实现要点（原为逐首 5~6 次建连 + 逐首提交，约 22ms/首）：
        1. 去重改为「一次读连接求 4 个集合」，判定顺序与逐首链路逐条一致
        2. skipped + pending 合并为单事务落库，提交后再入队
        """
        pl = models.get_playlist(playlist_id)
        if not pl:
            return 0
        limit = pl.limit_count
        pl_name = pl.name

        try:
            detail = client.get_playlist_detail(playlist_id, limit=limit)
        except Exception as e:
            # 上游/解析层异常不得穿透到 sync_all：单歌单失败不拖垮整批同步
            logger.exception("拉取歌单 %s 详情失败: %s", pl_name, e)
            if errors is not None:
                errors.append((pl_name, _SYNC_FETCH_FAIL_REASON))
            return 0
        if not detail:
            # 上游静默失败（网易云 _request 重试耗尽返回 -1）在此表现为空 dict：
            # 必须让调用方看见，否则会被报成「已加入 0 首新歌」的成功
            logger.warning("拉取歌单 %s 详情为空（上游无响应或歌单不存在）", pl_name)
            if errors is not None:
                errors.append((pl_name, _SYNC_FETCH_FAIL_REASON))
            return 0
        tracks = detail.get("tracks") or []

        # 第一遍：元素类型守卫 + 无 id 主键守门（必须在任何去重查询之前）
        # 元素守卫与 search_and_download / download_album 对齐：上游返回 str/None
        # 元素时 .get 抛 AttributeError，会被 _sync_all_playlists 的 per-item
        # except 吞掉 → 该歌单本轮静默中断、新增 0 首，而自动同步是无人值守路径
        valid: list[tuple[str, dict]] = []
        for t in tracks:
            if not isinstance(t, dict):
                continue
            # 无 id 的占位曲目（上游失效；QQ mid 缺失等）：跳过并入日志，
            # 避免 str(None) == "None" 进入 Song 主键，把该歌永久卡成"已下载"。
            sid = str(t.get("id") or "")
            if not sid:
                logger.warning("歌单 %s 存在无 id 曲目，已跳过: name=%r", pl_name, t.get("name"))
                continue
            valid.append((sid, t))

        # 一次读连接求全部去重集合 + 排除配置（原逐首 5~6 次建连在此收敛为 1 次）
        sids = [sid for sid, _ in valid]
        with db_conn() as conn:
            exclude_on = self._exclude_enabled("playlist", conn=conn)
            keywords = self._exclude_keywords(conn=conn) if exclude_on else []
            success_ids = models.find_success_song_ids_in(sids, platform, conn=conn)
            active_ids = models.find_task_song_ids_in(
                sids, platform, statuses=ACTIVE_TASK_STATUSES, conn=conn)
            failed_in_pl = models.find_task_song_ids_in(
                sids, platform, statuses=("failed",), playlist_id=playlist_id, conn=conn)
            existing_in_pl = models.find_task_song_ids_in(
                sids, platform, playlist_id=playlist_id, conn=conn)

        # 第二遍：按原判定顺序分类（已下载 → 在途 → 本歌单 failed → 排除 → 新歌）
        skipped_tasks: list[DownloadTask] = []
        pending_tasks: list[DownloadTask] = []
        excluded_count = 0
        failed_skipped = 0
        seen_skipped: set[str] = set()
        seen_pending: set[str] = set()
        for sid, t in valid:
            _tname = t.get("name") or ""
            _tartists = t.get("artists") or ""
            if sid in success_ids:
                # 已下载：在当前歌单记录一条"已下载"任务（不重复下载）
                # 原 filter_by(song_id, playlist_id, platform)：必须带歌单维度
                # 同一 sid 在同一歌单重复出现时只落一行（无唯一约束，见方案 §2.1-2）
                if sid in existing_in_pl or sid in seen_skipped:
                    continue
                seen_skipped.add(sid)
                skipped_tasks.append(DownloadTask(
                    platform=platform,
                    song_id=sid,
                    song_name=_tname,
                    artists=_tartists,
                    playlist_id=playlist_id,
                    playlist_name=pl_name,
                    status="skipped",
                    progress=100,
                ))
                continue
            # ① 既有全局在途去重（语义不变：pending/downloading 跨歌单拦截，防止重复下载）
            if sid in active_ids:
                continue
            # ② 同歌单内已有 failed 终态 → 自动同步不再重试
            # （限定本歌单：A 歌单失败过的歌，B 歌单首次同步仍可尝试；手动 /api/retry 不受影响）
            if sid in failed_in_pl:
                failed_skipped += 1
                continue
            # 排除关键字过滤（仅当 scope 包含 playlist 时；关键字已在循环外读取）
            if exclude_on and self._should_exclude(_tname, _tartists, keywords=keywords):
                excluded_count += 1
                logger.info("歌单同步跳过(命中排除关键字): %s - %s", _tartists, _tname)
                continue
            if sid in seen_pending:
                continue
            seen_pending.add(sid)
            _task_obj = DownloadTask(
                platform=platform,
                song_id=sid,
                song_name=_tname,
                artists=_tartists,
                playlist_id=playlist_id,
                playlist_name=pl_name,
                status="pending",
                fee=t.get("fee", 0),
            )
            # 仅内存暂存：Apple 平台提交 AMDL 需要曲目链接（不写 download_tasks）
            _task_obj._apple_url = t.get("url") or ""
            pending_tasks.append(_task_obj)

        # 单事务批量落库（0.8.3）：skipped + pending 一次性提交（原为逐首一次
        # BEGIN IMMEDIATE/COMMIT，200 首约 1.2 s）；update_playlist 并入同一事务
        # 省一次提交；超 _SYNC_BATCH_ROWS 行时拆多个事务，限制写锁持有时间。
        jobs = [("skipped", task) for task in skipped_tasks]
        jobs.extend(("pending", task) for task in pending_tasks)
        meta_written = False
        with _enqueue_lock:
            # 空批次也要落 update_playlist（同步时间/曲目数），故按 max(1) 切片
            for start in range(0, max(len(jobs), 1), _SYNC_BATCH_ROWS):
                chunk = jobs[start:start + _SYNC_BATCH_ROWS]
                pks: list[tuple] = []
                with db_conn(write=True) as conn:
                    if not meta_written:
                        # 歌单同步时间/曲目数必须显式 UPDATE 落库（直连后原地赋值不会落库）
                        models.update_playlist(
                            conn, playlist_id,
                            track_count=detail.get("track_count", len(tracks)),
                            last_synced_at=datetime.now(),
                        )
                        meta_written = True
                    for kind, task in chunk:
                        # 入队原子性（#17）：锁内「查重 + 插入」同一写事务，
                        # 查重与插入之间无并发窗口
                        if kind == "pending" and models.find_active_task(
                                task.song_id, platform, conn=conn):
                            continue
                        pks.append((models.insert_task(conn, task), kind, task))
                # 逐批「先提交后入队」：worker 收到 pk 时该行必然已可查；若后续
                # 批次失败，本批已提交的行仍会入队，不会留下无人处理的 pending
                for pk, kind, task in pks:
                    if platform == APPLE_PLATFORM:
                        # Apple 任务不进 self._task_queue，由 AppleManager 提交 AMDL
                        if kind != "pending":
                            continue
                        am = self._apple_manager
                        if am is None:
                            logger.error("Apple 歌单同步任务 %s 无法提交：AppleManager 未初始化", pk)
                            continue
                        sf = str(Setting.get("apple_storefront", "") or "").strip().lower() or None
                        am.enqueue_task(
                            pk, getattr(task, "_apple_url", "") or "",
                            storefront=sf,
                            task={"song_id": task.song_id, "song_name": task.song_name,
                                  "artists": task.artists, "playlist_id": task.playlist_id,
                                  "playlist_name": task.playlist_name})
                    else:
                        # 歌单同步产生的新任务优先级恒为 0（R2-10）；显式传 0
                        # 避免逐首读库（200 首会多 200 次建连，破坏 T23 建连基线）
                        self._enqueue(pk, 0)

        logger.info("歌单 [%s] 新增 %d 首到下载队列（排除 %d 首，曾失败跳过 %d 首）",
                    pl_name, len(pending_tasks), excluded_count, failed_skipped)
        return len(pending_tasks)

    def sync_playlist(self, playlist_id: int, platform: str = "netease",
                      errors: list | None = None) -> int:
        """同步单个歌单

        Args:
            playlist_id: 歌单 ID
            platform: 平台标识（歌单记录已有平台时以记录为准）
            errors: 可选出参；上游拉取失败时追加 (歌单名, 原因)

        Returns:
            新增到下载队列的歌曲数

        Raises:
            SyncBusyError: 该歌单已有同步在执行（互斥，调用方须给出明确提示）
        """
        # 优先从 Playlist 记录读取平台归属
        pl = models.get_playlist(playlist_id)
        if pl:
            platform = pl.platform or platform or "netease"
        lock = self._acquire_sync_lock(platform, playlist_id)
        if lock is None:
            raise SyncBusyError(f"歌单 {playlist_id} 正在同步中")
        try:
            # 歌单绑定了账号时用该账号 Cookie，否则沿用默认账号；
            # 歌单记录不存在时保持原默认客户端行为
            client = (self._get_client_for_playlist(pl) if pl
                      else self._get_client_default(platform=platform))
            return self._sync_playlist(client, playlist_id, platform=platform,
                                       errors=errors)
        finally:
            lock.release()

    def sync_all(self, platform: str = "netease", errors: list | None = None,
                 skipped_busy: list | None = None) -> int:
        """同步所有已启用的歌单

        Args:
            platform: 平台标识（歌单记录已有平台时以记录为准）
            errors: 可选出参；上游拉取失败时追加 (歌单名, 原因)
            skipped_busy: 可选出参；因「正在同步中」被跳过的歌单名

        Returns:
            新增到下载队列的歌曲总数
        """
        playlists = models.list_playlists(only_enabled=True)
        if not playlists:
            return 0
        # 按 (平台, 绑定账号) 分组，每组用该歌单绑定账号的客户端（未绑定用默认账号）
        groups: dict[tuple[str, int], list] = {}
        for pl in playlists:
            groups.setdefault(
                (pl.platform or platform or "netease", pl.account_id or 0),
                []).append(pl)
        total = 0
        for (plat, _aid), group in groups.items():
            client = None
            if plat != APPLE_PLATFORM:
                client = self._get_client_for_playlist(group[0])
            for pl in group:
                pl_id, pl_name = pl.id, pl.name
                # 互斥：忙碌歌单跳过并上报（等待会在前端制造第二个长请求，
                # 与「已超时但仍后台执行」叠加成并发同步）
                lock = self._acquire_sync_lock(plat, pl_id)
                if lock is None:
                    logger.info("歌单 [%s] 正在同步中，同步全部跳过该歌单", pl_name)
                    if skipped_busy is not None:
                        skipped_busy.append(pl_name)
                    continue
                # 单歌单容错：一个坏歌单不得让「同步全部」整批中断，
                # 后排歌单仍能正常入库（与 _sync_all_playlists 的 per-item except 对齐）
                try:
                    cur_client = (self._get_client_for_playlist(pl)
                                  if plat == APPLE_PLATFORM else client)
                    total += self._sync_playlist(cur_client, pl_id, platform=plat,
                                                 errors=errors)
                except Exception as e:
                    logger.exception("同步歌单 %s 失败: %s", pl_name, e)
                finally:
                    lock.release()
        return total

    # ------------------------------------------------------------------
    # 排除关键字过滤 + 搜索下载
    # ------------------------------------------------------------------
    def _exclude_keywords(self, conn=None) -> list[str]:
        """读取排除关键字配置（英文逗号分隔，去空白、丢弃空项）

        conn 可复用调用方已持有的读连接（歌单同步在循环外一次性读取）。
        """
        keywords_str = Setting.get("exclude_keywords", "", conn=conn)
        return [k.strip() for k in keywords_str.split(",") if k.strip()]

    def _should_exclude(self, name: str, artists: str = "",
                        keywords: list[str] | None = None) -> bool:
        """检查歌曲是否命中排除关键字

        对每个关键字做大小写不敏感子串匹配，同时检查歌名和歌手名，命中任意
        一个返回 True。关键字默认按次读取配置；批量场景（歌单同步）由调用方
        在循环外读取后经 keywords 传入，避免每首一次 Setting.get。
        """
        kws = self._exclude_keywords() if keywords is None else keywords
        if not kws:
            return False
        haystack = f"{name} {artists}".lower()
        for kw in kws:
            if kw.lower() in haystack:
                return True
        return False

    def _exclude_enabled(self, scope: str, conn=None) -> bool:
        """检查指定场景是否启用排除过滤

        Args:
            scope: "playlist" 或 "search"
            conn: 可选读连接（复用调用方连接，减少建连）

        Returns:
            True 表示该场景应应用排除过滤

        说明：
            exclude_scope 配置为逗号分隔字符串（如 "playlist,search"）。
            兼容旧值 "both"（自动当作两者都启用）。
        """
        setting_scope = Setting.get("exclude_scope", "playlist,search", conn=conn)
        # 兼容旧值 both
        if setting_scope == "both":
            return True
        # 按逗号分割成列表，去除空白，检查 scope 是否在列表中
        scopes = [s.strip() for s in setting_scope.split(",") if s.strip()]
        return scope in scopes

    def search_and_download(self, keyword: str, limit: int = 50, offset: int = 0, platform: str = "netease") -> dict:
        """搜索歌手歌曲并入队下载

        Args:
            keyword: 搜索关键词（如歌手名或歌曲名）
            limit: 搜索结果数量（最大 100）
            offset: 偏移量（用于下载指定页）
            platform: 平台标识，默认 netease

        Returns:
            {"enqueued": int, "excluded": int, "skipped": int, "total": int}
        """
        client = self._get_client_default(platform=platform)
        search_res = client.search_songs(keyword, limit=limit, offset=offset)
        tracks = search_res.get("items") or []
        total = len(tracks)
        if total == 0:
            return {"enqueued": 0, "excluded": 0, "skipped": 0, "total": 0}

        enqueued = 0
        excluded = 0
        skipped = 0
        pl_name = f"搜索: {keyword}"
        search_scope_enabled = self._exclude_enabled("search")

        for t in tracks:
            if not isinstance(t, dict):
                continue
            sid = str(t["id"]) if t.get("id") else ""
            if not sid:
                continue
            # 排除关键字过滤（仅当 scope 包含 search 时）
            _tname = t.get("name") or ""
            _tartists = t.get("artists") or ""
            if search_scope_enabled and self._should_exclude(_tname, _tartists):
                excluded += 1
                logger.info("搜索下载跳过(命中排除关键字): %s - %s", _tartists, _tname)
                continue
            # 过滤已下载成功
            if models.get_success_song(sid, platform):
                skipped += 1
                continue
            # 过滤进行中任务
            if models.find_active_task(sid, platform):
                skipped += 1
                continue
            # 搜索任务的 playlist_id 恒为 None：同命名空间已有 failed 终态 → 不再自动重试
            if models.find_task(sid, platform, playlist_id=None, status="failed"):
                skipped += 1
                continue
            # 入队原子性（#17）：锁内「查重 + 插入」同一写事务，lastrowid 为真实 pk
            task = DownloadTask(
                platform=platform,
                song_id=sid,
                song_name=t.get("name") or "",
                artists=t.get("artists") or "",
                playlist_id=None,
                playlist_name=pl_name,
                status="pending",
                fee=t.get("fee", 0),
            )
            with _enqueue_lock:
                with db_conn(write=True) as conn:
                    if models.find_active_task(sid, platform, conn=conn):
                        skipped += 1
                        continue
                    new_pk = models.insert_task(conn, task)
                self._enqueue(new_pk)
            enqueued += 1

        logger.info(
            "搜索 [%s] 共 %d 首：入队 %d，排除 %d，跳过(已下载/进行中/曾失败) %d",
            keyword, total, enqueued, excluded, skipped,
        )
        return {"enqueued": enqueued, "excluded": excluded, "skipped": skipped, "total": total}

    def download_album(self, album_id: str, album_name: str = "", platform: str = "netease") -> dict:
        """下载专辑内全部歌曲（应用搜索场景排除过滤）

        Args:
            album_id: 专辑 ID（str：netease 为数字 ID，QQ 为 albummid 字符串）
            album_name: 专辑名（用于任务记录）
            platform: 平台标识，默认 netease

        Returns:
            {"enqueued": int, "excluded": int, "skipped": int, "total": int}
        """
        client = self._get_client_default(platform=platform)
        tracks = client.get_album_songs(album_id)
        total = len(tracks)
        if total == 0:
            return {"enqueued": 0, "excluded": 0, "skipped": 0, "total": 0}

        enqueued = 0
        excluded = 0
        skipped = 0
        pl_name = f"专辑: {album_name}" if album_name else f"专辑ID: {album_id}"
        search_scope_enabled = self._exclude_enabled("search")

        for t in tracks:
            if not isinstance(t, dict):
                continue
            sid = str(t["id"]) if t.get("id") else ""
            if not sid:
                continue
            # 排除关键字过滤（与搜索下载一致，受 search 场景配置控制）
            _tname = t.get("name") or ""
            _tartists = t.get("artists") or ""
            if search_scope_enabled and self._should_exclude(_tname, _tartists):
                excluded += 1
                logger.info("专辑下载跳过(命中排除关键字): %s - %s", _tartists, _tname)
                continue
            if models.get_success_song(sid, platform):
                skipped += 1
                continue
            if models.find_active_task(sid, platform):
                skipped += 1
                continue
            # 专辑任务的 playlist_id 恒为 None：同命名空间已有 failed 终态 → 不再自动重试
            # （与搜索共享命名空间：搜索失败过的歌在专辑下载里也会被跳过，反之亦然）
            if models.find_task(sid, platform, playlist_id=None, status="failed"):
                skipped += 1
                continue
            # 入队原子性（#17）：锁内「查重 + 插入」同一写事务，lastrowid 为真实 pk
            task = DownloadTask(
                platform=platform,
                song_id=sid,
                song_name=t.get("name") or "",
                artists=t.get("artists") or "",
                playlist_id=None,
                playlist_name=pl_name,
                status="pending",
                fee=t.get("fee", 0),
            )
            with _enqueue_lock:
                with db_conn(write=True) as conn:
                    if models.find_active_task(sid, platform, conn=conn):
                        skipped += 1
                        continue
                    new_pk = models.insert_task(conn, task)
                self._enqueue(new_pk)
            enqueued += 1

        logger.info(
            "专辑 [%s](id=%s) 共 %d 首：入队 %d，排除 %d，跳过(已下载/进行中/曾失败) %d",
            album_name, album_id, total, enqueued, excluded, skipped,
        )
        return {"enqueued": enqueued, "excluded": excluded, "skipped": skipped, "total": total}

    def enqueue_apple_task(self, song_id: str, name: str, artists: str, url: str,
                           *, storefront: str | None = None,
                           resource_kind: str | None = None,
                           resource_id: str | None = None,
                           playlist_id: int | None = None,
                           playlist_name: str = "", fee: int = 0,
                           skip_existing: bool = True,
                           skip_failed: bool = False) -> tuple[bool, str]:
        """Apple 下载入队：写 download_tasks + 登记 apple_jobs 并提交 AMDL。

        返回 (是否入队, 失败原因文案)。skip_existing=True 时按既有语义跳过
        已下载/在途（以及可选的本命名空间 failed 终态）。
        """
        song_id = str(song_id or "").strip()
        if not song_id:
            return False, "缺少歌曲 ID"
        url = str(url or "").strip()
        if not url:
            return False, "缺少 Apple 曲目链接（请从搜索结果点击下载）"
        if skip_existing:
            if models.get_success_song(song_id, APPLE_PLATFORM):
                return False, ""
            if models.find_active_task(song_id, APPLE_PLATFORM):
                return False, ""
            if skip_failed and models.find_task(song_id, APPLE_PLATFORM,
                                                playlist_id=playlist_id, status="failed"):
                return False, ""
        task = DownloadTask(
            platform=APPLE_PLATFORM,
            song_id=song_id,
            song_name=name or "",
            artists=artists or "",
            playlist_id=playlist_id,
            playlist_name=playlist_name or "",
            status="pending",
            fee=fee or 0,
        )
        with _enqueue_lock:
            with db_conn(write=True) as conn:
                if skip_existing:
                    if models.get_success_song(song_id, APPLE_PLATFORM) is not None:
                        return False, ""
                    if models.find_active_task(song_id, APPLE_PLATFORM, conn=conn):
                        return False, ""
                    if skip_failed and models.find_task(
                            song_id, APPLE_PLATFORM, playlist_id=playlist_id,
                            status="failed", conn=conn):
                        return False, ""
                new_pk = models.insert_task(conn, task)
            am = self._apple_manager
            if am is not None:
                try:
                    am.enqueue_task(
                        new_pk, url, storefront=storefront,
                        resource_kind=resource_kind, resource_id=resource_id,
                        task={"song_id": song_id, "song_name": name or "",
                              "artists": artists or "", "playlist_id": playlist_id,
                              "playlist_name": playlist_name or ""})
                except Exception as e:
                    logger.exception("Apple 任务 %s 登记 apple_jobs 未完成: %s", new_pk, e)
                    return False, f"Apple 服务登记未完成: {e}"
            else:
                logger.error("AppleManager 未初始化，任务 %s 仅落库未提交", new_pk)
                return False, "Apple Music 服务未初始化"
        logger.info("Apple 单曲入队: %s - %s (id=%s)", artists, name, song_id)
        return True, ""

    def download_single_song(self, song_id: str, name: str, artists: str, fee: int = 0,
                             platform: str = "netease", url: str | None = None,
                             storefront: str | None = None) -> bool:
        """下载单首歌曲（用户主动选择，不应用排除过滤）

        Args:
            song_id: 歌曲ID（str：netease 为数字 ID，QQ 为 songmid 字符串）
            name: 歌曲名
            artists: 歌手名
            fee: 费用类型（0=免费 1=VIP 4=购买专辑 8=低音质免费）
            platform: 平台标识，默认 netease

        Returns:
            True=已入队，False=已存在或失败
        """
        # 白名单收敛（防御绕过路由直达本方法的调用方）：脏平台值不落库 + 告警
        platform = platform or "netease"
        song_id = str(song_id)
        if platform == APPLE_PLATFORM:
            if not url:
                logger.warning("Apple 单曲下载缺少链接，已拒绝: song_id=%s", song_id)
                return False
            ok, _reason = self.enqueue_apple_task(
                song_id, name, artists, url,
                storefront=storefront, playlist_name="搜索单曲",
                fee=fee, skip_existing=True)
            return ok
        if platform not in PLATFORMS:
            logger.warning("未知平台 %r，download_single_song 回落 netease", platform)
            platform = "netease"
        with _enqueue_lock:
            if models.get_success_song(song_id, platform):
                return False
            if models.find_active_task(song_id, platform):
                return False
            task = DownloadTask(
                platform=platform,
                song_id=song_id,
                song_name=name,
                artists=artists,
                playlist_id=None,
                playlist_name="搜索单曲",
                status="pending",
                fee=fee,
            )
            # 锁内「查重 + 插入」同一写事务（#17 原子性）；lastrowid 为真实 pk
            with db_conn(write=True) as conn:
                if models.find_active_task(song_id, platform, conn=conn):
                    return False
                new_pk = models.insert_task(conn, task)
            self._enqueue(new_pk)
        logger.info("单首下载入队: %s - %s (id=%s)", artists, name, song_id)
        return True

    # ------------------------------------------------------------------
    # 重试
    # ------------------------------------------------------------------
    def _find_apple_retry_source(self, sid: str, playlist_id) -> dict | None:
        """取该歌曲旧失败/跳过任务关联的 apple_jobs 行（重试需复用原始 URL）。"""
        where = ["t.song_id = ?", "t.platform = ?", "t.status IN ('failed', 'skipped')"]
        params: list = [str(sid), APPLE_PLATFORM]
        if playlist_id is None:
            where.append("t.playlist_id IS NULL")
        else:
            where.append("t.playlist_id = ?")
            params.append(playlist_id)
        sql = ("SELECT aj.* FROM download_tasks t JOIN apple_jobs aj ON aj.task_pk = t.pk "
               "WHERE " + " AND ".join(where) + " ORDER BY t.pk DESC LIMIT 1")
        with db_conn() as conn:
            row = conn.execute(sql, params).fetchone()
        return {c: row[c] for c in models._APPLE_JOB_COLS} if row else None

    def retry_failed(self, song_ids: list[str] | None = None, platform: str | None = None) -> int:
        """重试失败歌曲

        Args:
            song_ids: 仅重试指定歌曲 ID（None=全部）
            platform: 仅重试指定平台（None=全部平台）。Song 是 (id, platform)
                复合主键，同 id 跨平台是合法状态，不带平台维度过滤会误命中
                另一平台的同号歌
        """
        failed_songs = models.list_failed_songs(platform=platform, song_ids=song_ids)

        count = 0
        for song in failed_songs:
            plat = song.platform or "netease"
            apple_src = None
            if plat == APPLE_PLATFORM:
                apple_src = self._find_apple_retry_source(song.id, song.playlist_id)
                if not apple_src or not str(apple_src.get("url") or "").strip():
                    logger.warning("Apple 失败记录缺少原始链接，跳过重试: %s", song.id)
                    continue
            # 入队原子性（#17）：单首「查重 → 取 fee → 删旧记录 → 插入」同一写事务
            task = DownloadTask(
                platform=plat,
                song_id=song.id,
                song_name=song.name,
                artists=song.artists,
                playlist_id=song.playlist_id,
                playlist_name=song.source_name or "",
                status="pending",
            )
            with _enqueue_lock:
                with db_conn(write=True) as conn:
                    if models.find_active_task(song.id, plat, conn=conn):
                        continue
                    # 删除该(歌曲,平台,歌单)的旧失败/跳过记录，重试后只保留最新一条
                    # （下载历史按 download_tasks 展示，旧失败行不删会与新建任务并存）
                    # 删除前先取原 fee，重试任务保留 VIP 标记（丢 fee 会导致 VIP 歌选错账号）
                    task.fee = models.get_task_fee(song.id, plat, song.playlist_id)
                    if plat == APPLE_PLATFORM:
                        # Apple 旁表按 task_pk 关联：删 task 行前必须同步删旧 apple_jobs，
                        # 否则 SQLite 复用 rowid 会把旧登记套到新任务上
                        if song.playlist_id is None:
                            rows = conn.execute(
                                "SELECT pk FROM download_tasks WHERE song_id = ? AND platform = ? "
                                "AND status IN ('failed', 'skipped') AND playlist_id IS NULL",
                                (str(song.id), APPLE_PLATFORM)).fetchall()
                        else:
                            rows = conn.execute(
                                "SELECT pk FROM download_tasks WHERE song_id = ? AND platform = ? "
                                "AND status IN ('failed', 'skipped') AND playlist_id = ?",
                                (str(song.id), APPLE_PLATFORM, song.playlist_id)).fetchall()
                        for r in rows:
                            models.delete_apple_job(conn, r["pk"])
                    models.delete_failed_skipped_tasks(conn, song.id, plat, song.playlist_id)
                    new_pk = models.insert_task(conn, task)
                if plat == APPLE_PLATFORM:
                    am = self._apple_manager
                    if am is not None:
                        am.enqueue_task(
                            new_pk, apple_src.get("url") or "",
                            storefront=apple_src.get("storefront"),
                            resource_kind=apple_src.get("resource_kind"),
                            resource_id=apple_src.get("resource_id"),
                            task={"song_id": song.id, "song_name": song.name,
                                  "artists": song.artists,
                                  "playlist_id": song.playlist_id,
                                  "playlist_name": song.source_name or ""})
                    else:
                        logger.error("Apple 重试任务 %s 无法提交：AppleManager 未初始化", new_pk)
                else:
                    self._enqueue(new_pk)
            count += 1

        logger.info("重试 %d 首失败歌曲", count)
        return count

    def redownload(self, pks: list[int]) -> dict:
        """按 download_tasks.pk 重新下载历史记录（全部状态均可）

        语义：删除选中的历史行 → 删除该歌的 songs 行 → 以原歌曲信息重新入队。
        同一 (song_id, platform) 被选中多条记录时：只入队一条任务，但被选中的
        历史行全部删除（不分组时后续 pk 会命中刚插入的 pending 任务被跳过，
        残留为「未被替换的旧行」，与「选中的记录行被删除并由新任务取代」不符）。
        不应用排除关键字过滤（与 download_single_song 一致，属用户显式行为）。
        本方法不处理本地文件（文件删除由路由层在调用前完成）。

        Returns: {"enqueued": int, "skipped_active": int, "missing": int}
                enqueued 按「歌曲」计（同歌多条记录只算一条），skipped_active /
                missing 按记录计
        """
        enqueued = 0
        skipped_active = 0
        missing = 0
        # 先逐 pk 取任务行（此时尚未插入任何新任务，查重结果不被自身污染），
        # 按 (song_id, platform) 分组并保留组内首条任务行的歌曲信息
        groups: dict[tuple[str, str], list[int]] = {}
        first_task: dict[tuple[str, str], DownloadTask] = {}
        for pk in pks:
            task = models.get_task(pk)
            if not task:
                missing += 1
                continue
            key = (task.song_id, task.platform or "netease")
            groups.setdefault(key, []).append(pk)
            first_task.setdefault(key, task)

        for (sid, plat), group_pks in groups.items():
            # 在途任务不可重下，避免与 worker 竞态（锁内还会复检一次）
            if models.find_active_task(sid, plat):
                skipped_active += len(group_pks)
                continue
            task = first_task[(sid, plat)]
            apple_src = None
            if plat == APPLE_PLATFORM:
                apple_src = None
                for gpk in group_pks:
                    jb = models.get_apple_job(gpk)
                    if jb is not None:
                        apple_src = jb
                        break
            # 保留原 playlist_id/playlist_name/fee：fee 丢失会导致 VIP 歌选错
            # 账号（与 retry_failed 同理）；account_id 不保留，由 worker 重新选号
            new_task = DownloadTask(
                platform=plat,
                song_id=sid,
                song_name=task.song_name or "",
                artists=task.artists or "",
                playlist_id=task.playlist_id,
                playlist_name=task.playlist_name or "",
                status="pending",
                fee=task.fee or 0,
            )
            with _enqueue_lock:
                with db_conn(write=True) as conn:
                    if models.find_active_task(sid, plat, conn=conn):
                        skipped_active += len(group_pks)
                        continue
                    # 组内被选中的历史行全部删除，再入队一条新任务
                    for pk in group_pks:
                        models.delete_task(conn, pk)
                        if plat == APPLE_PLATFORM:
                            models.delete_apple_job(conn, pk)
                    # 旧行已删除：移除其序号映射条目（R2-11）
                    for pk in group_pks:
                        self._drop_seq_mapping(pk)
                    # 一律删除 songs 行：清除「已下载」去重依据，并使重下成功后
                    # downloaded_at 为当前时间（从而计入本月额度）
                    models.delete_song(conn, sid, plat)
                    new_pk = models.insert_task(conn, new_task)
                # pk 为 rowid 别名、可复用：清残留中止登记，防误伤新任务
                self._clear_abort(new_pk)
                if plat == APPLE_PLATFORM:
                    am = self._apple_manager
                    if am is not None:
                        src = apple_src or {}
                        am.enqueue_task(
                            new_pk, src.get("url") or "",
                            storefront=src.get("storefront"),
                            resource_kind=src.get("resource_kind"),
                            resource_id=src.get("resource_id"),
                            task={"song_id": sid, "song_name": task.song_name or "",
                                  "artists": task.artists or "",
                                  "playlist_id": task.playlist_id,
                                  "playlist_name": task.playlist_name or ""})
                    else:
                        logger.error("Apple 重下任务 %s 无法提交：AppleManager 未初始化", new_pk)
                else:
                    self._enqueue(new_pk)
            enqueued += 1

        logger.info("重新下载 %d 首（跳过在途记录 %d 条，记录不存在 %d 条）",
                    enqueued, skipped_active, missing)
        return {"enqueued": enqueued, "skipped_active": skipped_active,
                "missing": missing}

    # ------------------------------------------------------------------
    # 下载工作线程
    # ------------------------------------------------------------------
    def _worker_loop(self) -> None:
        logger.info("下载工作线程已启动")
        while not self._stop_event.is_set():
            try:
                seq, pk = self._task_queue.get_entry(timeout=1)
            except queue.Empty:
                continue
            # 阶段默认值：_process_task 内会按边界改写；异常发生在阶段更新
            # 之前时按 internal 归因，避免沿用上一个任务的阶段（B19）
            self._cur_stage = "internal"
            try:
                # 惰性失效校验（0.11.0 R2-2）：同一 pk 在队列中可能存在多个
                # 条目（置顶 / 取消置顶 / 「继续」重入队 / 限额挂起重入队）。
                # 条目序号小于该 pk 的最新序号 ⇒ 该条目已被取代，直接丢弃。
                # 位置硬约束：必须在本 try 块内，task_done() 在 finally 中调用；
                # 写在 try 之外会漏调 task_done()，破坏 get/task_done 配对语义。
                # 丢弃时不产生任何副作用：不处理任务、不碰两类登记、不写库。
                if self._is_stale_entry(seq, pk):
                    logger.debug("丢弃过期队列条目: pk=%s seq=%s", pk, seq)
                    continue
                self._process_task(pk)
            except DownloadAborted:
                # 用户主动中止（暂停/删除）：正常控制流，不得改写任务状态。
                # 若无此分支，会被下面的 except Exception 捕获并调用
                # _mark_failed_by_pk，把 paused 任务错误地改写为 failed
                logger.info("任务 %s 已被用户中止", pk)
            except Exception as e:
                logger.exception("处理任务 %s 时中断: %s", pk, e)
                stage = self._cur_stage or "internal"
                try:
                    self._mark_failed_by_pk(
                        pk,
                        render(ReasonCode.INTERNAL_UNEXPECTED,
                               {"stage": stage, "type": type(e).__name__}),
                    )
                except Exception:
                    logger.exception("标记任务 %s 失败状态时再次出错", pk)
            finally:
                self._task_queue.task_done()

    # ------------------------------------------------------------------
    # 用户任务控制：暂停 / 继续 / 删除
    # ------------------------------------------------------------------
    def _register_payload(self, pk: int, reason: str, origin_status: str,
                          part_path: Path | None = None) -> dict:
        """构造登记载荷（R1-2）：reason + 任务身份 + 来源状态 + 兜底重建字段

        身份三元组（song_id / platform / created_at）用于消费时区分「同一任务」
        与「复用同一 rowid 的新任务」；created_at 取任务行创建时间，不取当前时间。
        任务行已不存在时身份字段留空串/None——按 R1-2 三分支，「行不存在」
        本身即「登记有效」的常态分支（删除流程先删行、事后消费）。
        """
        task = None
        try:
            task = models.get_task(pk)
        except Exception:
            logger.exception("构造登记载荷时读取任务 %s 失败", pk)
        return {
            "reason": reason,
            "song_id": str(getattr(task, "song_id", "") or "") if task else "",
            "platform": str(getattr(task, "platform", "") or "") if task else "",
            "created_at": getattr(task, "created_at", None) if task else None,
            "origin_status": origin_status,
            "artists": str(getattr(task, "artists", "") or "") if task else "",
            "song_name": str(getattr(task, "song_name", "") or "") if task else "",
            "part_path": part_path,
        }

    def _mark_abort(self, pk: int, reason: str, origin_status: str = "downloading") -> None:
        """登记中止原因（"pause" / "delete"），携带任务身份与来源状态（R1-2）

        登记的生命周期约束（新增登记路径必须满足其中一条，否则 _abort
        注册表会泄漏；pk 被 SQLite rowid 复用时可能误中止新任务）：
        ① 任务即将被下载循环消费（origin_status=downloading）：由 _process_task 的
           try/finally 统一清理；
        ② 任务不会进入传输循环（origin_status=pending/paused）：登记方必须保证
           存在匹配的清理（现状：_process_task 状态守门两处已显式清理）。
        """
        payload = self._register_payload(pk, reason, origin_status)
        with self._control_lock:
            self._abort[pk] = payload

    def _clear_abort(self, pk: int) -> None:
        """清除中止登记（**只作用于 _abort**，绝不触及 _pending_cleanup）

        R1-3 硬约束：worker 侧有 7 处无条件调用本方法，若它也清理待清理登记，
        清理执行点将永远看不到该登记，.part 无人回收。
        """
        with self._control_lock:
            self._abort.pop(pk, None)

    def _abort_payload(self, pk: int) -> dict | None:
        """读中止登记载荷（不消费）；无登记返回 None"""
        with self._control_lock:
            return self._abort.get(pk)

    def _abort_reason(self, pk: int) -> str:
        """读中止登记的原因（不消费）；无登记返回空串

        载荷自 0.11.0 起为 dict（含 reason + 任务身份），既有调用点原先直接
        与字符串比较（``== "delete"``）会永远为假，必须统一经本方法读取。
        """
        with self._control_lock:
            payload = self._abort.get(pk)
        if not payload:
            return ""
        return str(payload.get("reason") or "")

    def _register_cleanup(self, pk: int, reason: str, origin_status: str,
                          part_path: Path | None = None) -> None:
        """写入待清理登记（独立结构，R1-3）"""
        payload = self._register_payload(pk, reason, origin_status, part_path)
        with self._control_lock:
            self._pending_cleanup[pk] = payload

    def _clear_cleanup(self, pk: int) -> None:
        """清除待清理登记（**只作用于 _pending_cleanup**）

        用于「用户撤销删除意图」的场景（继续 / 重新入队）：此时残留的待清理
        登记已无意义，留着会在任务终态后被清理点消费（虽只删 .part 不碰成品，
        但会让登记表随历史任务增长）。
        """
        with self._control_lock:
            self._pending_cleanup.pop(pk, None)

    def _identity_matches(self, payload: dict, task) -> bool:
        """登记身份与当前任务行是否匹配（R1-2 三分支的「行存在」两分支）

        - 行不存在（task 为 None）：调用方按「有效」处理，不进本函数
        - song_id + platform + created_at 全等 → 匹配
        - 其余 → 不匹配（rowid 被新任务复用），登记作废
        """
        if task is None:
            return False
        if str(getattr(task, "song_id", "") or "") != str(payload.get("song_id") or ""):
            return False
        if str(getattr(task, "platform", "") or "") != str(payload.get("platform") or ""):
            return False
        return getattr(task, "created_at", None) == payload.get("created_at")

    def _take_abort(self, task_pk: int, default_reason: str = "pause") -> dict:
        """取出中止登记（消费即移除，单次消费）并返回载荷

        缺失时合成一个仅含 reason 的最小载荷（兼容既有调用方）。**必须先取
        reason 再决定分支**：现有实现曾先 pop 再判断，reason 丢失后 pause 分支
        的精确 .part 路径无法写入待清理登记（R1-6 写入顺序硬约束）。
        """
        with self._control_lock:
            payload = self._abort.pop(task_pk, None)
        if payload is None:
            return {"reason": default_reason, "origin_status": "downloading",
                    "song_id": "", "platform": "", "created_at": None,
                    "artists": "", "song_name": "", "part_path": None}
        return payload

    def _consume_abort(self, task_pk: int, cleanup_path: Path | None = None,
                       default_reason: str = "pause") -> None:
        """消费中止登记并做收尾

        - delete：删除残留文件（.part 或本次任务产出的成品），避免孤儿文件
        - pause ：保留残留文件，供后续 Range 断点续传；**并把精确 .part 路径
          写入待清理登记**（R1-6 优先路径），使「暂停后删除」能精确回收
        两种情况都**不改任务状态**：暂停状态由控制接口写入，删除则由接口删行。

        Args:
            cleanup_path: 需要清理的文件路径；None 表示此刻尚无文件产物
                （如取流前就被中止）。仅 delete 且路径非空时才会删除。
            default_reason: 登记缺失时假定的原因。任务行已消失（被删除）时
                调用方应传 "delete"，否则会按 pause 语义保留下一个孤儿文件
        """
        # 顺序硬约束（R1-6）：先取载荷（含 reason）再分支；pop 后 reason 已丢失
        payload = self._take_abort(task_pk, default_reason)
        reason = payload.get("reason") or default_reason
        if reason == "delete" and cleanup_path is not None:
            try:
                cleanup_path.unlink(missing_ok=True)
                logger.info("删除任务：已清理文件 %s", cleanup_path)
            except OSError as e:
                logger.warning("删除任务：清理文件失败 %s: %s", cleanup_path, e)
        elif reason == "pause":
            # 暂停：保留断点文件，并把精确路径转存到待清理登记，供后续
            # 「删除该已暂停任务」时精确回收（避免兜底重建在权威歌名场景失效）。
            # origin_status 必须是 paused：清理执行点只消费 paused/pending 来源，
            # 且该登记在任务行仍为 paused 期间**不会被真正执行**（见 _cleanup_one
            # 的「行仍在途则保留」规则），因此不会破坏暂停语义。
            if cleanup_path is not None:
                self._register_cleanup(task_pk, "delete", "paused", cleanup_path)
                logger.info("任务已暂停：保留断点文件并登记待清理路径 pk=%s path=%s",
                            task_pk, cleanup_path)
            else:
                logger.info("任务已暂停：保留断点文件，等待续传 pk=%s", task_pk)

    # ------------------------------------------------------------------
    # 待清理登记：独立清理执行点（R1-5 / R1-6）
    # ------------------------------------------------------------------
    def _cleanup_loop(self) -> None:
        """独立清理线程：低频轮询待清理登记并回收 .part

        职责独立于下载 worker（R1-5）：需求 1 的核心场景正是「worker 被卡住」，
        把回收挂在 worker 上等于把清理也卡住。仅消费 origin_status ∈
        {paused, pending}（R1-3 消费方划分）；downloading 来源只能由 worker 收尾。
        """
        logger.info("任务清理线程已启动")
        while not self._stop_event.is_set():
            try:
                self._run_cleanup_once()
            except Exception:
                logger.exception("清理待清理登记时出错")
            self._stop_event.wait(_CLEANUP_INTERVAL_SECONDS)

    def _run_cleanup_once(self) -> int:
        """执行一轮清理，返回处理条数（测试可直接调用）"""
        with self._control_lock:
            pending = list(self._pending_cleanup.items())
        handled = 0
        for pk, payload in pending:
            # R1-3：清理执行点不得消费 origin_status=downloading 的登记。
            # 若提前消费，下载循环的成员判定会立刻转 False，传输不被中止、
            # 文件继续下完——删除语义退化为「删了行但没停传输」。
            if payload.get("origin_status") not in ("paused", "pending"):
                continue
            with self._control_lock:
                # 单次消费：先移除再处理，避免与 worker 并发重复处理
                if self._pending_cleanup.pop(pk, None) is None:
                    continue
            try:
                self._cleanup_one(pk, payload)
            except Exception:
                logger.exception("清理任务 %s 的残留文件时出错", pk)
            # 待清理登记被消费即意味着删除意图已落地：同 pk 的中止登记
            # （delete_task 在 paused/pending 分支会覆盖写入，供仍在传输的
            # 循环立刻中止）此时已无消费方，必须一并清除，否则会误伤复用
            # 同一 rowid 的新任务（R1-4 的「无泄漏」要求）
            self._clear_abort(pk)
            handled += 1
        return handled

    def _cleanup_one(self, pk: int, payload: dict) -> None:
        """回收单个登记的残留文件（R1-2 三分支身份校验 + R1-6 路径定位）"""
        try:
            task = models.get_task(pk)
        except Exception:
            logger.exception("清理任务 %s 时读取任务行失败", pk)
            return
        # 三分支（R1-2）：行不存在 = 登记有效（删除流程常态）；行存在且身份
        # 匹配 = 有效；行存在但身份不匹配 = 作废丢弃且不中止任何任务
        if task is not None and not self._identity_matches(payload, task):
            logger.info("清理登记作废：pk=%s 已被新任务复用（身份不匹配）", pk)
            return
        # 行仍存在且身份匹配：该任务尚未被删除（暂停收尾写入的精确路径登记
        # 就属于这种情形）。此时**不得删文件**，否则会把暂停任务的断点删掉；
        # 登记保留在原地，等 delete_task 真正删行后由下一轮清理回收。
        if task is not None:
            with self._control_lock:
                # 回填（_run_cleanup_once 已 pop，此处放回等待删除后消费）
                if pk not in self._pending_cleanup:
                    self._pending_cleanup[pk] = payload
            logger.debug("保留待清理登记：pk=%s 任务仍为 %s", pk, task.status)
            return

        # 优先精确路径（R1-6）
        part_path = payload.get("part_path")
        if part_path is not None:
            try:
                Path(part_path).unlink(missing_ok=True)
                logger.info("清理已暂停任务的断点文件: %s", part_path)
            except OSError as e:
                logger.warning("清理断点文件失败 %s: %s", part_path, e)
            return

        # 兜底重建（R1-6）：无精确路径登记时（进程重启后的已暂停任务等）
        sid = str(payload.get("song_id") or "")
        platform = str(payload.get("platform") or "")
        if not sid or not platform:
            return
        # 安全条件：该 (song_id, platform) 当前存在其他在途任务时跳过，
        # 避免误删其他任务的断点
        try:
            if models.find_active_task(sid, platform) is not None:
                logger.info("跳过兜底清理：歌曲 %s（%s）仍有在途任务", sid, platform)
                return
        except Exception:
            logger.exception("兜底清理前查询在途任务失败: %s/%s", sid, platform)
            return
        for candidate in self._rebuilt_part_candidates(payload):
            try:
                candidate.unlink(missing_ok=True)
                logger.info("清理断点文件（兜底重建）: %s", candidate)
            except OSError as e:
                logger.warning("清理断点文件失败 %s: %s", candidate, e)

    def _rebuilt_part_candidates(self, payload: dict) -> list[Path]:
        """按 R1-6 兜底规则重建 .part 候选路径

        - 目录按下载同一路径模板渲染（默认 {artist} 等价旧「主歌手」目录）；
          payload 只含 artists / song_name / platform，故模板引用 {album} /
          {year} / {quality} / {playlist} 等不可重建变量时跳过并记 warning
          （宁可残留 .part，绝不误删）
        - 文件主干 = 清洗后的「全部歌手 - 歌名」，覆盖带专辑后缀的变体
        - 扩展名不可知 ⇒ 匹配该目录下所有「以该主干开头且以 .part 结尾」的文件
        """
        artists = str(payload.get("artists") or "")
        song_name = str(payload.get("song_name") or "")
        platform = str(payload.get("platform") or "")
        try:
            output_dir = Setting.get("output_dir", "downloads")
        except Exception:
            output_dir = "downloads"
        try:
            # 只读扫描：不得触发默认目录创建
            base = _paths_resolve_output_dir(output_dir, _ROOT,
                                             create_default=False).path
        except Exception:
            base = _ROOT / "downloads"
        try:
            template = Setting.get("path_template", "{artist}") or "{artist}"
        except Exception:
            template = "{artist}"
        non_rebuilt = path_template_vars(template) & {"album", "year", "quality", "playlist"}
        if non_rebuilt:
            logger.warning(
                "兜底清理跳过：路径模板 %r 含无法重建的变量 %s（payload 仅含 artists/song_name/platform）",
                template, ",".join(sorted(non_rebuilt)),
            )
            return []
        primary = re.split(r"[/、]", artists)[0].strip() if artists.strip() else ""
        primary = sanitize_filename(primary) if primary else "群星"
        # 文件名模板（非空时）：仅能重建 payload 里有的变量（artist/artists/title/platform），
        # 含 album/year 等不可重建变量时跳过清理并告警，避免误删/漏删
        try:
            fn_template = Setting.get("filename_template", "") or ""
        except Exception:
            fn_template = ""
        if fn_template.strip():
            fn_non_rebuilt = filename_template_vars(fn_template) & {"album", "year"}
            if fn_non_rebuilt:
                logger.warning(
                    "兜底清理跳过：文件名模板 %r 含无法重建的变量 %s（payload 仅含 artists/song_name/platform）",
                    fn_template, ",".join(sorted(fn_non_rebuilt)),
                )
                return []
        segments = render_path_template(template, {
            "artist": primary,
            "artists": artists,
            "title": song_name,
            "platform": platform,
        })
        folder = base.joinpath(*segments)
        if not folder.is_dir():
            return []
        stem = render_filename_template(fn_template, {
            "artist": primary,
            "artists": artists,
            "title": song_name,
            "platform": platform,
        }) or f"{sanitize_filename(artists or '未知歌手')} - {sanitize_filename(song_name or '未知歌曲')}"
        out: list[Path] = []
        try:
            for child in folder.iterdir():
                if not child.is_file():
                    continue
                if child.name.startswith(stem) and child.name.endswith(".part"):
                    out.append(child)
        except OSError as e:
            logger.warning("枚举候选断点文件失败 %s: %s", folder, e)
        return out

    def _download_abort_check(self, task_pk: int):
        """构造传给 Downloader 的中止检查回调

        刻意闭包捕获 task_pk（而不是查询"当前正在跑哪个任务"）：接力模式下
        会递归换账号重下，必须始终针对同一个任务判断中止。
        """
        return lambda: task_pk in self._abort

    def _process_task(self, task_pk: int) -> None:
        """处理单个下载任务（支持多账号）"""
        # 阶段 1/4：调度（选号/额度判定，尚未进入取流）
        self._cur_stage = "schedule"
        task = models.get_task(task_pk)
        if not task:
            # 任务行已消失（已被删除）：丢弃本 pk 的残留中止登记。必须清理：
            # SQLite 会复用已删除行的 rowid，残留的 "delete" 登记会让一个
            # 恰好复用了同一 pk 的新任务被误中止，并永久卡在 downloading
            self._clear_abort(task_pk)
            return
        if (task.platform or "") == APPLE_PLATFORM:
            # Apple 任务不得进入三平台选号/取链/标签管线；由 AppleManager 独立推进
            logger.warning("Apple 任务 %s 误入 worker 队列，已忽略并交由 AppleManager 处理", task_pk)
            self._clear_abort(task_pk)
            return
        # 状态守门①：非 pending 一律跳过。
        # 出现非 pending 有三种可能：用户已暂停/删除；本 pk 被重复入队
        # （「继续」会再次入队，而旧的队列条目可能仍在）而任务已完成；
        # 全局暂停时被就地转为 paused。三者都应放弃处理。
        if task.status != "pending":
            if task.status == "paused":
                # 顺手清掉暂停时登记的中止标记：该任务未在传输，
                # 标记不会被下载循环消费，留着会在注册表里泄漏。
                # 仅对 paused 清理：status=downloading 说明同一 pk 的另一
                # 个队列条目正在传输，此刻清理会把它的中止标记一并抹掉
                self._clear_abort(task_pk)
            return
        # 状态守门②：全局暂停中。就地转为 paused 而不是跳过，
        # 让任务在界面上明确显示为「已暂停」而非一直「等待中」
        if self._pause_all:
            with db_conn(write=True) as conn:
                models.update_task(conn, task_pk, status="paused")
            # 「暂停全部」会给本 pk 登记中止标记，而本任务并未进入传输
            # 循环去消费它；此处一并清理，避免注册表泄漏
            self._clear_abort(task_pk)
            return

        # 先把后续要用的字段读出来（普通对象，下面条件 UPDATE 不会让它失效）
        sid = task.song_id
        sname = task.song_name
        artists = task.artists
        pl_id = task.playlist_id
        pl_name = task.playlist_name
        fee = task.fee or 0
        platform = task.platform or "netease"

        # 读取配置（音质按平台独立设置；未单独设置时回退旧全局 level 兼容迁移）
        level = Setting.get(f"level_{platform}", "") or Setting.get("level", "exhigh")
        quality_fallback = Setting.get("enable_quality_fallback", "true") == "true"
        write_meta = Setting.get("write_metadata", "true") == "true"
        write_lyric = Setting.get("write_lyric", "true") == "true"
        mode = Setting.get("download_mode", "fallback")
        prefer_non_vip = Setting.get("prefer_non_vip", "false") == "true"
        # 升级替换任务（replace_old_path 非空）：强制不降档，拿不到无损就失败，
        # 旧文件与旧记录保持原样，避免用 320K 顶替 320K 却删掉旧文件
        if (getattr(task, "replace_old_path", "") or "").strip():
            quality_fallback = False

        # 原子认领：BEGIN IMMEDIATE + 条件 UPDATE + rowcount，替代原先的
        # 「读→改→提交」。后者在并发下会把用户刚写入的 paused 覆盖回
        # downloading，导致「点了暂停但任务照跑」
        claimed, left = models.claim_task(task_pk)
        if not claimed:
            # 认领失败：状态在窗口内被第三方改掉（暂停全部/暂停/删除）。
            # 若最终状态仍是 downloading，说明是同一 pk 的另一个队列条目
            # 正在传输，必须保留它的中止标记；否则（paused / 行已被删除）
            # 清理本 pk 的残留登记，避免注册表随任务数增长而泄漏
            if left != "downloading":
                self._clear_abort(task_pk)
            return

        try:
            # 选择账号（按 VIP 偏好过滤）
            if mode == "round_robin":
                account = self._account_selector.pick_for_round_robin(prefer_non_vip, fee, platform=platform)
            else:
                # 接力模式
                account = self._account_selector.pick_for_fallback(prefer_non_vip, fee, platform=platform)

            if not account:
                # 无可用账号三级判定：
                # ① 全部启用账号月额度都满 → 终态化（跨月后手动重试可恢复）；
                #    若此处不拦截，all_hourly_limited 会因循环内 continue 返回
                #    True，任务陷入"等待30分钟→重入队→再等待"的死循环
                # ② 有月额度未满账号但小时限额满 → 等待恢复后自动继续
                # ③ 其余（无账号/月额度满且无小时限满账号）→ 失败
                if not self._account_selector.any_monthly_available(platform=platform):
                    self._mark_failed_by_pk(task_pk, render(ReasonCode.ACC_MONTHLY_FULL))
                    return
                if self._account_selector.all_hourly_limited(platform=platform):
                    self._wait_for_hourly_quota(task_pk, platform)
                    return
                self._mark_failed(task_pk, sid, sname, artists, pl_id, pl_name,
                                  render(ReasonCode.ACC_NONE), platform=platform)
                return

            if mode == "round_robin":
                # 轮询模式：单账号失败不切换，直接标记失败
                self._download_with_account(task_pk, account, sid, sname, artists, pl_id, pl_name,
                                            level, write_meta, write_lyric, switch_on_fail=False,
                                            prefer_non_vip=prefer_non_vip, fee=fee,
                                            quality_fallback=quality_fallback)
            else:
                # 接力模式：失败或达额度时切换到下一个账号
                self._download_with_account(task_pk, account, sid, sname, artists, pl_id, pl_name,
                                            level, write_meta, write_lyric, switch_on_fail=True,
                                            prefer_non_vip=prefer_non_vip, fee=fee,
                                            quality_fallback=quality_fallback)
        finally:
            # 本次传输已结束：清掉残留的中止登记，避免注册表随任务数增长。
            # 各中止分支内已用 _consume_abort 消费过一次，此处重复清理安全
            self._clear_abort(task_pk)

    def _wait_for_hourly_quota(self, task_pk: int, platform: str) -> None:
        """所有账号自然小时限额已满时挂起任务，等待限额恢复

        三条退出路径，粒度不同：
        - 中止登记 5s：暂停必须立即让出 worker，否则最长要等
          _HOURLY_PAUSE_SECONDS 才响应
        - 任务行回查 5s：删除路径刻意不留中止登记（避免 rowid 复用时误伤新
          任务），只能靠主键点查发现"行已没了"；PK 点查极廉价，且本循环只在
          「所有账号小时限额已满」这种罕见状态下运行，不会成为热点
        - 限额复查 60s：每次复查都要扫全部账号（多次查询），
          降到 5s 会让数据库查询量增加 12 倍，收益却很小
        """
        logger.warning(
            "所有账号当前自然小时下载限额已满，任务等待限额恢复（最长 %d 秒）",
            _HOURLY_PAUSE_SECONDS,
        )
        # 先把任务状态回退为 pending 并写入提示（前端任务列表可见），
        # 避免前端一直显示 downloading
        t = models.get_task(task_pk)
        if t is None:
            # 任务在认领后已被删除：无需等待，直接收尾
            self._consume_abort(task_pk, default_reason="delete")
            return
        if t.status == "downloading":
            # 仅在仍是"下载中"时回退。若用户此刻已点暂停（状态已是
            # paused），这里覆盖成 pending 会把暂停状态吃掉
            with db_conn(write=True) as conn:
                models.update_task(
                    conn, task_pk, status="pending", progress=0,
                    error_msg=render(ReasonCode.ACC_HOURLY_FULL),
                )

        deadline = time.time() + _HOURLY_PAUSE_SECONDS
        next_quota_check = 0.0
        aborted = False
        # 仅在循环内未留下中止登记（即"行已被删除"）时才作为收尾依据
        default_reason = "pause"
        while time.time() < deadline and not self._stop_event.is_set():
            # 登记载荷自 0.11.0 起为 dict：非空即「有中止意图」，语义不变
            if self._abort_reason(task_pk):
                aborted = True
                break
            # 任务行被删除：删除路径不留中止登记，只能靠回查主键发现。
            # 不查会导致 worker 一直等到 _HOURLY_PAUSE_SECONDS 结束，
            # 单线程 worker 被白占，后续所有任务集体停摆
            if models.get_task(task_pk) is None:
                aborted = True
                default_reason = "delete"
                break
            now = time.time()
            if now >= next_quota_check:
                next_quota_check = now + 60.0
                if not self._account_selector.all_hourly_limited(platform=platform):
                    break                                   # 自然小时切换/有账号恢复，提前结束
            self._stop_event.wait(5.0)

        if aborted:
            # 用户暂停/删除：不再入队。暂停状态已由接口写入，删除已删行
            self._consume_abort(task_pk, default_reason=default_reason)
            return

        # 重新入队前清掉提示（中止路径不清，保留 paused 任务的原有提示）
        t = models.get_task(task_pk)
        if t is None:
            return                                          # 任务已被删除，不入队
        if t.status != "pending":
            return                                          # 期间被暂停，交给「继续」处理
        if t.error_msg:
            with db_conn(write=True) as conn:
                models.update_task(conn, task_pk, error_msg="")
        # 等待结束后把任务重新放回队列
        self._enqueue(task_pk)

    def _download_with_account(
        self,
        task_pk: int,
        account: Account,
        sid: str,
        sname: str,
        artists: str,
        pl_id: int | None,
        pl_name: str,
        level: str,
        write_meta: bool,
        write_lyric: bool,
        switch_on_fail: bool,
        prefer_non_vip: bool = False,
        fee: int = 0,
        tried: set[int] | None = None,
        quality_fallback: bool = True,
        abort_check=None,
    ) -> None:
        """用指定账号下载一首歌

        Args:
            switch_on_fail: True=接力模式（失败时切换下一个账号重试），False=轮询模式（失败直接标记）
            prefer_non_vip: 是否优先非VIP账号
            fee: 歌曲费用类型（1=VIP歌曲）
            tried: 本次接力链路已尝试的账号 ID 集合（递归透传，防止无限切换）
            quality_fallback: 目标档取不到流时是否沿音质链向低档回退
            abort_check: 用户中止检查回调（暂停/删除任务）；递归换号时透传同一个，
                保证始终针对同一任务判断。为 None 时按 task_pk 自行构造
        """
        tried = tried if tried is not None else set()
        tried.add(account.id)
        if abort_check is None:
            abort_check = self._download_abort_check(task_pk)
        client = self._get_client_for_account(account)
        logger.info("下载 [%s - %s] 使用账号: %s", artists, sname, account.name)

        # 中止检查点（取流前）：get_song_url_with_fallback 可能沿音质链多次往返，
        # 且 provider 内部无取消钩子，先消费一次中止请求让暂停响应更及时
        if abort_check():
            self._consume_abort(task_pk)
            return

        # 获取下载链接（quality_fallback 开启时沿音质链逐档回退，取实际生效档）
        # 阶段 2/4：取流
        self._cur_stage = "fetch"
        if quality_fallback:
            # abort_check 透传（窗口 1）：逐档之间检查，命中即抛 DownloadAborted
            url_info, actual_level = client.get_song_url_with_fallback(
                str(sid), level, abort_check=abort_check)
        else:
            url_info_list = client.get_song_urls([str(sid)], level=level,
                                                 abort_check=abort_check)
            url_info = url_info_list[0] if url_info_list else {}
            actual_level = level
        url = url_info.get("url")

        # 试听片段禁止下载：网易云 freeTrialInfo 命中时 url 非空但仅片段，
        # 视同取流失败处理（换更高权益账号可能拿到完整音源）；
        # QQ/酷狗 is_trial 恒为 False，不受影响
        if not url or url_info.get("is_trial"):
            # 分类依据为 provider 输出的 err_kind（err 仅日志），
            # 轨迹取首个 fatal 作主因（多档失败、末档非 fatal 不覆盖）
            reason_code, detail = classify_fetch(url_info)
            reason = render(reason_code, detail, tried_n=len(tried),
                            trace=url_info.get("fallback_trace"))
            if reason_code in TERMINAL_REASONS:
                # 无音源 / 需单独付费：与账号、音质均无关，换号重试无意义
                self._mark_failed(task_pk, sid, sname, artists, pl_id, pl_name,
                                  reason, account_id=account.id, platform=account.platform)
                return
            if switch_on_fail:
                # 接力模式：切换下一个账号（限定同平台账号池，排除已尝试过的账号）
                next_acc = self._account_selector.switch_to_next(
                    account.id, prefer_non_vip, fee,
                    platform=account.platform or "netease", exclude=tried)
                if next_acc and next_acc.id != account.id:
                    logger.info("账号 %s 未取到直链(%s)，切换到 %s 重试",
                                account.name, reason_code, next_acc.name)
                    self._download_with_account(task_pk, next_acc, sid, sname, artists, pl_id, pl_name,
                                                level, write_meta, write_lyric, switch_on_fail=True,
                                                prefer_non_vip=prefer_non_vip, fee=fee, tried=tried,
                                                quality_fallback=quality_fallback,
                                                abort_check=abort_check)
                    return
            self._mark_failed(task_pk, sid, sname, artists, pl_id, pl_name,
                              reason, account_id=account.id, platform=account.platform)
            return

        # 只有有 url 时才取扩展名和大小
        ext = url_info.get("ext", "mp3")
        size = url_info.get("size")

        # 中止检查点（元数据前）：_fetch_meta_with_retry 内部含重试与 sleep，
        # 在此抢一次判断可把暂停的最坏延迟从"多次重试"压到"单次请求"
        if abort_check():
            self._consume_abort(task_pk)
            return

        # 获取歌曲详情与歌词（空结果瞬时重试兜底）
        # 阶段 3/4：元数据
        self._cur_stage = "meta"
        meta, lyric, tlyric = _fetch_meta_with_retry(client, str(sid), write_lyric,
                                                     abort_check=abort_check)
        cover_url = meta.get("cover_url", "")
        album_name = meta.get("album", "")
        duration_ms = meta.get("duration_ms", 0)
        year = meta.get("year", "")

        # 歌名权威化：详情接口的 title 是权威曲名（酷狗歌单上游 name 为
        # 「歌手 - 歌名」合并串，实测 /krm/audio 返回纯歌名），非空时
        # 覆盖任务记录——文件名/标签/Song 入库随之统一（零额外请求，
        # 详情本来就要取封面；QQ 详情 title 经 _song_display_name 取完整
        # 显示名（含「(伴奏)/(Live)」版本后缀），非空时同样覆盖任务记录）
        if (meta.get("title") or "").strip():
            sname = meta["title"].strip()

        # 关键字段守门：权威曲名为空 = 上游脏数据（解析层已把 null 归一为 ""）。
        # 判失败而非静默兜底：在下载历史留一条明确记录，优于产出
        # 「未知歌手 - 未知歌曲.mp3」这类无名文件。
        # 位置必须在 meta 标题覆盖之后：此处 sname 才是最终落盘/入库用名；
        # 且每次重试都会重新拉 /song/detail，上游恢复后手动重试即可成功。
        # 传 sname or "" / artists or ""：语义明确（真正的数据防御在 _mark_failed 入口归一）。
        if not (sname or "").strip():
            self._mark_failed(task_pk, sid, sname or "", artists or "",
                              pl_id, pl_name, render(ReasonCode.META_EMPTY_TITLE),
                              account_id=account.id, platform=account.platform)
            return

        # 主歌手 = 第一个歌手（下载子目录）。优先任务记录的 artists
        # （三平台均含全部歌手；分隔符不统一：网易云/QQ 用 '/'，酷狗
        # 搜索链路用 '、'，故按 [/、] 拆分），取不到回退 meta.artist
        # （酷狗为 '、' 连接的全部歌手，同样拆第一个），再回退 群星
        # （详情接口取不到歌手时 meta 为空占位，不回退会全落 群星/）
        _source_artists = artists or (meta.get("artist") or "")
        primary_artist = re.split(r"[/、]", _source_artists)[0].strip() \
            if _source_artists.strip() else ""
        primary_artist = sanitize_filename(primary_artist) if primary_artist else "群星"

        # 分类目录路径模板渲染（仅影响落盘子目录；默认 {artist} 与现状逐字节等价）。
        # 模板在 worker 线程读取：Setting.get 走进程级兜底路径（同 _get_downloader）。
        path_template = Setting.get("path_template", "{artist}") or "{artist}"
        sub_dir = "/".join(render_path_template(path_template, {
            "artist": primary_artist,
            "artists": artists or "",
            "album": album_name or "",
            "title": sname or "",
            "year": year or "",
            "platform": account.platform or "",
            "quality": actual_level or "",
            "playlist": pl_name or "",
        }))

        # 下载文件（文件名保留全部歌手：build_filename(artists, sname)；
        # filename_include_album 开启时附加专辑名，同歌手同名不同版本
        # 不再生成同名文件互相冲突/被同名跳过误判为已下载。
        # include_album 由 _get_downloader 读取；worker 线程无 app context 时
        # Setting.get 走进程级兜底路径（models.get_db_path），可直接调用）
        downloader, include_album = self._get_downloader()
        fn_template = Setting.get("filename_template", "") or ""
        filename = render_filename_template(fn_template, {
            "artist": primary_artist,
            "artists": artists or "",
            "title": sname or "",
            "album": album_name or "",
            "year": year or "",
            "platform": account.platform or "",
        }, ext) or build_filename(artists, sname, ext, album_name if include_album else "")

        last = {"pct": -1, "ts": 0.0}

        def progress_cb(downloaded: int, total: int | None) -> None:
            if not total:
                return
            now = time.time()
            pct = int(downloaded * 100 / total)
            # 进度变化 ≥1% 或距上次写库 ≥0.5s 时更新（配合前端 0.5s 轮询）
            if pct - last["pct"] >= 1 or now - last["ts"] >= 0.5:
                last["pct"] = pct
                last["ts"] = now
                # 进度更新必须显式 UPDATE（含 updated_at，由 update_task 自动补）；
                # 条件 status='downloading' 保证不覆盖用户刚写入的 paused
                with db_conn(write=True) as conn:
                    conn.execute(
                        "UPDATE download_tasks SET progress = ?, account_id = ?, "
                        "updated_at = ? WHERE pk = ? AND status = 'downloading'",
                        (min(99, pct), account.id,
                         models._dt_to_str(datetime.now()), task_pk),
                    )

        # 写入前同名归属终检：目标路径已被另一首歌的成功记录占用时直接停下，
        # 不覆盖也不把原文件登记成本曲目的成功产物。
        # 同一首歌（可能是另一平台记录，或换平台重下）不在这里拦：交给下载器
        # 按 existing_file_policy 判定（同曲音质偏低→覆盖，否则→沿用），
        # 只有确认是不同歌曲或无法确认归属时才拦。
        # 路径用无副作用纯函数计算（不建目录）：判定为冲突后不得留下空目录残渣。
        # 终检自身失败（替身缺 output_dir、DB 异常等）一律降级放行，交由
        # download() 内的 classify_existing 兜底，绝不因终检异常中断任务。
        conflict_with = None
        try:
            out_dir = getattr(downloader, "output_dir", None)
            if out_dir is not None:
                target_path = compute_target_path(out_dir, sub_dir, filename)
                occupied = models.get_song_by_path(str(target_path))
                if occupied is not None:
                    same_record = (str(occupied.id) == str(sid)
                                   and str(occupied.platform or "") == str(account.platform or ""))
                    if not same_record and not same_track(
                            occupied.name, occupied.artists, sname, artists):
                        conflict_with = occupied
        except Exception as e:
            logger.debug("同名归属终检跳过，降级放行（交由下载器判定）: %s", e)
        if conflict_with is not None:
            self._mark_failed(
                task_pk, sid, sname, artists, pl_id, pl_name,
                f"同名文件冲突：目标已存在《{conflict_with.name or ''}》"
                f"（{conflict_with.artists or '未知歌手'}）的文件，本次未下载，原文件未改动",
                account_id=account.id, platform=account.platform)
            return

        try:
            # 阶段 4/4：传输
            self._cur_stage = "transfer"
            # 升级替换任务（replace_old_path 非空）强制不降档：目标位置已有同名
            # 文件但音质无法识别时不得 adopt，否则任务"成功"却保留原文件、
            # 旧文件随后还会被删除
            try:
                _t_row = models.get_task(task_pk)
                require_quality = bool(
                    (getattr(_t_row, "replace_old_path", "") or "").strip())
            except Exception as e:
                logger.debug("读取升级标记失败，按普通任务处理: %s", e)
                require_quality = False
            file_policy = str(Setting.get("existing_file_policy", "") or "").strip().lower()
            if not file_policy:
                # 迁移期兼容：策略从未设置时回退旧开关 overwrite_existing
                file_policy = ("overwrite"
                               if Setting.get("overwrite_existing", "false") == "true"
                               else "smart")
            outcome = self._call_download(
                downloader,
                url=url,
                sub_dir=sub_dir,
                filename=filename,
                expected_size=size,
                progress_callback=progress_cb,
                abort_check=abort_check,
                identity={"title": sname, "artists": artists, "album": album_name or ""},
                file_policy=file_policy,
                target_quality=str(actual_level or level or ""),
                require_quality=require_quality,
            )
        except DownloadAborted as e:
            # 用户暂停/删除：正常控制流。不改任务状态、不计失败，
            # delete 时清理残留文件，pause 时保留 .part 供断点续传
            self._consume_abort(task_pk, e.part_path)
            return
        except OSError as e:
            # 本地写入/路径/权限/磁盘：终态（D4），本分支原本即不换号，
            # 此处仅把文案并入统一分类
            logger.error("下载 %s - %s 时本地写入未完成 [Errno %d]: %s",
                         artists, sname, e.errno or 0, e)
            code, detail = classify_transfer(e)
            self._mark_failed(task_pk, sid, sname, artists, pl_id, pl_name,
                              render(code, detail), account_id=account.id,
                              platform=account.platform)
            return

        path = outcome.path if outcome else None
        # produced=False 表示命中"目标已存在且大小相符"提前返回，
        # 该文件早于本次任务就存在，删除任务时不得删除它
        produced = outcome.produced if outcome else False

        if not path:
            if isinstance(getattr(downloader, "last_error", None), FileConflictError):
                # 同名文件冲突：原文件未改动、未写成功记录；属于本地文件问题，不换号重试
                self._mark_failed(
                    task_pk, sid, sname, artists, pl_id, pl_name,
                    f"同名文件冲突：{downloader.last_error}。本次未下载，原文件未改动",
                    account_id=account.id, platform=account.platform)
                return
            fail_code, reason = _describe_download_failure(downloader, len(tried))
            if fail_code == ReasonCode.TRANSFER_LOCAL_IO:
                # D4：本地写入/路径/权限/磁盘问题与账号无关，换号无意义
                logger.warning("任务 %s 本地写入未完成，不切换账号: %s", task_pk, reason)
                self._mark_failed(task_pk, sid, sname, artists, pl_id, pl_name,
                                  reason, account_id=account.id, platform=account.platform)
                return
            if switch_on_fail:
                next_acc = self._account_selector.switch_to_next(
                    account.id, prefer_non_vip, fee,
                    platform=account.platform or "netease", exclude=tried)
                if next_acc and next_acc.id != account.id:
                    logger.info("账号 %s 未完成传输(%s)，切换到 %s 重试",
                                account.name, fail_code, next_acc.name)
                    self._download_with_account(task_pk, next_acc, sid, sname, artists, pl_id, pl_name,
                                                level, write_meta, write_lyric, switch_on_fail=True,
                                                prefer_non_vip=prefer_non_vip, fee=fee, tried=tried,
                                                quality_fallback=quality_fallback,
                                                abort_check=abort_check)
                    return
            self._mark_failed(task_pk, sid, sname, artists, pl_id, pl_name,
                              reason, account_id=account.id, platform=account.platform)
            return

        # 写入元数据
        # write_meta 与 write_lyric 是两个独立开关，各自透传给 write_tags、
        # 在写入器内部各管各的字段块：元数据（标题/封面/音轨…）只受
        # write_meta 约束，歌词只受 write_lyric 约束。此前整个 write_tags 被
        # write_meta 单点门控，导致只勾「嵌入歌词」不勾「写入元数据」时歌词
        # 永远进不了文件；且 write_lyric 在落盘阶段从未被引用（它只作用于
        # _fetch_meta_with_retry 的取词门控）。
        #
        # D5（0.8.5）：write_tags 内部已吞异常且返回 False，用户此前零感知。
        # 此处以返回值判定：写不进去时任务仍按成功收尾，但在任务行写提示
        # （meta.tag_write 不是失败原因，不参与分类与换号）。防御性 try/except
        # 防未来写入器改动或 mutagen 极端路径抛错，行为与返回 False 一致。
        tag_hint = ""
        adopt_hint = ""
        adopted_quality = ""
        adopted = bool(outcome and getattr(outcome, "status", "downloaded") == "adopted")
        if adopted:
            # 目标文件早于本次任务存在（同一首歌）：不改写它的标签，按文件实际
            # 音质登记，并在任务行写明「跳过下载、已登记为已下载」
            adopted_quality = str(getattr(outcome, "quality", "") or "")
            q_desc = quality_label(adopted_quality) if adopted_quality else "音质未知"
            adopt_hint = f"目标文件已存在同一首歌（{q_desc}），跳过下载并登记为已下载"
        # 只要命中了沿用（adopted），无论音质是否识别得出都不能改写它—
        # 该文件早于本次任务存在，属于用户既有文件
        if (write_meta or write_lyric) and not adopted:
            try:
                ok = write_tags(
                    path,
                    {
                        "title": sname,
                        "artist": artists,
                        "album": album_name,
                        "year": year,
                        "cover_url": cover_url,
                        "lyric": lyric,
                        "tlyric": tlyric,
                        "track_no": meta.get("track_no", 0),
                        "disc_no": meta.get("disc_no", 0),
                        "albumartist": meta.get("albumartist", ""),
                    },
                    write_lyric=write_lyric,
                    write_meta=write_meta,
                    # 封面下载可放弃（窗口 6）：命中中止抛 DownloadAborted，
                    # 由下方 except DownloadAborted 收尾，不计为标签写入失败
                    abort_check=abort_check,
                )
            except Exception:
                ok = False
                logger.exception("写入标签时抛出异常（按未写入提示处理）: %s", path)
            if ok is False:
                tag_hint = render(ReasonCode.META_TAG_WRITE,
                                  {"ext": path.suffix or ""})
                logger.warning("标签未写入，任务仍按成功收尾: %s（%s）", path, tag_hint)

        # 标记成功（记录 account_id 用于额度统计）
        # 整段落在一个写事务内：删除竞态终检 → 删失败记录 → upsert → 更新任务行
        with db_conn(write=True) as conn:
            # 删除竞态终检：上面的 write_tags 含封面下载与标签写入，耗时可达
            # 数秒，期间任务行可能已被 delete_task 删除。此时若照常入库，会产生
            # "幽灵 success 记录"——下载历史（以 download_tasks 为数据源）里
            # 看不到它，却通过歌曲去重阻断该歌重新下载。
            # 放在同一事务内把窗口从"秒级"压到"毫秒级"（残余 TOCTOU 见方案 B11）
            gone = conn.execute("SELECT 1 FROM download_tasks WHERE pk = ?",
                                (task_pk,)).fetchone() is None
            # 登记载荷自 0.11.0 起为 dict（含 reason 与任务身份），不能再与
            # 字符串比较；取值统一经 _abort_reason 读取
            if gone or self._abort_reason(task_pk) == "delete":
                # gone=True 说明任务行已消失（删除已提交），此时本次产出的文件
                # 必然是孤儿，default_reason 传 delete 才能把它清掉
                self._consume_abort(task_pk, path if produced else None,
                                    default_reason="delete" if gone else "pause")
                return

            # 只删失败记录（不碰 success 行）；随后 upsert 的部分更新语义见
            # models.upsert_song_success：SET 12 列，downloaded_at/error_msg 保留
            models.delete_failed_song(conn, sid, account.platform)
            song = Song(
                id=sid,
                platform=account.platform,
                name=sname,
                artists=artists or "",
                album=album_name or "",
                duration_ms=duration_ms or 0,
                quality=adopted_quality if adopted else actual_level,
                file_path=str(path),
                file_size=path.stat().st_size if path.exists() else 0,
                playlist_id=pl_id,
                source_name=pl_name or "",
                status="success",
                account_id=account.id,
                downloaded_at=datetime.now(),
                error_msg="",
            )
            models.upsert_song_success(conn, song)

            # 任务行已由上方 gone 判定存在；同步权威歌名（下载历史显示；
            # 歌单任务原名可能是合并串），仅在不等时写，保持原条件
            task_fields: dict = {"status": "done", "progress": 100,
                                 "account_id": account.id}
            # B18：标签未写入的提示只落在任务行（成功态附提示），
            # songs.error_msg 保持空串，避免被当作失败记录
            if adopt_hint:
                task_fields["error_msg"] = adopt_hint
            elif tag_hint:
                task_fields["error_msg"] = tag_hint
            cur_name = conn.execute("SELECT song_name FROM download_tasks WHERE pk = ?",
                                    (task_pk,)).fetchone()["song_name"]
            if cur_name != sname:
                task_fields["song_name"] = sname
            models.update_task(conn, task_pk, **task_fields)
        # 任务进入终态：移除序号映射条目（R2-11，避免映射随历史任务数增长）
        self._drop_seq_mapping(task_pk)
        # 升级替换任务：新文件已成功入库，按校验结果清理旧文件（校验不过只提示不删）
        self._cleanup_replaced_old_file(task_pk, path)
        logger.info("任务完成: %s - %s (账号: %s)", artists, sname, account.name)

    def _cleanup_replaced_old_file(self, task_pk: int, new_path) -> None:
        """升级重下成功后删除旧文件。

        只在以下条件全部满足时删除：旧路径在下载目录内、旧文件存在、记录大小
        大于 0 且与实际大小一致、新旧路径不同。任一不满足不删，只在任务行给出
        人工核对提示。
        """
        task = models.get_task(task_pk)
        old_raw = str(getattr(task, "replace_old_path", "") or "").strip() if task else ""
        if not old_raw:
            return
        if not int(getattr(task, "replace_delete_old", 1) or 0):
            # 用户选择「保留旧文件」：新文件已入库，旧文件不动
            return
        old_size = int(getattr(task, "replace_old_size", 0) or 0)
        hint = ""
        try:
            raw_out = Setting.get("output_dir", "downloads")
            # 破坏性边界：仅有效目录单根（迁移后旧目录记录跳过不删）
            out_dir = _paths_resolve_output_dir(
                raw_out, runtime_root(), create_default=False).path
            old_p = Path(old_raw)
            old_res = old_p.resolve()
            new_res = Path(new_path).resolve()
            if old_res == new_res:
                return
            if not old_res.is_relative_to(out_dir):
                hint = f"旧文件位于下载目录之外，未删除，请人工核对：{old_raw}"
            elif not old_p.exists():
                hint = ""
            elif old_size <= 0:
                hint = f"旧文件大小记录缺失，未删除，请人工核对：{old_raw}"
            elif old_p.stat().st_size != old_size:
                hint = f"旧文件大小与记录不一致，未删除，请人工核对：{old_raw}"
            else:
                # deep=True：删除文件是破坏性操作，必须做全量归一化比较，
                # 否则「同一文件不同写法」的引用会被漏判，旧文件被物理删除
                other = models.get_song_by_path(str(old_p), deep=True)
                if other is not None:
                    hint = f"旧文件仍被其他下载记录引用，未删除，请人工核对：{old_raw}"
                else:
                    old_p.unlink()
                    logger.info("升级替换完成，已删除旧文件: %s", old_p)
        except OSError as e:
            hint = f"旧文件删除失败（{e}），请人工核对：{old_raw}"
        except ValueError as e:
            hint = f"旧文件处理异常（{e}），请人工核对：{old_raw}"
        if hint:
            with db_conn(write=True) as conn:
                models.update_task(conn, task_pk, error_msg=hint)

    def _mark_failed(
        self,
        task_pk: int,
        sid: str,
        name: str,
        artists: str,
        pl_id: int | None,
        pl_name: str,
        reason: str,
        account_id: int | None = None,
        platform: str = "netease",
    ) -> None:
        """标记任务为失败，并记录到 songs 表

        Args:
            platform: 平台标识，默认 netease
        """
        # 入口归一（单点防御全部调用方）：song_name 列可为 NULL，而 Song.name /
        # Song.artists 都是 NOT NULL——None 会在下面 merge(Song(...)) 处抛
        # IntegrityError，且异常早于 task.status="failed"，使任务停在 downloading
        # 且无失败记录。此处收敛后，任何调用方传 None（含 task.song_name 为 NULL
        # 的 _mark_failed_by_pk 转发路径）都安全。
        name = name or ""
        artists = artists or ""
        # platform 是 Song 复合主键一部分（NOT NULL）、source_name 列可 NULL：
        # None 会在 merge(Song(...)) 抛 IntegrityError，且异常早于
        # task.status="failed"，使任务永久卡在 downloading 且无失败记录
        pl_name = pl_name or ""
        platform = platform or "netease"
        with db_conn(write=True) as conn:
            # 用户的暂停请求可能恰好落在「本例已注定失败」与「写库」之间：
            # 此时以 paused 为准，songs 失败记录与任务行都不写，保持两者一致。
            # 任务不会被卡死：失败路径已清掉 .part，用户点「继续」即重新下载
            cur = conn.execute("SELECT status FROM download_tasks WHERE pk = ?",
                               (task_pk,)).fetchone()
            if cur is not None and cur["status"] == "paused":
                logger.info("任务 %s 已处于暂停状态，跳过失败标记（%s）", task_pk, reason)
                return
            # 按 (id, platform) 查询（N1 复合主键后天然防跨平台撞号）：
            # 已有 success 记录时不覆盖（守门在 write_failed_song 内），只更新任务行
            song = Song(
                id=sid,
                platform=platform,
                name=name,
                artists=artists,
                album="",
                duration_ms=0,
                quality="",
                file_path="",
                file_size=0,
                playlist_id=pl_id,
                downloaded_at=datetime.now(),
                status="failed",
                error_msg=reason,
                source_name=pl_name,
                account_id=account_id,
            )
            models.write_failed_song(conn, song)

            if cur is not None:
                models.update_task(conn, task_pk, status="failed",
                                   error_msg=reason, account_id=account_id)
        # 任务进入终态：移除序号映射条目（R2-11）
        self._drop_seq_mapping(task_pk)
        logger.warning("任务失败: %s - %s (%s)", artists, name, reason)

    def _mark_failed_by_pk(self, task_pk: int, reason: str) -> None:
        task = models.get_task(task_pk)
        if not task:
            return
        self._mark_failed(task_pk, task.song_id, task.song_name, task.artists,
                          task.playlist_id, task.playlist_name, reason,
                          account_id=task.account_id,
                          platform=task.platform or "netease")

    # ------------------------------------------------------------------
    # 用户任务控制接口（供 routes/api.py 调用）
    # ------------------------------------------------------------------
    def pause_task(self, pk: int) -> tuple[bool, str]:
        """暂停单个任务

        返回值 (是否成功, 面向用户的提示)。
        对"等待中"的任务只能在队列里保留 pk、等 worker 认领时跳过
        （内存队列无删除指定元素的能力）；对"下载中"的任务则靠
        _abort 登记让下载循环在下一个分块退出。
        """
        # 必须先登记再去改库：worker 并发认领时，若先改库后登记，
        # 认领后的分块循环可能抢在登记之前完成首次判断而漏掉中止
        self._mark_abort(pk, "pause", origin_status="downloading")
        task = models.get_task(pk)
        if not task:
            self._clear_abort(pk)
            return False, "任务不存在"
        if task.status not in RUNNABLE_TASK_STATUSES:
            self._clear_abort(pk)
            return False, f"任务当前状态（{task.status}）不可暂停"
        # progress 刻意保留：让用户看到任务停在哪里；
        # error_msg 清空：原提示（如「全部账号本小时下载额度已满，等待恢复后自动继续」）
        # 在暂停后已不成立，留着会误导
        with db_conn(write=True) as conn:
            models.update_task(conn, pk, status="paused", error_msg="")
        if (task.platform or "") == APPLE_PLATFORM and self._apple_manager is not None:
            try:
                self._apple_manager.pause_task(pk)
            except Exception:
                logger.exception("暂停 Apple 任务 %s 时映射 AMDL 未完成", pk)
        logger.info("任务已暂停: pk=%s", pk)
        return True, "已暂停"

    def resume_task(self, pk: int) -> tuple[bool, str]:
        """继续（恢复）单个已暂停任务

        会顺带解除全局暂停标记：用户点「继续」就是想让它跑，
        否则会出现"点了继续但任务纹丝不动"的困惑。
        """
        task = models.get_task(pk)
        if not task:
            return False, "任务不存在"
        if task.status != "paused":
            return False, f"任务当前状态（{task.status}）不可继续"
        # 条件 UPDATE 保留原状态判定语义（并发下若已被他人改动则不覆盖）
        with db_conn(write=True) as conn:
            conn.execute(
                "UPDATE download_tasks SET status = 'pending', error_msg = '', "
                "progress = 0, updated_at = ? WHERE pk = ? AND status = 'paused'",
                (models._dt_to_str(datetime.now()), pk),
            )
        # 顺序要求：必须先清中止标记再入队，否则 worker 立即取到任务时
        # 仍会看到残留标记而再次中止
        self._clear_abort(pk)
        # 继续 = 撤销删除意图：清掉暂停时写入的待清理登记，避免其在任务
        # 终态后被清理点消费、并让登记表随历史任务增长
        self._clear_cleanup(pk)
        with self._control_lock:
            self._pause_all = False
        if (task.platform or "") == APPLE_PLATFORM:
            if self._apple_manager is not None:
                try:
                    self._apple_manager.resume_task(pk)
                except Exception:
                    logger.exception("继续 Apple 任务 %s 时映射 AMDL 未完成", pk)
            else:
                logger.error("Apple 任务 %s 继续失败：AppleManager 未初始化", pk)
            logger.info("任务已继续: pk=%s", pk)
            return True, "已继续"
        # 按当前优先级入队（R2-10）：「继续」已置顶任务时仍保持优先档
        self._enqueue(pk)
        logger.info("任务已继续: pk=%s (priority=%s)", pk, self._task_priority(pk))
        return True, "已继续"

    def prioritize_task(self, pk: int) -> tuple[bool, str]:
        """置顶任务（立即开始下载 = 置顶插队，不抢占，R2-4/R2-5/R2-8）

        条件（R2-5，任一不满足则拒绝且不产生副作用）：
        - 任务状态为 ``pending``（downloading 置顶无意义；paused 需先「继续」）
        - 平台非 Apple Music（Apple 任务不经下载队列）

        幂等（R2-8）：已处于优先级的任务重复置顶返回成功，但**不重新入队、
        不更新序号映射**——否则会把该任务排到已置顶组的队尾，破坏「先置顶者
        先执行」。全局暂停态下仅改优先级并持久化，不解除全局暂停（R2-10）。
        """
        task = models.get_task(pk)
        if not task:
            return False, "任务不存在"
        if (task.platform or "") == APPLE_PLATFORM:
            return False, "Apple Music 任务不支持插队"
        if task.status != "pending":
            if task.status == "paused":
                return False, "已暂停的任务请先「继续」再置顶"
            if task.status == "downloading":
                return False, "任务正在下载中，无需置顶"
            return False, f"任务当前状态（{task.status}）不可置顶"
        if _to_priority(getattr(task, "priority", 0)) == 1:
            # 幂等：已在优先队列，不重入队（保持「先置顶者先执行」）
            return True, "该任务已在优先队列"
        with db_conn(write=True) as conn:
            models.update_task(conn, pk, priority=1)
        # 重新入队以进入优先档（惰性失效会让旧的普通档条目在出堆时被丢弃）
        self._enqueue(pk, 1)
        logger.info("任务已置顶: pk=%s", pk)
        return True, "已置顶，将在当前任务结束后优先下载"

    def unprioritize_task(self, pk: int) -> tuple[bool, str]:
        """取消置顶（回到队尾，R2-7）

        优先级归零并**重新入队**，序号取当前最大值即排到普通队列尾部。
        堆中残留的旧高优先级条目由惰性失效丢弃。
        刻意不按 created_at 归位——内存队列无法按时间戳插入中间位置。
        """
        task = models.get_task(pk)
        if not task:
            return False, "任务不存在"
        if (task.platform or "") == APPLE_PLATFORM:
            return False, "Apple Music 任务不支持插队"
        if _to_priority(getattr(task, "priority", 0)) == 0:
            return True, "该任务未置顶"
        with db_conn(write=True) as conn:
            models.update_task(conn, pk, priority=0)
        if task.status == "pending":
            # 仅 pending 需重新入队到队尾；paused 的优先级保留，
            # 「继续」时按当前优先级入队（R2-10）
            self._enqueue(pk, 0)
        logger.info("任务已取消置顶: pk=%s", pk)
        return True, "已取消置顶，任务回到队列尾部"

    def prioritize_tasks(self, pks: list[int]) -> dict:
        """批量置顶（R2-9）：语义与既有批量操作一致——超限截断而非整批拒绝

        Returns: {"ok": 成功数, "skipped": 跳过数, "details": [{pk, msg}]}
        """
        ok = 0
        skipped = 0
        details: list[dict] = []
        for pk in pks:
            done, msg = self.prioritize_task(pk)
            if done:
                ok += 1
            else:
                skipped += 1
                if len(details) < 20:
                    details.append({"pk": pk, "msg": msg})
        logger.info("批量置顶：成功 %d，跳过 %d", ok, skipped)
        return {"ok": ok, "skipped": skipped, "details": details}

    def delete_task(self, pk: int) -> tuple[bool, str]:
        """删除单个任务（三种在途状态统一生效，R1-1）

        语义（0.11.0 修正）：
        - `downloading`：登记中止（worker 走 DownloadAborted 分支拿到真实
          .part 路径后清理）
        - `paused` / `pending`：任务不会进入传输循环，worker 永远消费不到
          中止登记；改为登记**待清理**（由独立清理执行点回收 .part）
        - 不再对 `paused` / `pending` 执行「清除中止登记」：原实现会在
          「暂停全部后立即删除」时抹掉尚未被 worker 消费的暂停标记，
          导致卡住的任务继续下载（R1-1 的核心缺陷）

        任务行**立即删除并立即返回**；.part 回收由清理执行点负责，
        不依赖下载 worker（R1-5）。
        """
        task = models.get_task(pk)
        if not task:
            return False, "任务不存在"
        status = task.status
        if status not in ACTIVE_TASK_STATUSES:
            return False, f"任务已结束（{status}），无需删除"
        if (task.platform or "") == APPLE_PLATFORM:
            # Apple 任务不登记两类登记（避免 rowid 复用误伤，R1-12）；
            # 映射取消/清理 AMDL
            self._clear_abort(pk)
            with self._control_lock:
                self._pending_cleanup.pop(pk, None)
            if self._apple_manager is not None:
                try:
                    self._apple_manager.delete_task(pk)
                except Exception:
                    logger.exception("删除 Apple 任务 %s 时映射 AMDL 未完成", pk)
        elif status == "downloading":
            # 任务在传输循环中：必须由 worker 走 DownloadAborted 分支拿到
            # 真实 part_path 并清理，清理执行点不得抢消费（R1-3）
            self._mark_abort(pk, "delete", origin_status="downloading")
        else:
            # paused / pending 分两种情形，必须区分（R1-1 核心修正）：
            # R1-1：**不得无条件清除中止登记**。「状态为 paused」不等于「已不在
            # 传输」——「暂停全部」刚登记的标记可能尚未被 worker 消费，此刻清除
            # 会让下载循环的成员判定转 False，任务继续下完（这正是「暂停全部后
            # 删除反而继续下载」缺陷的根因）。
            prev = self._abort_payload(pk)
            still_transferring = bool(prev and prev.get("origin_status") == "downloading")
            if still_transferring:
                # 仍在传输（pause_all 已登记 downloading 来源、worker 尚未消费）：
                # 保留 downloading 来源并改原因为 delete，交由 worker 走
                # DownloadAborted 拿到真实 part_path 后清理；**不写待清理登记**
                # （否则清理执行点会抢消费并提前清掉中止登记，传输又不中止）
                self._mark_abort(pk, "delete", origin_status="downloading")
            else:
                # 确实未在传输：登记待清理（携带 origin_status 供消费方划分），
                # 若此前暂停已写入精确路径则沿用，否则清理执行点走兜底重建
                part_path = self._existing_cleanup_path(pk)
                self._register_cleanup(pk, "delete", origin_status=status,
                                       part_path=part_path)
                self._mark_abort(pk, "delete", origin_status=status)
        with db_conn(write=True) as conn:
            models.delete_task(conn, pk)
        # 行已删除：移除序号映射条目（R2-11，避免映射随历史任务数增长）
        self._drop_seq_mapping(pk)
        logger.info("任务已删除: pk=%s (原状态 %s)", pk, status)
        return True, "已删除任务"

    def _existing_cleanup_path(self, pk: int) -> Path | None:
        """取该 pk 已登记的精确 .part 路径（来自此前的暂停收尾）"""
        with self._control_lock:
            payload = self._pending_cleanup.get(pk)
        if payload and payload.get("part_path") is not None:
            return Path(payload["part_path"])
        return None

    def pause_all(self) -> int:
        """暂停全部在途任务，返回受影响数量"""
        with self._control_lock:
            self._pause_all = True
        tasks = models.list_tasks(RUNNABLE_TASK_STATUSES)
        pks = [t.pk for t in tasks]
        for t in tasks:
            if (t.platform or "") == APPLE_PLATFORM:
                # Apple 任务不进入 _abort 体系，逐条映射 AMDL 取消/暂停
                if self._apple_manager is not None:
                    try:
                        self._apple_manager.pause_task(t.pk)
                    except Exception:
                        logger.exception("暂停全部时映射 Apple 任务 %s 未完成", t.pk)
                continue
            # 逐一登记而不是只登记"当前正在下载的那个"：与「暂停全部」
            # 并发的 worker 可能正处于「认领状态 → 进入传输」的窗口内，
            # 此刻它尚未成为"当前任务"，只登记一个会漏掉它 —— 表现为
            # 界面显示已暂停、文件却仍在下载
            # origin_status 取任务**登记时刻的真实状态**（R1-3 消费方划分依据）：
            # downloading 来源由 worker 消费（任务确在传输循环内），
            # pending 来源由清理执行点/状态守门清理（任务不会进入传输循环）
            self._mark_abort(t.pk, "pause", origin_status=t.status)
        if pks:
            with db_conn(write=True) as conn:
                models.update_tasks_where(conn, pks, status="paused")
        logger.info("已暂停全部任务：%d 个", len(pks))
        return len(pks)

    def resume_all(self) -> int:
        """继续全部已暂停任务，返回受影响数量"""
        with self._control_lock:
            self._pause_all = False
        pks = [t.pk for t in models.list_tasks(("paused",))]
        if pks:
            with db_conn(write=True) as conn:
                models.update_tasks_where(conn, pks, status="pending",
                                          progress=0, error_msg="")
        for pk in pks:
            self._clear_abort(pk)
            self._clear_cleanup(pk)   # 同上：继续即撤销删除意图
            t = models.get_task(pk)
            if t is not None and (t.platform or "") == APPLE_PLATFORM:
                if self._apple_manager is not None:
                    try:
                        self._apple_manager.resume_task(pk)
                    except Exception:
                        logger.exception("继续全部时映射 Apple 任务 %s 未完成", pk)
                else:
                    logger.error("Apple 任务 %s 继续失败：AppleManager 未初始化", pk)
                continue
            # 复用上面已读到的任务行取优先级，避免 _enqueue 再查一次（N+1）
            self._enqueue(pk, _to_priority(getattr(t, "priority", 0)))
        logger.info("已继续全部任务：%d 个", len(pks))
        return len(pks)

    def is_globally_paused(self) -> bool:
        """全局暂停标记（内存态，不跨进程重启保留）"""
        with self._control_lock:
            return self._pause_all

    # ------------------------------------------------------------------
    # 状态查询
    # ------------------------------------------------------------------
    def get_active_tasks(self) -> list[dict]:
        # 一次 LEFT JOIN accounts 取账号名（原实现循环内 Account.query.get 是 N+1）
        # 保留给测试/脚本：路由已改分页（models.query_active_tasks_page）与
        # 轻量状态（get_task_summary），不再走本方法
        return models.list_active_tasks_with_account()

    def get_task_summary(self) -> tuple[dict, bool, dict | None]:
        """在途任务聚合（轻量状态接口用）：(counts, has_active, downloading)"""
        return models.get_active_task_summary()

    def refresh_schedule(self) -> None:
        self._refresh_schedule()
