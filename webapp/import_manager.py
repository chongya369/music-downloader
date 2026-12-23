"""导入歌单后台匹配、分页筛选与批量操作管理。

- 单守护线程串行处理待匹配批次，所有搜索（后台匹配与手动换平台重搜）共用
  同一节奏锁，两次搜索之间至少间隔 1.5~3 秒；
- 单首搜索最多尝试 3 次（失败按 30 秒 / 2 分钟退避），仍失败只标记该条
  「未找到（搜索失败）」并继续下一首；连续 3 首不同条目搜索失败才自动暂停整批；
- 匹配结果逐条落库，NAS 重启或手动暂停后可从断点续跑（只处理 status=pending 的条目）；
- 入队沿用现有 download_tasks + TaskManager._enqueue，去重规则与歌单同步一致；
  已有较低音质（如 320K）而本次目标为无损时单独分组确认升级；
- 列表页使用服务端筛选 / 搜索 / 排序 / 分页（每页 50），批量确认、跳过、恢复
  逐条校验，跳过保留跳过前状态（prev_status）与候选以便恢复。
"""
from __future__ import annotations

import json
import logging
import random
import threading
import time
from pathlib import Path

import import_store as store
import models
from core import audio_identity, import_list
from core.paths import is_library_path
from models import DownloadTask, db_conn

logger = logging.getLogger(__name__)

SEARCH_PLATFORMS = ("netease", "qq", "kugou")
_SEARCH_INTERVAL = (1.5, 3.0)
_BACKOFF = (30.0, 120.0, 300.0)
_MAX_ATTEMPTS = 3
# 连续多少首不同条目搜索失败后暂停整批（单首持续失败不卡整批）
_MAX_CONSECUTIVE_FAILED = 3
# 导入清单规模上限：防超大文件/超长粘贴拖垮解析与页面
MAX_IMPORT_ROWS = 5000
MAX_IMPORT_BYTES = 2 * 1024 * 1024
# 批量 IN 查询的分批大小（SQLite 变量数上限约 999）
_IN_BATCH = 500

# 列表筛选标签与判定（按派生处理状态过滤）
VIEW_FILTERS = ("all", "needs_confirm", "todo", "ready", "active",
                "downloaded", "skipped", "not_found")
SORT_KEYS = ("seq", "score", "title", "artist", "status", "updated")
# 状态排序优先级：待处理异常在前，其次待处理、已下载，最后未找到
_STATUS_PRIORITY = {
    "upgrade": 0, "failed": 1, "record_missing": 1, "needs_confirm": 2,
    "matched_ready": 3, "active": 4, "downloaded": 5, "existing": 5,
    "lossy": 6, "skipped": 7, "not_found": 8, "pending": 9,
}
_SKIP_ALLOWED = ("needs_confirm", "matched", "not_found")


_LINK_HOSTS = (
    ("netease", ("music.163.com", "163cn.tv", "163.com")),
    ("qq", ("y.qq.com", "qq.com")),
    ("kugou", ("kugou.com",)),
)


def detect_link_platform(link: str) -> str | None:
    """识别歌单链接所属平台。

    按 urlparse 的 hostname 做白名单匹配（与 parse_kugou_share 的 SSRF 约束
    对齐）：子串匹配会把 ``evil.com/?x=qq.com`` 误判为 QQ 歌单链接并向上游
    发起请求。
    """
    from urllib.parse import urlparse
    text = str(link or "").strip()
    if not text:
        return None
    try:
        host = (urlparse(text if "://" in text else "//" + text).hostname or "").lower()
    except ValueError:
        return None
    if not host:
        return None
    for platform, domains in _LINK_HOSTS:
        for d in domains:
            if host == d or host.endswith("." + d):
                return platform
    return None


def _safe_int(value, default: int = 0, lo: int | None = None, hi: int | None = None) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    if lo is not None:
        n = max(lo, n)
    if hi is not None:
        n = min(hi, n)
    return n


def _norm_path(p: str) -> str:
    import os
    try:
        return os.path.normcase(os.path.abspath(str(p)))
    except (OSError, ValueError):
        return str(p)


def _build_path_index() -> dict[str, list[tuple[str, str]]]:
    """成功记录按归一化路径的索引：norm_path -> [(id, platform)]。

    批量删除批次时只建一次，避免逐条全表扫 songs（O(N×M)）。
    """
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id, platform, file_path FROM songs "
            "WHERE status = 'success' AND file_path IS NOT NULL AND file_path != ''"
        ).fetchall()
    idx: dict[str, list[tuple[str, str]]] = {}
    for r in rows:
        idx.setdefault(_norm_path(r["file_path"]), []).append(
            (str(r["id"]), str(r["platform"] or "")))
    return idx


