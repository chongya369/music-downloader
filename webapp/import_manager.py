"""导入歌单后台匹配与入队管理。

- 单守护线程串行处理待匹配批次，每首搜索前随机间隔（默认 1.5~3 秒）；
- 单首连续失败按 30 秒 / 2 分钟 / 5 分钟退避，连续 3 次失败自动暂停整批并写明原因；
- 匹配结果逐条落库，NAS 重启或手动暂停后可从断点续跑（只处理 status=pending 的条目）；
- 入队沿用现有 download_tasks + TaskManager._enqueue，去重规则与歌单同步一致。
"""

import json
import logging
import random
import threading
import time
from pathlib import Path

import import_store as store
import models
from core import audio_identity, import_list
from models import DownloadTask, db_conn

logger = logging.getLogger(__name__)

SEARCH_PLATFORMS = ("netease", "qq", "kugou")
_SEARCH_INTERVAL = (1.5, 3.0)
_BACKOFF = (30.0, 120.0, 300.0)
_MAX_ATTEMPTS = 3


def detect_link_platform(link: str) -> str | None:
    s = str(link or "").lower()
    if "music.163" in s or "163cn.tv" in s or "163.com" in s:
        return "netease"
    if "y.qq.com" in s or "qq.com" in s:
        return "qq"
    if "kugou.com" in s:
        return "kugou"
    return None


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

    # ------------------------------------------------------------------
    # 批次生命周期
    # ------------------------------------------------------------------
    def create_batch(self, name: str, source_type: str, source_ref: str,
                     platform: str, rows: list[dict]) -> int:
        if platform not in SEARCH_PLATFORMS:
            raise ValueError(f"不支持的下载平台: {platform}")
        if not rows:
            raise ValueError("清单为空，没有可导入的歌曲")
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
        return not b or b.get("status") == "paused"

    def _process_batch(self, batch_id: int) -> None:
        batch = store.get_batch(batch_id)
        if not batch or batch.get("status") not in ("pending", "matching"):
            return
        store.update_batch(batch_id, status="matching", error_msg="")
        platform = batch.get("platform") or "qq"
        for item in store.list_items(batch_id):
            if item.get("status") != "pending":
                continue
            if self._is_paused(batch_id):
                return
            keyword = import_list.build_search_keyword(item)
            if not keyword:
                store.update_item(item["id"], status="not_found", reason="清单缺少歌名")
                store.recount_batch(batch_id)
                continue
            result = None
            last_err = ""
            for attempt in range(_MAX_ATTEMPTS):
                if self._is_paused(batch_id):
                    return
                self._sleep(random.uniform(*self._interval))
                try:
                    candidates = self._search(platform, keyword)
                    result = import_list.match_row(item, candidates)
                    break
                except Exception as e:  # 网络/上游异常：退避重试，连续失败暂停整批
                    last_err = str(e)
                    logger.warning("导入搜索失败 [%s] %s（第 %d 次）: %s",
                                   platform, keyword, attempt + 1, e)
                    if attempt < _MAX_ATTEMPTS - 1:
                        delay = self._backoff[min(attempt, len(self._backoff) - 1)]
                        self._sleep(delay)
            if result is None:
                store.update_batch(
                    batch_id, status="paused",
                    error_msg=f"搜索连续失败 {_MAX_ATTEMPTS} 次，已自动暂停：{last_err}",
                )
                return
            store.update_item(
                item["id"],
                status=result["status"],
                score=int(result["score"]),
                reason=str(result["reason"] or "")[:500],
                candidates_json=json.dumps(result["candidates"], ensure_ascii=False),
                selected_json=json.dumps(result["selected"], ensure_ascii=False)
                if result["selected"] else "",
            )
            store.recount_batch(batch_id)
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
        client = self._get_tm()._get_client_default(platform)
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
        client = self._get_tm()._get_client_default(src)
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
        if platform not in SEARCH_PLATFORMS:
            raise ValueError(f"不支持的平台: {platform}")
        item = store.get_item(item_id)
        if not item:
            raise ValueError("条目不存在")
        keyword = import_list.build_search_keyword(item)
        if not keyword:
            raise ValueError("该条目缺少歌名，无法搜索")
        candidates = self._search(platform, keyword)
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
        )
        store.recount_batch(int(item["batch_id"]))
        return store.get_item(item_id)

    def select_item(self, item_id: int, index: int | None = None,
                    skip: bool = False) -> dict:
        item = store.get_item(item_id)
        if not item:
            raise ValueError("条目不存在")
        if skip:
            store.update_item(item_id, status="skipped", selected_json="",
                              reason="人工跳过", error_msg="")
        else:
            entry = next((c for c in item["candidates"] if int(c.get("index", -1)) == int(index)), None)
            if entry is None:
                raise ValueError("候选不存在，请刷新后重试")
            store.update_item(
                item_id,
                status="matched",
                score=int(entry.get("score") or 0),
                reason="人工确认：" + ("；".join(entry.get("reasons") or []) or "已选择候选"),
                selected_json=json.dumps(entry.get("candidate") or {}, ensure_ascii=False),
                error_msg="",
            )
        store.recount_batch(int(item["batch_id"]))
        return store.get_item(item_id)

    # ------------------------------------------------------------------
    # 入队与结果汇总
    # ------------------------------------------------------------------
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
        wanted = set(int(x) for x in item_ids) if item_ids is not None else None
        groups: dict[str, list] = {
            "ready": [], "existing": [], "upgrade": [], "active": [], "unconfirmed": [],
        }
        for item in store.list_items(batch_id):
            if wanted is not None and int(item["id"]) not in wanted:
                continue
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
        return {
            "batch_id": batch_id,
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
        from task_manager import _enqueue_lock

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
                        store.update_item(item["id"], status="skipped",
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
                    store.update_item(item["id"], status="skipped",
                                      error_msg=f"已下载过（库中已有{audio_identity.quality_label(eq)}），已跳过")
                    continue
            if models.find_active_task(sid, platform):
                skipped += 1
                store.update_item(item["id"], status="skipped", error_msg="已有进行中任务，已跳过")
                continue
            replace_path = ""
            replace_size = 0
            if replace_old is not None and del_old:
                replace_path = str(replace_old.file_path or "")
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
            )
            with _enqueue_lock:
                with db_conn(write=True) as conn:
                    if models.find_active_task(sid, platform, conn=conn):
                        skipped += 1
                        continue
                    new_pk = models.insert_task(conn, task)
                tm._enqueue(new_pk)
            store.update_item(item["id"], status="enqueued", task_pk=new_pk, error_msg="")
            enqueued += 1
        store.recount_batch(batch_id)
        return {"enqueued": enqueued, "skipped": skipped, "upgrade_pending": upgrade_pending}

    def delete_batch(self, batch_id: int, delete_files: bool = False) -> dict:
        """删除导入批次；delete_files=True 时同时删除该批次已下载的歌曲文件与记录。"""
        batch = store.get_batch(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        files_deleted = 0
        records_deleted = 0
        files_kept = 0
        if delete_files:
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
                if not fp_res.is_relative_to(out_dir) or not fp.is_file():
                    files_kept += 1
                    continue
                try:
                    fp.unlink()
                except OSError:
                    files_kept += 1
                    continue
                files_deleted += 1
                with db_conn(write=True) as conn:
                    models.delete_song(conn, song.id, song.platform)
                records_deleted += 1
        store.delete_batch(batch_id)
        return {"files_deleted": files_deleted, "records_deleted": records_deleted,
                "files_kept": files_kept}

    def batch_summary(self, batch_id: int) -> dict:
        batch = store.get_batch(batch_id)
        if not batch:
            raise ValueError("批次不存在")
        items = store.list_items(batch_id)
        out = []
        counts: dict[str, int] = {}
        for it in items:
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
                task = models.get_task(int(it["task_pk"]))
                if task:
                    entry["task_status"] = task.status
                    if task.status == "done":
                        song = models.get_success_song(task.song_id, task.platform)
                        q = (song.quality if song else "") or ""
                        entry["quality"] = q
                        entry["status"] = "lossless" if q in import_list.LOSSLESS_QUALITIES else "lossy"
                    elif task.status == "failed":
                        entry["status"] = "failed"
                        entry["error"] = task.error_msg or ""
                    elif task.status == "skipped":
                        entry["status"] = "skipped"
                    else:
                        entry["status"] = "pending"
            counts[entry["status"]] = counts.get(entry["status"], 0) + 1
            out.append(entry)
        return {"batch_id": batch_id, "counts": counts, "items": out}
