"""音频库管理：扫描、回收站隔离、合并与永久删除。

所有改动文件的操作都限定在下载目录（output_dir）之内的音频文件；
移走默认进回收站 ``<output_dir>/_recycle/<时间戳>/<原相对路径>``，可恢复或清空。
数据库里指向被移动/删除文件的 songs 记录同步更新：隔离时改指向新位置，
合并时改指向保留文件，永久删除时删掉记录（否则该歌会被去重挡住无法重下）。
"""

from __future__ import annotations

import logging
import os
import shutil
import threading
import time
from pathlib import Path

import models
from core import audio_identity as ai
from core import audio_library
from core.paths import is_library_path
from models import Setting, db_conn

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent.parent
RECYCLE_DIRNAME = audio_library.RECYCLE_DIRNAME


def output_dir() -> Path:
    raw = str(Setting.get("output_dir", "downloads") or "downloads")
    p = Path(raw)
    if not p.is_absolute():
        p = _ROOT / raw
    return p.resolve()


def recycle_dir() -> Path:
    return output_dir() / RECYCLE_DIRNAME


def _norm(path) -> str:
    """统一比较键：绝对路径 + 平台大小写归一。"""
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return os.path.normcase(str(path))


def _is_within(path: Path, base: Path) -> bool:
    try:
        path.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError):
        return False


def _song_index() -> dict[str, list[dict]]:
    """成功记录按文件路径归一的索引：norm_path -> [song 行]"""
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id, platform, name, artists, quality, file_path, file_size, status "
            "FROM songs WHERE status = 'success' AND file_path IS NOT NULL AND file_path != ''"
        ).fetchall()
    idx: dict[str, list[dict]] = {}
    for r in rows:
        d = dict(r)
        idx.setdefault(_norm(d["file_path"]), []).append(d)
    return idx


def _update_song_path(conn, old_path: str, new_path: str, new_size: int | None = None,
                      index: dict | None = None) -> int:
    """把指向 old_path 的成功记录改指向 new_path（按归一化路径匹配）。

    index: 预构建的 ``_song_index()`` 结果；批量操作只建一次，避免逐文件全表扫
    （O(N×M)）。传入时同步更新索引，保证同一批内后续匹配仍然正确。
    """
    target = _norm(old_path)
    if index is not None:
        rows = list(index.get(target, []))
    else:
        rows = [r for r in conn.execute(
            "SELECT id, platform, file_path, file_size FROM songs "
            "WHERE status = 'success' AND file_path IS NOT NULL AND file_path != ''"
        ).fetchall() if _norm(r["file_path"]) == target]
    n = 0
    for r in rows:
        if new_size is None:
            conn.execute("UPDATE songs SET file_path = ? WHERE id = ? AND platform = ?",
                         (str(new_path), r["id"], r["platform"]))
        else:
            conn.execute("UPDATE songs SET file_path = ?, file_size = ? WHERE id = ? AND platform = ?",
                         (str(new_path), int(new_size), r["id"], r["platform"]))
        n += 1
    if index is not None and n:
        # 索引同步：这些记录已改指向新路径
        new_key = _norm(new_path)
        for r in rows:
            r["file_path"] = str(new_path)
            if new_size is not None:
                r["file_size"] = int(new_size)
        index.pop(target, None)
        index.setdefault(new_key, []).extend(rows)
    return n


def _delete_song_rows(conn, paths: list[str]) -> int:
    wanted = {_norm(p) for p in paths}
    rows = conn.execute(
        "SELECT id, platform, file_path FROM songs "
        "WHERE status = 'success' AND file_path IS NOT NULL AND file_path != ''"
    ).fetchall()
    n = 0
    for r in rows:
        if _norm(r["file_path"]) in wanted:
            conn.execute("DELETE FROM songs WHERE id = ? AND platform = ?",
                         (r["id"], r["platform"]))
            n += 1
    return n


# ----------------------------------------------------------------------
# 扫描
# ----------------------------------------------------------------------
# ----------------------------------------------------------------------
# 后台扫描（0.11.3）：大库下同步 os.walk + 全量 mutagen + SHA-1 会阻塞
# Flask 工作线程，改为后台任务 + 状态轮询；scan() 保留供直接调用。
# ----------------------------------------------------------------------
_scan_lock = threading.Lock()
_scan_state: dict = {
    "status": "idle",        # idle / running / done / error
    "started_at": 0.0,
    "finished_at": 0.0,
    "error": "",
    "result": None,
}