class ImportManager:
    def __init__(self, task_manager=None, search_fn=None, sleep_fn=time.sleep,
                 interval: tuple[float, float] | None = None,
                 backoff: tuple[float, ...] | None = None):
        self._tm = task_manager
        self._search_fn = search_fn
        self._sleep = sleep_fn
        self._interval = interval if interval is not None else _SEARCH_INTERVAL
        self._backoff = backoff if backoff is not None else _BACKOFF
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._paused: set[int] = set()
        # 全局搜索节奏锁：后台匹配线程与手动换平台重搜共用
        self._pace_lock = threading.Lock()
        self._last_search_ts = 0.0

    # ------------------------------------------------------------------
    # 批次生命周期
    # ------------------------------------------------------------------
    def create_batch(self, name: str, source_type: str, source_ref: str,
                     platform: str, rows: list[dict]) -> int:
        if platform not in SEARCH_PLATFORMS:
            raise ValueError(f"不支持的下载平台: {platform}")
        if not rows:
            raise ValueError("清单为空，没有可导入的歌曲")
        if len(rows) > MAX_IMPORT_ROWS:
            raise ValueError(
                f"清单条数超出上限（{len(rows)} 首，最多 {MAX_IMPORT_ROWS} 首），请拆分后分批导入")
        batch_id = store.create_batch(name, source_type, source_ref, platform, rows)
        self._ensure_worker()
        return batch_id

    def pause_batch(self, batch_id: int) -> None:
        self._paused.add(batch_id)
        store.update_batch(batch_id, status="paused")

    def resume_batch(self, batch_id: int) -> None:
        self._paused.discard(batch_id)
        store.update_batch(batch_id, status="pending", error_msg="")
        self._ensure_worker()

    def start(self) -> None:
        """进程启动时调用：续跑 pending/matching 批次（NAS 重启后断点续跑）。

        与 announcement_service 的差异：匹配线程按需唤醒即可，但重启后若不
        主动拉起，遗留的 pending 批次会一直停在「待匹配」，与模块 docstring
        「NAS 重启或手动暂停后可从断点续跑」不符。
        """
        self._ensure_worker()

    def _ensure_worker(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(
                target=self._worker_loop, name="import-matcher", daemon=True
            )
            self._thread.start()

    def _worker_loop(self) -> None:
        while True:
            batch = store.next_pending_batch()
            if not batch:
                with self._lock:
                    batch = store.next_pending_batch()
                    if not batch:
                        self._thread = None
                        return
            try:
                self._process_batch(int(batch["id"]))
            except Exception:
                logger.exception("导入批次 %s 匹配线程异常", batch.get("id"))
                store.update_batch(int(batch["id"]), status="paused",
                                   error_msg="匹配线程异常，已暂停，请查看日志后继续")

    def _is_paused(self, batch_id: int) -> bool:
        if batch_id in self._paused:
            return True
        b = store.get_batch(batch_id)
        return not b or b.get("status") in ("paused", "completed")

    def _pace(self) -> None:
        """按随机间隔等待：与上次搜索至少隔一个间隔（在节奏锁内完成）。"""
        lo, hi = (self._interval or (0, 0))
        gap = random.uniform(lo, hi) if hi > 0 else 0
        if gap > 0:
            now = time.monotonic()
            if self._last_search_ts:
                wait = gap - (now - self._last_search_ts)
                if wait > 0:
                    self._sleep(wait)
            else:
                self._sleep(gap)

    def _paced_search(self, platform: str, keyword: str) -> list[dict]:
        """所有搜索的统一入口：串行化并保证 1.5~3 秒随机间隔。"""
        with self._pace_lock:
            try:
                self._pace()
                return self._search(platform, keyword)
            finally:
                self._last_search_ts = time.monotonic()

    def _process_batch(self, batch_id: int) -> None:
        batch = store.get_batch(batch_id)
        if not batch or batch.get("status") not in ("pending", "matching"):
            return
        store.update_batch(batch_id, status="matching", error_msg="")
        platform = batch.get("platform") or "qq"
        consecutive_failed = 0
        # recount 批量落库：每 20 条一次，循环末尾/退出前兜底一次，
        # 避免 5000 条批次产生上万次写连接
        dirty = {"n": 0}

        def _recount(force: bool = False) -> None:
            dirty["n"] += 1
            if force or dirty["n"] >= 20:
                store.recount_batch(batch_id)
                dirty["n"] = 0

        # 外层循环：处理期间若有条目被「恢复」回 pending（或晚到写入），
        # 再扫一遍；全部条目都不再 pending 才标记批次完成
        while True:
            if self._is_paused(batch_id):
                _recount(force=True)
                return
            # 只取待处理条目 id：完整行随后逐条 get_item 重读，避免每轮全量
            # 读 + 逐行解码 JSON 列
            pending_ids = store.list_pending_ids(batch_id)
            if not pending_ids:
                break
            _recount(force=True)      # 每轮开始前把上一轮累计计数落库
            for item_id in pending_ids:
                if self._is_paused(batch_id):
                    _recount(force=True)
                    return
                # 条目可能已被页面操作（跳过/改选/删除），处理前重读当前状态
                fresh = store.get_item(int(item_id))
                if not fresh or fresh.get("status") != "pending":
                    continue
                keyword = import_list.build_search_keyword(fresh)
                if not keyword:
                    store.update_item(fresh["id"], status="not_found", reason="清单缺少歌名")
                    _recount()
                    continue
                result = None
                last_err = ""
                for attempt in range(_MAX_ATTEMPTS):
                    if self._is_paused(batch_id):
                        _recount(force=True)
                        return
                    try:
                        candidates = self._paced_search(platform, keyword)
                        result = import_list.match_row(fresh, candidates)
                        break
                    except Exception as e:  # 网络/上游异常：退避重试
                        last_err = str(e)
                        logger.warning("导入搜索失败 [%s] %s（第 %d 次）: %s",
                                       platform, keyword, attempt + 1, e)
                        if attempt < _MAX_ATTEMPTS - 1:
                            delay = self._backoff[min(attempt, len(self._backoff) - 1)]
                            self._sleep(delay)
                # 搜索耗时期间用户可能已跳过 / 改选 / 删除该条：不得覆盖用户操作
                current = store.get_item(int(fresh["id"]))
                if not current or current.get("status") != "pending":
                    continue
                if result is None:
                    # 单条持续失败：只标记本条并继续下一首，不再卡死整批
                    consecutive_failed += 1
                    store.update_item(
                        fresh["id"], status="not_found", score=0,
                        reason=f"搜索失败（连续 {_MAX_ATTEMPTS} 次）：{last_err}"[:500],
                        candidates_json="[]", selected_json="",
                        error_msg=f"搜索失败：{last_err}"[:300],
                    )
                    _recount()
                    if consecutive_failed >= _MAX_CONSECUTIVE_FAILED:
                        _recount(force=True)
                        store.update_batch(
                            batch_id, status="paused",
                            error_msg=(f"连续 {consecutive_failed} 首搜索失败，已自动暂停："
                                       f"{last_err}"),
                        )
                        return
                    continue
                consecutive_failed = 0
                store.update_item(
                    fresh["id"],
                    status=result["status"],
                    score=int(result["score"]),
                    reason=str(result["reason"] or "")[:500],
                    candidates_json=json.dumps(result["candidates"], ensure_ascii=False),
                    selected_json=json.dumps(result["selected"], ensure_ascii=False)
                    if result["selected"] else "",
                    error_msg="",
                    prev_status="",
                )
                _recount()
        if not self._is_paused(batch_id):
            store.update_batch(batch_id, status="completed")
        store.recount_batch(batch_id)

    # ------------------------------------------------------------------
    # 搜索
    # ------------------------------------------------------------------
    def _get_tm(self):
        if self._tm is None:
            raise RuntimeError("任务管理器未初始化")
        return self._tm

    def _search(self, platform: str, keyword: str) -> list[dict]:
        if self._search_fn is not None:
            return self._search_fn(platform, keyword) or []
        if platform not in SEARCH_PLATFORMS:
            raise ValueError(f"不支持的平台: {platform}")
        client = self._get_tm().get_default_client(platform)
        res = client.search_songs(keyword, limit=10) or {}
        out = []
        for it in res.get("items") or []:
            if not isinstance(it, dict) or not it.get("id"):
                continue
            out.append({
                "id": str(it.get("id")),
                "name": str(it.get("name") or ""),
                "artists": str(it.get("artists") or ""),
                "album": str(it.get("album") or ""),
                "fee": int(it.get("fee") or 0),
                "platform": platform,
            })
        return out

    # ------------------------------------------------------------------
    # 链接来源
    # ------------------------------------------------------------------
    def fetch_link_playlist(self, link: str) -> dict:
        """解析歌单分享链接并拉取源平台曲目元数据（仅读取，不下载）。"""
        src = detect_link_platform(link)
        if not src:
            raise ValueError("无法识别歌单链接所属平台（支持网易云、QQ音乐、酷狗音乐）")
        if src == "netease":
            from core.providers.netease.parse_links import parse_playlist_id as _parse
            pid = _parse(link)
        elif src == "qq":
            from core.providers.qq.parse_links import parse_qq_playlist_id as _parse
            pid = _parse(link)
        else:
            from core.providers.kugou.parse_links import (
                parse_kugou_playlist_id, parse_kugou_share,
            )
            from core.providers.kugou.client import register_gcid
            parsed = parse_kugou_share(link)
            if parsed:
                pid = parsed["id"]
                register_gcid(pid, parsed["gcid"])
            else:
                pid = parse_kugou_playlist_id(link)
        if pid is None:
            raise ValueError("无法解析歌单 ID，请检查链接是否完整")
        client = self._get_tm().get_default_client(src)
        detail = client.get_playlist_detail(int(pid)) or {}
        tracks = detail.get("tracks") or []
        rows = []
        for t in tracks:
            if not isinstance(t, dict):
                continue
            name = str(t.get("name") or "").strip()
            if not name:
                continue
            dur = t.get("duration_ms")
            rows.append({
                "title": name,
                "artist": str(t.get("artists") or "").strip(),
                "album": str(t.get("album") or "").strip(),
                "duration": int(int(dur) // 1000) if dur else 0,
            })
        rows = import_list.dedupe_rows(rows)
        if not rows:
            raise ValueError("未获取到歌单曲目（歌单不存在、无权限或上游无响应）")
        return {
            "source_platform": src,
            "playlist_id": pid,
            "name": str(detail.get("name") or "").strip() or "歌单导入",
            "rows": rows,
        }

    # ------------------------------------------------------------------
    # 单条操作
    # ------------------------------------------------------------------
    def research_item(self, item_id: int, platform: str) -> dict:
        """换平台重搜：与后台匹配共用节奏锁，同样遵守 1.5~3 秒间隔。"""
        if platform not in SEARCH_PLATFORMS:
            raise ValueError(f"不支持的平台: {platform}")
        item = store.get_item(item_id)
        if not item:
            raise ValueError("条目不存在")
        if item.get("status") == "enqueued":
            raise ValueError("已入队的条目不能换平台重搜")
        if item.get("status") == "pending":
            raise ValueError("该条目仍在等待匹配，请稍后再试")
        keyword = import_list.build_search_keyword(item)
        if not keyword:
            raise ValueError("该条目缺少歌名，无法搜索")
        try:
            candidates = self._paced_search(platform, keyword)
        except Exception as e:
            store.update_item(item_id, error_msg=f"搜索失败：{e}"[:300])
            raise ValueError(f"搜索失败：{e}") from e
        result = import_list.match_row(item, candidates)
        store.update_item(
            item_id,
            status=result["status"],
            score=int(result["score"]),
            reason=str(result["reason"] or "")[:500],
            candidates_json=json.dumps(result["candidates"], ensure_ascii=False),
            selected_json=json.dumps(result["selected"], ensure_ascii=False)
            if result["selected"] else "",
            error_msg="",
            prev_status="",
        )
        store.recount_batch(int(item["batch_id"]))
        return store.get_item(item_id)

    def select_item(self, item_id: int, index: int | None = None,
                    skip: bool = False) -> dict:
        item = store.get_item(item_id)
        if not item:
            raise ValueError("条目不存在")
        if item.get("status") == "enqueued":
            raise ValueError("已入队的条目不能再修改候选或跳过")
        if skip:
            prev = item["status"] if item["status"] != "skipped" else (
                item.get("prev_status") or "needs_confirm")
            # 保留候选与已选结果，便于「恢复」后直接继续确认/入队
            store.update_item(item_id, status="skipped", prev_status=prev,
                              reason="人工跳过", error_msg="")
        else:
            entry = next((c for c in item["candidates"]
                          if int(c.get("index", -1)) == int(index)), None)
            if entry is None:
                raise ValueError("候选不存在，请刷新后重试")
            store.update_item(
                item_id,
                status="matched",
                score=int(entry.get("score") or 0),
                reason="人工确认：" + ("；".join(entry.get("reasons") or []) or "已选择候选"),
                selected_json=json.dumps(entry.get("candidate") or {}, ensure_ascii=False),
                error_msg="",
                prev_status="",
            )
        store.recount_batch(int(item["batch_id"]))
        return store.get_item(item_id)

    def confirm_item(self, item_id: int) -> dict:
        """确认一条待确认：采纳已选候选（下拉选过的），否则为首位候选。"""
        item = store.get_item(item_id)
        if not item:
            raise ValueError("条目不存在")
        if item["status"] != "needs_confirm":
            raise ValueError("该条目不是待确认状态，无需重复确认")
        cands = item.get("candidates") or []
        if not cands:
            raise ValueError("该条目没有可用候选")
        sel = item.get("selected") or {}
        entry = None
        if sel:
            entry = next((c for c in cands
                          if str((c.get("candidate") or {}).get("id")) == str(sel.get("id"))
                          and str((c.get("candidate") or {}).get("platform") or "") ==
                          str(sel.get("platform") or "")), None)
        if entry is None:
            entry = cands[0]
        store.update_item(
            item_id,
            status="matched",
            score=int(entry.get("score") or item.get("score") or 0),
            reason="人工确认：" + ("；".join(entry.get("reasons") or []) or "已选择候选"),
            selected_json=json.dumps(entry.get("candidate") or {}, ensure_ascii=False),
            error_msg="",
            prev_status="",
        )
        store.recount_batch(int(item["batch_id"]))
        return store.get_item(item_id)

    def restore_item(self, item_id: int) -> dict:
        """恢复已跳过条目到跳过前的匹配状态（不直接入队）。"""
        item = store.get_item(item_id)
        if not item:
            raise ValueError("条目不存在")
        if item["status"] != "skipped":
            raise ValueError("只有已跳过的条目可以恢复")
        prev = str(item.get("prev_status") or "").strip()
        if prev not in ("matched", "needs_confirm", "not_found", "pending"):
            cands = item.get("candidates") or []
            prev = "needs_confirm" if cands else "not_found"
        reason = ""
        if prev == "matched" and not item.get("selected") and (item.get("candidates") or []):
            prev = "needs_confirm"
        store.update_item(item_id, status=prev, prev_status="", error_msg="", reason=reason)
        store.recount_batch(int(item["batch_id"]))
        if prev == "pending":
            self._wake_if_batch_completed(int(item["batch_id"]))
        return store.get_item(item_id)

    def _wake_if_batch_completed(self, batch_id: int) -> None:
        """恢复到 pending 后，批次若已标记完成则重新打开并唤醒匹配线程。"""
        b = store.get_batch(batch_id)
        if b and b.get("status") == "completed":
            store.update_batch(batch_id, status="pending", error_msg="")
            self._ensure_worker()

    # ------------------------------------------------------------------
    # 批量操作（确认 / 跳过 / 恢复，逐条校验、部分成功）
    # ------------------------------------------------------------------
    def batch_confirm_plan(self, batch_id: int, item_ids: list[int]) -> dict:
        """待确认条目的确认预检：共多少首、其中 ≥80% 与 <80% 各多少首。"""
        items = self._selected_items(batch_id, item_ids)
        total = ge80 = lt80 = 0
        for it in items:
            if it["status"] != "needs_confirm" or not (it.get("candidates") or []):
                continue
            total += 1
            score = int(it.get("score") or 0)
            if score >= 80:
                ge80 += 1
            else:
                lt80 += 1
        return {"total": total, "ge80": ge80, "lt80": lt80}

    def _selected_items(self, batch_id: int, item_ids: list[int] | None) -> list[dict]:
        wanted = {int(x) for x in item_ids} if item_ids is not None else None
        out = []
        for it in store.list_items(batch_id):
            if wanted is not None and int(it["id"]) not in wanted:
                continue
            out.append(it)
        return out

    def _confirm_one(self, item: dict, min_score: int | None) -> str:
        """确认单条待确认；返回空串表示成功，否则为跳过原因。"""
        if item["status"] != "needs_confirm":
            return "不是待确认状态"
        cands = item.get("candidates") or []
        if not cands:
            return "没有可用候选"
        score = int(item.get("score") or 0)
        if min_score is not None and score < int(min_score):
            return f"匹配度 {score}% 低于 {int(min_score)}%"
        sel = item.get("selected") or {}
        entry = None
        if sel:
            entry = next((c for c in cands
                          if str((c.get("candidate") or {}).get("id")) == str(sel.get("id"))
                          and str((c.get("candidate") or {}).get("platform") or "") ==
                          str(sel.get("platform") or "")), None)
        if entry is None:
            entry = cands[0]
        store.update_item(
            item["id"], status="matched",
            score=int(entry.get("score") or score),
            reason="人工确认：" + ("；".join(entry.get("reasons") or []) or "批量确认"),
            selected_json=json.dumps(entry.get("candidate") or {}, ensure_ascii=False),
            error_msg="", prev_status="",
        )
        return ""

    def batch_items(self, batch_id: int, item_ids: list[int], action: str,
                    min_score: int | None = None) -> dict:
        """批量确认 / 跳过 / 恢复 / 确认预检（action=plan）。

        逐条校验，不符合条件的条目记入 skipped 并写明原因，不因个别失效失败。
        """
        action = str(action or "").strip().lower()
        items = self._selected_items(batch_id, item_ids)
        if action == "plan":
            return self.batch_confirm_plan(batch_id, item_ids)
        if action not in ("confirm", "skip", "restore"):
            raise ValueError("不支持的批量操作（可选 confirm / skip / restore）")
        if min_score is not None:
            min_score = _safe_int(min_score, 0, lo=0, hi=100)
        done = 0
        skipped: list[dict] = []
        changed = False
        restored_pending = False
        for it in items:
            title = str(it.get("title") or "")
            if action == "confirm":
                reason = self._confirm_one(it, min_score)
            elif action == "skip":
                if it["status"] not in _SKIP_ALLOWED:
                    if it["status"] == "pending":
                        reason = "仍在等待匹配，暂不可跳过"
                    elif it["status"] == "enqueued":
                        reason = "已入队，不能跳过"
                    elif it["status"] == "skipped":
                        reason = "已经跳过"
                    else:
                        reason = "当前状态不可跳过"
                else:
                    store.update_item(it["id"], status="skipped",
                                      prev_status=it["status"], reason="人工跳过",
                                      error_msg="")
                    reason = ""
            else:  # restore
                if it["status"] != "skipped":
                    reason = "不是已跳过状态"
                else:
                    prev = str(it.get("prev_status") or "").strip()
                    if prev not in ("matched", "needs_confirm", "not_found", "pending"):
                        prev = "needs_confirm" if (it.get("candidates") or []) else "not_found"
                    if (prev == "matched" and not it.get("selected")
                            and (it.get("candidates") or [])):
                        prev = "needs_confirm"
                    store.update_item(it["id"], status=prev, prev_status="",
                                      error_msg="", reason="")
                    if prev == "pending":
                        restored_pending = True
                    reason = ""
            if reason:
                skipped.append({"item_id": it["id"], "title": title, "reason": reason})
            else:
                done += 1
                changed = True
        if changed:
            store.recount_batch(batch_id)
        if restored_pending:
            self._wake_if_batch_completed(batch_id)
        return {"action": action, "done": done, "skipped": skipped}

    # ------------------------------------------------------------------
    # 列表：筛选 / 搜索 / 排序 / 分页 + 下载结果派生
    # ------------------------------------------------------------------
    def _bulk_maps(self, items=None):
        """一次取出任务、成功歌曲与在途任务索引，避免逐条查库。

        传入 items 时按 task_pk 与 song_id 分批 IN 查询，不再全表加载
        （download_tasks 随历史无限增长、songs 也持续变大，全表扫描会随库
        变大明显劣化）。items 为 None 时保留整库加载（兼容旧调用方）。
        """
        tasks: dict[int, dict] = {}
        songs: dict[tuple[str, str], dict] = {}
        active: dict[tuple[str, str], str] = {}
        if items is None:
            with db_conn() as conn:
                for r in conn.execute(
                    "SELECT pk, platform, song_id, status, progress, error_msg, updated_at "
                    "FROM download_tasks"
                ).fetchall():
                    d = dict(r)
                    tasks[int(d["pk"])] = d
                    if d["status"] in models.ACTIVE_TASK_STATUSES:
                        active[(str(d["platform"] or ""), str(d["song_id"] or ""))] = d["status"]
                for r in conn.execute(
                    "SELECT id, platform, name, artists, quality, file_path, file_size "
                    "FROM songs WHERE status = 'success'"
                ).fetchall():
                    d = dict(r)
                    songs[(str(d["platform"] or ""), str(d["id"]))] = d
            return tasks, songs, active

        pks: set[int] = set()
        sids: set[str] = set()
        for it in items:
            pk = it.get("task_pk")
            if pk:
                try:
                    pks.add(int(pk))
                except (TypeError, ValueError):
                    pass
            sel = it.get("selected") or {}
            sid = str(sel.get("id") or "")
            if sid:
                sids.add(sid)

        with db_conn() as conn:
            pk_list = sorted(pks)
            for i in range(0, len(pk_list), _IN_BATCH):
                chunk = pk_list[i:i + _IN_BATCH]
                marks = ", ".join("?" * len(chunk))
                for r in conn.execute(
                    "SELECT pk, platform, song_id, status, progress, error_msg, updated_at "
                    f"FROM download_tasks WHERE pk IN ({marks})", chunk
                ).fetchall():
                    d = dict(r)
                    tasks[int(d["pk"])] = d
                    sid = str(d["song_id"] or "")
                    if sid:
                        sids.add(sid)      # 任务侧 song_id 也要覆盖（汇总按任务取歌曲）

            sid_list = sorted(sids)
            active_statuses = tuple(models.ACTIVE_TASK_STATUSES)
            if sid_list and active_statuses:
                # 在途判定必须按 song_id 查全表：其他批次/升级任务的在途状态
                # 不在本次 items 的 task_pk 里
                smarks = ", ".join("?" * len(active_statuses))
                for i in range(0, len(sid_list), _IN_BATCH):
                    chunk = sid_list[i:i + _IN_BATCH]
                    marks = ", ".join("?" * len(chunk))
                    for r in conn.execute(
                        "SELECT platform, song_id, status FROM download_tasks "
                        f"WHERE status IN ({smarks}) AND song_id IN ({marks})",
                        [*active_statuses, *chunk],
                    ).fetchall():
                        active[(str(r["platform"] or ""), str(r["song_id"] or ""))] = r["status"]

            for i in range(0, len(sid_list), _IN_BATCH):
                chunk = sid_list[i:i + _IN_BATCH]
                marks = ", ".join("?" * len(chunk))
                for r in conn.execute(
                    "SELECT id, platform, name, artists, quality, file_path, file_size "
                    f"FROM songs WHERE status = 'success' AND id IN ({marks})", chunk
                ).fetchall():
                    d = dict(r)
                    songs[(str(d["platform"] or ""), str(d["id"]))] = d
        return tasks, songs, active

    def enrich_items(self, batch: dict, items: list[dict],
                     maps=None) -> list[dict]:
        """给条目附加下载结果、库中已有、升级待确认与派生视图状态。"""
        tasks, songs, active = maps or self._bulk_maps(items)
        batch_platform = batch.get("platform") or "qq"
        level_cache: dict[str, str] = {}

        def target_q(platform: str) -> str:
            if platform not in level_cache:
                level_cache[platform] = self.target_quality(platform)
            return level_cache[platform]

        for it in items:
            sel = it.get("selected") or {}
            platform = str(sel.get("platform") or batch_platform or "qq")
            sid = str(sel.get("id") or "")
            tq = target_q(platform)
            it["target_quality"] = tq
            it["target_quality_label"] = audio_identity.quality_label(tq)
            task = tasks.get(int(it["task_pk"])) if it.get("task_pk") else None
            song = songs.get((platform, sid)) if sid else None
            active_status = active.get((platform, sid)) if sid else None
            it["download"] = None
            it["existing"] = None
            it["view_status"] = "pending"
            it["error_text"] = it.get("error_msg") or ""
            it["actual_quality"] = ""
            it["actual_quality_label"] = ""
            it["file_path"] = ""

            if song:
                q = str(song.get("quality") or "")
                satisfied = (audio_identity.is_lossless(q)
                             or audio_identity.quality_rank(q) >= audio_identity.quality_rank(tq))
                it["existing"] = {
                    "quality": q,
                    "quality_label": audio_identity.quality_label(q),
                    "file_path": str(song.get("file_path") or ""),
                    "file_size": int(song.get("file_size") or 0),
                    "lossless": audio_identity.is_lossless(q),
                    "satisfied": bool(satisfied),
                }

            if task:
                st = str(task.get("status") or "")
                d = {
                    "status": st,
                    "progress": int(task.get("progress") or 0),
                    "error": str(task.get("error_msg") or ""),
                }
                it["download"] = d
                if st == "done" and song is not None:
                    q = str(song.get("quality") or "")
                    it["actual_quality"] = q
                    it["actual_quality_label"] = audio_identity.quality_label(q)
                    it["file_path"] = str(song.get("file_path") or "")
                    if audio_identity.is_lossless(q):
                        it["view_status"] = "downloaded"
                    else:
                        it["view_status"] = "lossy"
                        if not it["error_text"]:
                            it["error_text"] = f"未拿到无损，实际音质：{it['actual_quality_label']}"
                elif st == "done":
                    # 任务完成但 songs 表里已找不到对应成功记录（可能被音频库
                    # 清理/合并或删批次时删掉）：不能当「已下载无损」展示
                    it["view_status"] = "record_missing"
                    if not it["error_text"]:
                        it["error_text"] = ("下载任务已完成，但下载记录已不存在"
                                            "（可能已被清理），文件可能仍在下载目录")
                elif st == "failed":
                    it["view_status"] = "failed"
                    if d["error"] and not it["error_text"]:
                        it["error_text"] = d["error"]
                elif st == "skipped":
                    it["view_status"] = "skipped"
                else:
                    it["view_status"] = "active"
            elif it["status"] == "needs_confirm":
                it["view_status"] = "needs_confirm"
            elif it["status"] == "matched":
                ex = it["existing"]
                if ex is not None:
                    if (not ex["satisfied"] and audio_identity.is_lossless(tq)):
                        it["view_status"] = "upgrade"
                    elif ex["satisfied"]:
                        it["view_status"] = "existing"
                        it["actual_quality"] = ex["quality"]
                        it["actual_quality_label"] = ex["quality_label"]
                        it["file_path"] = ex["file_path"]
                    else:
                        it["view_status"] = "matched_ready"
                elif active_status:
                    it["view_status"] = "active"
                else:
                    it["view_status"] = "matched_ready"
            elif it["status"] == "not_found":
                it["view_status"] = "not_found"
            elif it["status"] == "skipped":
                it["view_status"] = "skipped"
            elif it["status"] == "enqueued":
                if it.get("task_pk") and task is None:
                    # task_pk 指向的任务已被删除：与 batch_summary 口径统一为
                    # record_missing（此前永久显示「下载中」却无任务可操作）
                    it["view_status"] = "record_missing"
                    if not it["error_text"]:
                        it["error_text"] = "对应下载任务已不存在，可重新入队"
                else:
                    it["view_status"] = "active"
            else:
                it["view_status"] = "pending"
            if it["view_status"] in ("skipped", "not_found") and it.get("error_msg") \
                    and not it["error_text"]:
                it["error_text"] = it["error_msg"]
        return items

    @staticmethod
    def _matches_view(it: dict, view: str) -> bool:
        if view == "all":
            return True
        vs = it.get("view_status")
        if view == "needs_confirm":
            return it.get("status") == "needs_confirm"
        if view == "todo":
            return vs in ("upgrade", "failed", "lossy", "record_missing")
        if view == "ready":
            return vs == "matched_ready"
        if view == "active":
            return vs == "active"
        if view == "downloaded":
            # lossy 只归 todo：同时命中两个标签会让计数与实际条目数对不上
            return vs in ("downloaded", "existing")
        if view == "skipped":
            return it.get("status") == "skipped" or vs == "skipped"
        if view == "not_found":
            return it.get("status") == "not_found"
        return True

    def _queue_eta(self, batch: dict) -> dict:
        avg = (float(self._interval[0]) + float(self._interval[1])) / 2.0 \
            if self._interval else 2.25
        batch_id = int(batch["id"])
        with db_conn() as conn:
            pending_self = conn.execute(
                "SELECT COUNT(*) FROM import_items WHERE batch_id = ? AND status = 'pending'",
                (batch_id,)).fetchone()[0]
            rows = conn.execute(
                "SELECT b.id, b.name, b.status, "
                "(SELECT COUNT(*) FROM import_items i WHERE i.batch_id = b.id "
                " AND i.status = 'pending') AS n "
                "FROM import_batches b "
                "WHERE b.id < ? AND b.status IN ('pending', 'matching') "
                "ORDER BY b.id", (batch_id,)
            ).fetchall()
        ahead_batches = len(rows)
        ahead_items = sum(int(r["n"] or 0) for r in rows)
        st = batch.get("status")
        eta = int(pending_self * avg) if st in ("pending", "matching") else 0
        return {
            "interval_seconds": round(avg, 2),
            "pending_items": int(pending_self or 0),
            "eta_seconds": eta,
            "ahead_batches": ahead_batches,
            "ahead_items": int(ahead_items),
            "queue_wait_seconds": int(ahead_items * avg) if st == "pending" else 0,
            "ahead_names": [str(r["name"]) for r in rows][:5],
        }

    def list_items_view(self, batch_id: int, view: str = "all", q: str = "",
                        sort: str = "seq", order: str = "",
                        page: int = 1, page_size: int = 50) -> dict:
        """服务端筛选 / 搜索 / 排序 / 分页，返回当前页（默认 50 条）与各标签计数。"""
        batch = store.get_batch(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        view = (view or "all").strip().lower()
        if view not in VIEW_FILTERS:
            view = "all"
        sort = (sort or "seq").strip().lower()
        if sort not in SORT_KEYS:
            sort = "seq"
        order = (order or "").strip().lower()
        if order not in ("asc", "desc"):
            order = "desc" if sort in ("score", "updated") else "asc"
        q = str(q or "").strip()[:100]
        page_size = _safe_int(page_size, 50, lo=1, hi=200)
        page = _safe_int(page, 1, lo=1)

        items = self.enrich_items(batch, store.list_items(batch_id))
        # 各标签计数基于全部条目（不受当前筛选/搜索影响）
        counts = {v: 0 for v in VIEW_FILTERS}
        for it in items:
            for v in VIEW_FILTERS:
                if self._matches_view(it, v):
                    counts[v] += 1
        # 兼容旧统计字段（匹配状态维度）
        status_counts = {k: 0 for k in ("pending", "matched", "needs_confirm",
                                         "not_found", "skipped", "enqueued")}
        for it in items:
            if it["status"] in status_counts:
                status_counts[it["status"]] += 1

        if view != "all":
            items = [it for it in items if self._matches_view(it, view)]
        if q:
            needle = q.lower()
            items = [it for it in items
                     if needle in str(it.get("title") or "").lower()
                     or needle in str(it.get("artist") or "").lower()
                     or needle in str(it.get("album") or "").lower()]
        reverse = order == "desc"
        if sort == "score":
            items.sort(key=lambda x: int(x.get("score") or 0), reverse=reverse)
        elif sort == "title":
            items.sort(key=lambda x: str(x.get("title") or ""), reverse=reverse)
        elif sort == "artist":
            items.sort(key=lambda x: str(x.get("artist") or ""), reverse=reverse)
        elif sort == "updated":
            items.sort(key=lambda x: str(x.get("updated_at") or ""), reverse=reverse)
        elif sort == "status":
            items.sort(key=lambda x: (_STATUS_PRIORITY.get(x.get("view_status"), 99),
                                      int(x.get("seq") or 0)), reverse=reverse)
        else:
            items.sort(key=lambda x: (int(x.get("seq") or 0), int(x["id"])), reverse=reverse)

        total = len(items)
        pages = max(1, (total + page_size - 1) // page_size)
        if page > pages:
            page = pages
        start = (page - 1) * page_size
        page_items = items[start:start + page_size]
        platform = batch.get("platform") or "qq"
        tq = self.target_quality(platform)
        return {
            "batch": batch,
            "view": view,
            "q": q,
            "sort": sort,
            "order": order,
            "page": page,
            "pages": pages,
            "page_size": page_size,
            "total": total,
            "counts": counts,
            "status_counts": status_counts,
            "items": page_items,
            "target_quality": tq,
            "target_quality_label": audio_identity.quality_label(tq),
            "eta": self._queue_eta(batch),
        }

    def list_item_ids(self, batch_id: int, view: str = "all", q: str = "") -> list[int]:
        """返回当前筛选 / 搜索命中全部条目的编号（供「选择当前筛选全部」）。"""
        batch = store.get_batch(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        view = (view or "all").strip().lower()
        if view not in VIEW_FILTERS:
            view = "all"
        q = str(q or "").strip()[:100]
        items = self.enrich_items(batch, store.list_items(batch_id))
        out = []
        for it in items:
            if view != "all" and not self._matches_view(it, view):
                continue
            if q:
                needle = q.lower()
                hay = (str(it.get("title") or "") + "\n" + str(it.get("artist") or "")
                       + "\n" + str(it.get("album") or "")).lower()
                if needle not in hay:
                    continue
            out.append(int(it["id"]))
        return out

    def progress(self, batch_id: int) -> dict:
        """轻量轮询接口：只回批次状态、各状态计数与预计时间。"""
        batch = store.get_batch(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        with db_conn() as conn:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS n FROM import_items WHERE batch_id = ? GROUP BY status",
                (batch_id,)).fetchall()
        counts = {str(r["status"]): int(r["n"]) for r in rows}
        pending = counts.get("pending", 0)
        done = sum(v for k, v in counts.items() if k != "pending")
        total = int(batch.get("total") or 0)
        return {
            "batch_id": batch_id,
            "status": batch.get("status"),
            "error_msg": batch.get("error_msg") or "",
            "total": total,
            "counts": counts,
            "done": done,
            "eta": self._queue_eta(batch),
            "updated_at": batch.get("updated_at") or "",
        }

    # ------------------------------------------------------------------
    # 入队预检、升级确认与批次删除
    # ------------------------------------------------------------------
    @staticmethod
    def target_quality(platform: str) -> str:
        """当前设置下该平台的目标音质档（与下载 worker 读取口径一致）。"""
        return str(models.Setting.get(f"level_{platform}", "")
                   or models.Setting.get("level", "exhigh") or "exhigh").strip().lower()

    @staticmethod
    def _delete_old_pref(delete_old) -> bool:
        if delete_old is None:
            return str(models.Setting.get("delete_old_on_upgrade", "true")).lower() == "true"
        return bool(delete_old)

    def enqueue_preview(self, batch_id: int, item_ids: list[int] | None = None) -> dict:
        """入队预检（只读）：把所选条目分成可直接入队、库中已有、待确认升级、
        进行中、未确认五组，不写库。"""
        batch = store.get_batch(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        groups: dict[str, list] = {
            "ready": [], "existing": [], "upgrade": [], "active": [], "unconfirmed": [],
        }
        items = self._selected_items(batch_id, item_ids)
        for item in items:
            sel = item.get("selected") or {}
            sid = str(sel.get("id") or "")
            if item.get("status") != "matched" or not sid:
                if item.get("status") in ("pending", "needs_confirm", "matched", "not_found"):
                    groups["unconfirmed"].append({
                        "item_id": item["id"], "title": item["title"],
                        "artist": item["artist"], "status": item["status"],
                    })
                continue
            platform = str(sel.get("platform") or batch.get("platform") or "qq")
            tq = self.target_quality(platform)
            entry = {
                "item_id": item["id"], "title": item["title"], "artist": item["artist"],
                "song_id": sid, "platform": platform,
                "song_name": str(sel.get("name") or item["title"] or ""),
                "target_quality": tq,
                "target_label": audio_identity.quality_label(tq),
            }
            existing = models.get_success_song(sid, platform)
            if existing:
                eq = str(existing.quality or "")
                satisfied = (audio_identity.is_lossless(eq)
                             or audio_identity.quality_rank(eq) >= audio_identity.quality_rank(tq))
                if not satisfied and audio_identity.is_lossless(tq):
                    groups["upgrade"].append({**entry,
                        "existing_quality": eq,
                        "existing_label": audio_identity.quality_label(eq),
                        "existing_path": str(existing.file_path or ""),
                        "existing_size": int(existing.file_size or 0),
                    })
                else:
                    groups["existing"].append({**entry,
                        "existing_quality": eq,
                        "existing_label": audio_identity.quality_label(eq),
                        "existing_path": str(existing.file_path or ""),
                        "note": "库中已有同档或更高音质" if satisfied else "库中已有下载记录",
                    })
                continue
            if models.find_active_task(sid, platform):
                groups["active"].append({**entry, "note": "已有进行中任务"})
                continue
            groups["ready"].append(entry)
        batch_platform = batch.get("platform") or "qq"
        tq = self.target_quality(batch_platform)
        return {
            "batch_id": batch_id,
            "target_quality": tq,
            "target_label": audio_identity.quality_label(tq),
            "platform": batch_platform,
            "delete_old_default": self._delete_old_pref(None),
            "counts": {k: len(v) for k, v in groups.items()},
            **groups,
        }

    def enqueue_batch(self, batch_id: int, item_ids: list[int] | None = None,
                      upgrade: str = "later", delete_old=None) -> dict:
        """把已确认条目加入下载队列。

        upgrade 决定「库中已有非无损（如 320K）、本次目标无损」的条目怎么处理：
          later（默认）= 先不入队，保留为待确认升级，由用户逐首/批量再决定；
          replace     = 作为升级任务入队，成功后按校验规则处理旧文件；
          keep        = 保留已有版本，条目标记为已跳过。
        delete_old：升级替换成功后是否删除旧文件，缺省读设置 delete_old_on_upgrade。
        """
        batch = store.get_batch(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        playlist = models.get_playlist(int(batch["playlist_id"])) if batch.get("playlist_id") else None
        pl_name = playlist.name if playlist else f"导入：{batch['name']}"
        wanted = set(int(x) for x in item_ids) if item_ids is not None else None
        upgrade = str(upgrade or "later").lower()
        if upgrade not in ("later", "replace", "keep"):
            upgrade = "later"
        del_old = self._delete_old_pref(delete_old)
        tm = self._get_tm()

        enqueued = 0
        skipped = 0
        upgrade_pending = 0
        for item in store.list_items(batch_id):
            if wanted is not None and int(item["id"]) not in wanted:
                continue
            if item.get("status") != "matched" or not item.get("selected"):
                continue
            sel = item["selected"]
            sid = str(sel.get("id") or "")
            platform = str(sel.get("platform") or batch.get("platform") or "qq")
            if not sid:
                continue
            replace_old = None
            tq = self.target_quality(platform)
            existing = models.get_success_song(sid, platform)
            if existing:
                eq = str(existing.quality or "")
                satisfied = (audio_identity.is_lossless(eq)
                             or audio_identity.quality_rank(eq) >= audio_identity.quality_rank(tq))
                if not satisfied and audio_identity.is_lossless(tq):
                    if upgrade == "replace":
                        replace_old = existing
                    elif upgrade == "keep":
                        skipped += 1
                        store.update_item(item["id"], status="skipped", prev_status="matched",
                                          error_msg=f"保留已有版本（{audio_identity.quality_label(eq)}）")
                        continue
                    else:
                        upgrade_pending += 1
                        store.update_item(
                            item["id"],
                            error_msg=(f"待确认升级：库中已有{audio_identity.quality_label(eq)}，"
                                       f"本次目标{audio_identity.quality_label(tq)}"))
                        continue
                else:
                    skipped += 1
                    store.update_item(item["id"], status="skipped", prev_status="matched",
                                      error_msg=f"已下载过（库中已有{audio_identity.quality_label(eq)}），已跳过")
                    continue
            if models.find_active_task(sid, platform):
                skipped += 1
                store.update_item(item["id"], status="skipped", prev_status="matched",
                                  error_msg="已有进行中任务，已跳过")
                continue
            # 只要是升级替换（upgrade=replace）：无论是否删除旧文件，都写入
            # 旧路径作为升级标记，让下载端强制不降档；是否删旧由 delete_old 控制
            replace_path = ""
            replace_size = 0
            replace_delete_old = 1 if del_old else 0
            if replace_old is not None and str(replace_old.file_path or "").strip():
                replace_path = str(replace_old.file_path)
                replace_size = int(replace_old.file_size or 0)
            task = DownloadTask(
                platform=platform,
                song_id=sid,
                song_name=str(sel.get("name") or item.get("title") or ""),
                artists=str(sel.get("artists") or item.get("artist") or ""),
                playlist_id=batch.get("playlist_id"),
                playlist_name=pl_name,
                status="pending",
                fee=int(sel.get("fee") or 0),
                replace_old_path=replace_path,
                replace_old_size=replace_size,
                replace_delete_old=replace_delete_old,
            )
            new_pk = tm.create_task_and_enqueue(task, sid=sid, platform=platform)
            if new_pk is None:
                # 锁内命中：必须写条目状态（与锁外分支一致），否则条目仍为
                # matched，用户可重复点入队，计数与实际不符
                skipped += 1
                store.update_item(item["id"], status="skipped", prev_status="matched",
                                  error_msg="已有进行中任务，已跳过")
                continue
            store.update_item(item["id"], status="enqueued", task_pk=new_pk,
                              error_msg="", prev_status="")
            enqueued += 1
        store.recount_batch(batch_id)
        return {"enqueued": enqueued, "skipped": skipped, "upgrade_pending": upgrade_pending}

    @staticmethod
    def _song_referenced_elsewhere(song, task_pk: int, path_index=None) -> bool:
        """该成功记录对应的文件是否仍被其他成功记录/其他已完成任务引用。

        同一条歌曲记录可能被多个批次的任务下载过（task 各异、song 相同），
        也可能不同平台记录共用同一文件路径；此时删一个批次不能动文件与记录。

        path_index: 预构建的 ``_build_path_index()`` 结果；传入时不再全表扫
        songs（批量删除只建一次索引）。
        """
        mine = (str(song.id), str(song.platform or ""))
        target = _norm_path(song.file_path)
        with db_conn() as conn:
            if path_index is None:
                rows = conn.execute(
                    "SELECT id, platform, file_path FROM songs "
                    "WHERE status = 'success' AND file_path IS NOT NULL AND file_path != ''"
                ).fetchall()
                for r in rows:
                    if (str(r["id"]), str(r["platform"] or "")) == mine:
                        continue
                    if _norm_path(r["file_path"]) == target:
                        return True
            else:
                for rid, rplatform in path_index.get(target, ()):
                    if (str(rid), str(rplatform or "")) == mine:
                        continue
                    return True
            # 只数现存导入批次仍在引用的已完成任务；下载历史的旧任务行会
            # 长期保留，不能拿来判断「还有别处在用」，否则删过一次批次后
            # 这条文件永远删不掉
            n = conn.execute(
                "SELECT COUNT(*) FROM import_items i "
                "JOIN download_tasks t ON t.pk = i.task_pk "
                "WHERE i.task_pk != ? AND t.status = 'done' "
                "AND t.song_id = ? AND t.platform = ?",
                (int(task_pk), str(song.id), str(song.platform or "")),
            ).fetchone()[0]
        return int(n or 0) > 0

    def delete_batch(self, batch_id: int, delete_files: bool = False) -> dict:
        """删除导入批次；delete_files=True 时同时删除该批次已下载的歌曲文件与记录。"""
        batch = store.get_batch(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        files_deleted = 0
        records_deleted = 0
        files_kept = 0
        path_index = None
        if delete_files:
            path_index = _build_path_index()     # ③ 批量只建一次索引
            raw_out = str(models.Setting.get("output_dir", "downloads") or "downloads")
            root = Path(__file__).resolve().parent.parent
            out_dir = Path(raw_out)
            if not out_dir.is_absolute():
                out_dir = root / raw_out
            try:
                out_dir = out_dir.resolve()
            except OSError:
                pass
            for it in store.list_items(batch_id):
                pk = it.get("task_pk")
                if not pk:
                    continue
                task = models.get_task(int(pk))
                if not task or task.status != "done":
                    continue
                song = models.get_success_song(task.song_id, task.platform or batch.get("platform") or "qq")
                if not song or not song.file_path:
                    continue
                try:
                    fp = Path(song.file_path)
                    fp_res = fp.resolve()
                except (OSError, ValueError):
                    files_kept += 1
                    continue
                # 回收站内的文件不删：隔离待审的文件由用户在音频库页面处理
                if not is_library_path(fp_res, out_dir) or not fp_res.is_file():
                    files_kept += 1
                    continue
                if self._song_referenced_elsewhere(song, int(pk), path_index):
                    # 其他批次/下载记录还指向同一文件：保留文件与记录
                    files_kept += 1
                    continue
                try:
                    fp_res.unlink()
                except OSError:
                    files_kept += 1
                    continue
                files_deleted += 1
                with db_conn(write=True) as conn:
                    models.delete_song(conn, song.id, song.platform)
                    # 级联清理：记录已删，残留的 done 任务行会让历史页仍显示该
                    # 任务，且其他批次的 batch_stats LEFT JOIN songs 会得到
                    # quality=None 被计入 missing
                    stale_pks = [int(r["pk"]) for r in conn.execute(
                        "SELECT pk FROM download_tasks WHERE song_id = ? AND platform = ? "
                        "AND status = 'done'",
                        (str(song.id), str(song.platform or "")),
                    ).fetchall()]
                    for stale_pk in stale_pks:
                        models.delete_task(conn, stale_pk)
                records_deleted += 1
                # 索引同步：这条记录已删，后续条目不得再把它当「其他引用」
                key = _norm_path(song.file_path)
                path_index[key] = [x for x in path_index.get(key, [])
                                   if x != (str(song.id), str(song.platform or ""))]
        store.delete_batch(batch_id)
        return {"files_deleted": files_deleted, "records_deleted": records_deleted,
                "files_kept": files_kept}

    def batch_summary(self, batch_id: int) -> dict:
        """批次下载结果汇总（一次取任务/歌曲索引，避免逐条查库）。"""
        batch = store.get_batch(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        items = store.list_items(batch_id)
        tasks, songs, _active = self._bulk_maps(items)
        out = []
        counts: dict[str, int] = {}
        for it in items:
            sel = it.get("selected") or {}
            platform = str(sel.get("platform") or batch.get("platform") or "qq")
            sid = str(sel.get("id") or "")
            entry = {
                "item_id": it["id"],
                "title": it["title"],
                "artist": it["artist"],
                "album": it["album"],
                "match_status": it["status"],
                "status": "not_enqueued",
                "task_status": "",
                "quality": "",
                "error": it.get("error_msg") or "",
            }
            if it.get("task_pk"):
                task = tasks.get(int(it["task_pk"]))
                if task:
                    entry["task_status"] = task["status"]
                    if task["status"] == "done":
                        song = songs.get((str(task["platform"] or ""), str(task["song_id"] or "")))
                        if song is None:
                            entry["status"] = "record_missing"
                            entry["error"] = ("下载任务已完成，但下载记录已不存在"
                                              "（可能已被清理）")
                        else:
                            q = str(song.get("quality") or "")
                            entry["quality"] = q
                            entry["file_path"] = str(song.get("file_path") or "")
                            entry["status"] = ("lossless" if audio_identity.is_lossless(q)
                                               else "lossy")
                    elif task["status"] == "failed":
                        entry["status"] = "failed"
                        entry["error"] = task.get("error_msg") or ""
                    elif task["status"] == "skipped":
                        entry["status"] = "skipped"
                    else:
                        entry["status"] = "pending"
            counts[entry["status"]] = counts.get(entry["status"], 0) + 1
            out.append(entry)
        return {"batch_id": batch_id, "counts": counts, "items": out}


def _is_relative_to(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False