def _run_scan() -> None:
    try:
        result = scan()
    except Exception as e:      # noqa: BLE001 — 扫描失败一律落到状态里
        logger.exception("音频库扫描失败: %s", e)
        with _scan_lock:
            _scan_state.update(status="error", error=str(e), finished_at=time.time())
        return
    with _scan_lock:
        _scan_state.update(status="done", result=result, error="",
                           finished_at=time.time())


def start_scan() -> dict:
    """启动后台扫描并立即返回状态（不阻塞请求线程）；已有扫描在跑时复用。"""
    with _scan_lock:
        if _scan_state["status"] == "running":
            return {k: v for k, v in _scan_state.items() if k != "result"}
        _scan_state.update(status="running", started_at=time.time(),
                           finished_at=0.0, error="", result=None)
    threading.Thread(target=_run_scan, name="library-scan", daemon=True).start()
    with _scan_lock:
        return {k: v for k, v in _scan_state.items() if k != "result"}


def scan_status() -> dict:
    """当前扫描状态；完成时带 result。"""
    with _scan_lock:
        return dict(_scan_state)


def scan() -> dict:
    root = output_dir()
    result = audio_library.scan_directory(root)
    idx = _song_index()
    for kind in ("exact_groups", "version_groups"):
        for g in result.get(kind, []):
            for f in g["files"]:
                recs = idx.get(_norm(f["path"]), [])
                f["in_db"] = bool(recs)
                f["song_names"] = [
                    f"{r.get('name') or ''} - {r.get('artists') or ''}".strip(" -")
                    for r in recs
                ][:3]
    result["recycle_dir"] = str(recycle_dir())
    return result


# ----------------------------------------------------------------------
# 校验与移动
# ----------------------------------------------------------------------
def _validate_files(paths) -> tuple[list[Path], list[dict]]:
    root = output_dir()
    rec = recycle_dir()
    ok: list[Path] = []
    bad: list[dict] = []
    for raw in paths or []:
        try:
            p = Path(str(raw)).resolve()
        except (OSError, ValueError):
            bad.append({"path": str(raw), "error": "路径无效"})
            continue
        if not _is_within(p, root) or _is_within(p, rec):
            bad.append({"path": str(p), "error": "不在下载目录内或位于回收站，已跳过"})
            continue
        if p.suffix.lower() not in ai.AUDIO_EXTS:
            bad.append({"path": str(p), "error": "不是可识别的音频文件，已跳过"})
            continue
        if not p.is_file():
            bad.append({"path": str(p), "error": "文件不存在或不是普通文件"})
            continue
        ok.append(p)
    return ok, bad


def _new_recycle_dir() -> Path:
    base = recycle_dir()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    d = base / stamp
    i = 1
    while d.exists():
        i += 1
        d = base / f"{stamp}-{i}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _move_to_recycle(p: Path, stamp_dir: Path | None = None) -> Path:
    """把文件移入回收站；stamp_dir 由调用方传入时复用同一个时间戳目录。

    一次隔离 N 个文件必须共用一个时间戳目录（与文档写的
    ``<output_dir>/_recycle/<时间戳>/<原相对路径>`` 语义一致），
    否则会生成 N 个目录。
    """
    root = output_dir()
    if stamp_dir is None:
        stamp_dir = _new_recycle_dir()
    rel = p.resolve().relative_to(root.resolve())
    dest = stamp_dir / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(p), str(dest))
    return dest


def quarantine(paths, keeper: str | None = None) -> dict:
    """把所选文件移入回收站。

    keeper 存在时（合并/保留一份）：数据库中指向被移走文件的记录改指向 keeper，
    文件大小同步为 keeper 的实际大小；否则记录改指向回收站中的新位置。
    """
    files, failed = _validate_files(paths)
    keep_path = None
    keep_size = None
    if keeper:
        # 保留文件复用 _validate_files 的全部守卫（在下载目录内、不在回收站、
        # 是可识别音频、确实存在），避免把记录指向回收站里的文件
        k_ok, k_bad = _validate_files([keeper])
        if not k_ok:
            reason = k_bad[0]["error"] if k_bad else "保留文件无效"
            return {"moved": [], "records_updated": 0,
                    "failed": failed + [{"path": str(keeper),
                                         "error": f"保留文件无效（{reason}），未执行"}]}
        keep_path = k_ok[0]
        keep_size = keep_path.stat().st_size
    moved = []
    records_updated = 0
    stamp_dir = None          # 懒建：没有任何文件成功移动时不留空目录
    index = _song_index() if files else None   # ③ 批量只建一次索引
    for p in files:
        if keep_path is not None and _norm(p) == _norm(keep_path):
            failed.append({"path": str(p), "error": "是保留文件本身，未移动"})
            continue
        try:
            if stamp_dir is None:
                stamp_dir = _new_recycle_dir()
            dest = _move_to_recycle(p, stamp_dir)
        except OSError as e:
            failed.append({"path": str(p), "error": f"移动失败：{e}"})
            continue
        moved.append({"from": str(p), "to": str(dest)})
        with db_conn(write=True) as conn:
            if keep_path is not None:
                records_updated += _update_song_path(conn, str(p), str(keep_path),
                                                     keep_size, index=index)
            else:
                records_updated += _update_song_path(conn, str(p), str(dest),
                                                     dest.stat().st_size if dest.exists() else None,
                                                     index=index)
    if keep_path is not None and moved:
        # 指向保留文件的记录音质/大小可能与实际文件不符（例如来自 mp3 记录），
        # 这里只改路径与大小，不动音质字段，避免猜测覆盖用户可见的历史信息
        pass
    logger.info("音频库隔离：移动 %d 个文件，更新记录 %d 条", len(moved), records_updated)
    return {"moved": moved, "failed": failed, "records_updated": records_updated}


def delete_permanent(paths) -> dict:
    """永久删除所选文件，并删除指向它们的成功记录。"""
    files, failed = _validate_files(paths)
    deleted = []
    for p in files:
        try:
            p.unlink()
        except OSError as e:
            failed.append({"path": str(p), "error": f"删除失败：{e}"})
            continue
        deleted.append(str(p))
    records_deleted = 0
    if deleted:
        with db_conn(write=True) as conn:
            records_deleted = _delete_song_rows(conn, deleted)
    logger.info("音频库永久删除：%d 个文件，删除记录 %d 条", len(deleted), records_deleted)
    return {"deleted": deleted, "failed": failed, "records_deleted": records_deleted}


# ----------------------------------------------------------------------
# 回收站
# ----------------------------------------------------------------------
def list_trash() -> dict:
    base = recycle_dir()
    items = []
    if base.exists():
        for dirpath, _dirs, filenames in os.walk(base):
            for fn in filenames:
                p = Path(dirpath) / fn
                rel = p.relative_to(base).as_posix()
                # rel 形如 <时间戳>/<原相对路径>
                parts = rel.split("/", 1)
                original_rel = parts[1] if len(parts) > 1 else parts[0]
                try:
                    st = p.stat()
                except OSError:
                    continue
                items.append({
                    "path": str(p),
                    "rel": rel,
                    "original_rel": original_rel,
                    "size": st.st_size,
                    "mtime": st.st_mtime,
                    "restored_to": str(output_dir() / original_rel),
                })
    items.sort(key=lambda x: (-x["mtime"], x["rel"]))
    return {"items": items, "total": len(items),
            "total_bytes": sum(i["size"] for i in items), "recycle_dir": str(base)}


def restore(paths) -> dict:
    """把回收站中的文件移回原相对路径（原位置已有同名文件时跳过，不覆盖）。"""
    base = recycle_dir()
    root = output_dir()
    restored = []
    failed = []
    index = None
    for raw in paths or []:
        try:
            p = Path(str(raw)).resolve()
        except (OSError, ValueError):
            failed.append({"path": str(raw), "error": "路径无效"})
            continue
        if not _is_within(p, base) or not p.is_file():
            failed.append({"path": str(p), "error": "不在回收站内或文件不存在"})
            continue
        rel = p.relative_to(base.resolve()).as_posix()
        parts = rel.split("/", 1)
        original_rel = parts[1] if len(parts) > 1 else parts[0]
        dest = (root / original_rel).resolve()
        if not _is_within(dest, root):
            failed.append({"path": str(p), "error": "还原路径超出下载目录，已拒绝"})
            continue
        if dest.exists():
            failed.append({"path": str(p), "error": f"原位置已有同名文件：{dest}"})
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(dest))
        except OSError as e:
            failed.append({"path": str(p), "error": f"还原失败：{e}"})
            continue
        restored.append({"from": str(p), "to": str(dest)})
        if index is None:
            index = _song_index()      # ③ 批量只建一次索引
        with db_conn(write=True) as conn:
            _update_song_path(conn, str(p), str(dest), dest.stat().st_size, index=index)
    return {"restored": restored, "failed": failed}


def empty_trash() -> dict:
    """清空回收站（永久删除其中的全部文件），同时删除指向回收站文件的记录。"""
    base = recycle_dir()
    if not base.exists():
        return {"deleted": 0, "freed_bytes": 0}
    deleted = 0
    freed = 0
    removed_paths = []
    for dirpath, _dirs, filenames in os.walk(base):
        for fn in filenames:
            p = Path(dirpath) / fn
            try:
                freed += p.stat().st_size
                p.unlink()
                deleted += 1
                removed_paths.append(str(p))
            except OSError:
                pass
    # 清理空目录
    for dirpath, dirs, files in os.walk(base, topdown=False):
        if not files and not dirs:
            try:
                os.rmdir(dirpath)
            except OSError:
                pass
    records_deleted = 0
    if removed_paths:
        with db_conn(write=True) as conn:
            records_deleted = _delete_song_rows(conn, removed_paths)
    return {"deleted": deleted, "freed_bytes": freed, "records_deleted": records_deleted}


# ----------------------------------------------------------------------
# 全库音质体检：列出非无损记录，批量升级为无损（复用升级替换与旧文件清理）
# ----------------------------------------------------------------------
def _target_quality(platform: str) -> str:
    """当前设置下该平台的目标音质档（与下载 worker 口径一致）。"""
    return str(Setting.get(f"level_{platform}", "")
               or Setting.get("level", "exhigh") or "exhigh").strip().lower()


def quality_report() -> dict:
    """扫描 songs 表全部成功记录，列出非无损/音质未知的可升级清单。"""
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id, platform, name, artists, quality, file_path, file_size, downloaded_at "
            "FROM songs WHERE status = 'success' ORDER BY platform, name"
        ).fetchall()
    root = output_dir()
    lossy: list[dict] = []
    by_platform: dict[str, dict] = {}
    platforms = ("netease", "qq", "kugou", "apple")
    total = lossless_n = 0
    for r in rows:
        d = dict(r)
        platform = str(d.get("platform") or "netease")
        q = str(d.get("quality") or "")
        ok = bool(q) and ai.is_lossless(q)
        total += 1
        # 不用 setdefault：默认值实参每次都会求值，_target_quality 每次开新 DB 连接
        st = by_platform.get(platform)
        if st is None:
            st = {"total": 0, "lossless": 0, "lossy": 0,
                  "target_quality": _target_quality(platform)}
            by_platform[platform] = st
        st["total"] += 1
        if ok:
            lossless_n += 1
            st["lossless"] += 1
            continue
        st["lossy"] += 1
        fp = str(d.get("file_path") or "")
        exists = False
        if fp:
            try:
                # 回收站内的文件不算「存在」：隔离待审的文件不应出现在可升级清单
                exists = Path(fp).is_file() and is_library_path(Path(fp), root)
            except OSError:
                exists = False
        tq = st["target_quality"]
        block_reason = ""
        if platform == "apple":
            # Apple Music 记录走独立的 Apple 下载通道，普通下载队列不处理
            # platform='apple' 任务，在此入队只会永久停在排队中
            block_reason = "Apple Music 记录不支持在此升级，请到 Apple 音乐页面重新下载"
        elif not ai.is_lossless(tq):
            block_reason = (f"该平台当前目标音质为 {ai.quality_label(tq)}，不是无损档；"
                            "请先在设置里改选无损")
        lossy.append({
            "id": str(d["id"]),
            "platform": platform,
            "name": str(d.get("name") or ""),
            "artists": str(d.get("artists") or ""),
            "quality": q,
            "quality_label": ai.quality_label(q) if q else "未知",
            "file_path": fp,
            "file_size": int(d.get("file_size") or 0),
            "downloaded_at": str(d.get("downloaded_at") or ""),
            "file_exists": exists,
            "can_upgrade": not block_reason,
            "block_reason": block_reason,
        })
    for p in platforms:
        if p not in by_platform:
            by_platform[p] = {"total": 0, "lossless": 0, "lossy": 0,
                              "target_quality": _target_quality(p)}
    return {
        "summary": {
            "total": total,
            "lossless": lossless_n,
            "lossy": len(lossy),
            "by_platform": by_platform,
        },
        "items": lossy,
    }


def upgrade_songs(items: list[dict], tm, delete_old=None) -> dict:
    """把所选非无损歌曲按当前目标音质重新入队下载（升级替换）。

    - 目标音质不是无损档的平台直接拒绝并说明（避免把 320K 再下一遍）；
    - 已有进行中任务跳过；已选中重复条目去重；
    - delete_old 为真且旧记录路径在下载目录内时，把旧路径/大小写入任务，
      成功后由任务管理器按校验规则删除旧文件（失败或大小不符则保留并提示）。
    """
    if not isinstance(items, list) or not items:
        raise ValueError("未选择要升级的歌曲")
    if len(items) > 500:
        raise ValueError("一次最多升级 500 首，请分批处理")
    if delete_old is None:
        del_old = str(Setting.get("delete_old_on_upgrade", "true")).lower() == "true"
    else:
        del_old = bool(delete_old)
    root = output_dir()
    seen: set[tuple[str, str]] = set()
    enqueued = 0
    skipped: list[dict] = []
    for raw in items:
        if not isinstance(raw, dict):
            continue
        sid = str(raw.get("id") or "").strip()
        platform = str(raw.get("platform") or "").strip() or "netease"
        key = (platform, sid)
        if not sid or key in seen:
            continue
        seen.add(key)
        song = models.get_success_song(sid, platform)
        if not song:
            skipped.append({"id": sid, "platform": platform, "reason": "下载记录不存在"})
            continue
        if ai.is_lossless(song.quality):
            skipped.append({"id": sid, "platform": platform, "reason": "已是无损，无需升级"})
            continue
        if platform == "apple":
            skipped.append({
                "id": sid, "platform": platform,
                "reason": "Apple Music 记录不支持在此升级，请到 Apple 音乐页面重新下载",
            })
            continue
        if platform not in ("netease", "qq", "kugou"):
            skipped.append({"id": sid, "platform": platform,
                            "reason": "不支持的平台，无法升级"})
            continue
        tq = _target_quality(platform)
        if not ai.is_lossless(tq):
            skipped.append({
                "id": sid, "platform": platform,
                "reason": f"该平台当前目标音质为 {ai.quality_label(tq)}，不是无损档；请先在设置里改选无损",
            })
            continue
        # 只要已有记录带路径就写入升级标记（replace_old_path 非空 = 升级任务，
        # 强制不降档，拿不到无损就失败）；是否删除旧文件由 replace_delete_old
        # 单独控制，避免「保留旧文件」时降档重下被当成成功
        replace_path = str(song.file_path or "")
        replace_size = int(song.file_size or 0) if replace_path else 0
        task = models.DownloadTask(
            platform=platform,
            song_id=sid,
            song_name=str(song.name or ""),
            artists=str(song.artists or ""),
            playlist_id=None,
            playlist_name="音质体检：升级无损",
            status="pending",
            fee=0,
            replace_old_path=replace_path,
            replace_old_size=replace_size,
            replace_delete_old=1 if del_old else 0,
        )
        pk = tm.create_task_and_enqueue(task, sid=sid, platform=platform)
        if pk is None:
            skipped.append({"id": sid, "platform": platform, "reason": "已有进行中任务"})
            continue
        enqueued += 1
    logger.info("音质体检升级：入队 %d 首，跳过 %d 首（删除旧文件=%s）",
                enqueued, len(skipped), del_old)
    return {"enqueued": enqueued, "skipped": skipped, "delete_old": del_old}
