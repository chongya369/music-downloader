"""历史下载文件整理：读取设置与下载记录、生成预览、执行改名/移动。"""

import logging
import os
import shutil
from pathlib import Path

import models
from core.history_organize import build_plan, is_within
from core.paths import is_library_path
from models import Setting, db_conn

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent.parent


def _output_dir() -> Path:
    raw = str(Setting.get("output_dir", "downloads") or "downloads")
    p = Path(raw)
    if not p.is_absolute():
        p = _ROOT / raw
    return p.resolve()


def _load_records() -> list[dict]:
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM songs WHERE status = 'success' "
            "AND file_path IS NOT NULL AND file_path != '' "
            "ORDER BY file_path, id"
        ).fetchall()
    return [dict(r) for r in rows]


def _active_song_keys() -> set[tuple[str, str]]:
    """在途/排队中的 (song_id, platform) 集合。

    一次查询建集合，避免 build_plan 逐条调用 find_active_task 造成 N+1 查询。
    """
    statuses = tuple(models.ACTIVE_TASK_STATUSES)
    if not statuses:
        return set()
    marks = ", ".join("?" * len(statuses))
    with db_conn() as conn:
        rows = conn.execute(
            f"SELECT song_id, platform FROM download_tasks WHERE status IN ({marks})",
            statuses,
        ).fetchall()
    return {(str(r["song_id"] or ""), str(r["platform"] or "")) for r in rows}


def _plan(rename: bool, move: bool) -> dict:
    path_template = str(Setting.get("path_template", "{artist}") or "{artist}")
    filename_template = str(Setting.get("filename_template", "") or "")
    include_album = str(Setting.get("filename_include_album", "true")).lower() != "false"
    records = _load_records()
    active = _active_song_keys()
    return build_plan(
        records, _output_dir(),
        path_template=path_template,
        filename_template=filename_template,
        include_album=include_album,
        rename=rename,
        move=move,
        active_check=lambda rec: (
            str(rec.get("id") or ""), str(rec.get("platform") or "")) in active,
    )


def preview(rename: bool = True, move: bool = True) -> dict:
    """只算不动：返回逐条旧路径→新路径、结果分类与提示。"""
    return _plan(rename, move)


def apply(rename: bool, move: bool, keys: list[str],
          include_unverified: bool = False) -> dict:
    """按预览结果逐条执行：先改磁盘再更新数据库，失败即停。"""
    plan = _plan(rename, move)
    base = _output_dir()
    selected = set(str(k) for k in (keys or []))
    results: list[dict] = []
    for item in plan["items"]:
        if item["key"] not in selected:
            continue
        if item["result"] == "ok":
            pass
        elif item["result"] == "size_unverified" and include_unverified:
            pass
        else:
            results.append({"key": item["key"], "status": "skipped",
                            "msg": f"{item['label']}，未执行"})
            continue
        try:
            _execute(item, base)
            results.append({"key": item["key"], "status": "done", "msg": "已整理"})
        except Exception as e:
            # 失败不中断整批：继续处理其余已选项，否则前端只看到 done/failed
            # 计数，会误以为全部处理完
            logger.exception("整理历史文件失败: %s", item.get("old_path"))
            results.append({"key": item["key"], "status": "failed", "msg": str(e)})
    return {
        "results": results,
        "done": sum(1 for r in results if r["status"] == "done"),
        "failed": sum(1 for r in results if r["status"] == "failed"),
    }


def _execute(item: dict, base: Path) -> None:
    old = Path(item["old_path"])
    new = Path(item["new_path"])
    if not is_library_path(old, base) or not is_library_path(new, base):
        # 回收站内的文件同样拒绝执行：不得把隔离待审文件搬回库目录
        raise RuntimeError("路径超出下载目录或位于回收站，已拒绝")
    if str(old) == str(new):
        raise RuntimeError("目标路径与原路径相同")
    if not old.is_file():
        raise RuntimeError("源文件不存在")
    if item.get("disk_size") is not None and old.stat().st_size != int(item["disk_size"]):
        raise RuntimeError("源文件大小已变化，已停止")
    norm_old = os.path.normcase(os.path.abspath(str(old)))
    norm_new = os.path.normcase(os.path.abspath(str(new)))
    case_only = norm_old == norm_new
    if (not case_only) and new.exists():
        raise RuntimeError("目标文件已存在，拒绝覆盖")
    new.parent.mkdir(parents=True, exist_ok=True)
    if case_only:
        tmp = old.with_name(old.name + ".organize-tmp")
        if tmp.exists():
            raise RuntimeError("临时文件已存在，已停止")
        os.replace(str(old), str(tmp))
        os.replace(str(tmp), str(new))
    elif old.parent == new.parent:
        os.replace(str(old), str(new))
    else:
        shutil.move(str(old), str(new))
    try:
        with db_conn(write=True) as conn:
            for sid, platform in item.get("song_ids") or []:
                conn.execute(
                    "UPDATE songs SET file_path = ? WHERE id = ? AND platform = ?",
                    (str(new), str(sid), str(platform)),
                )
    except Exception:
        # 数据库更新失败：尽量把文件移回原位，避免记录与磁盘不一致
        try:
            if case_only:
                os.replace(str(new), str(old))
            else:
                shutil.move(str(new), str(old))
        except Exception:
            logger.exception("数据库更新失败后回滚文件失败: %s -> %s", new, old)
        raise
    logger.info("整理历史文件: %s -> %s", old, new)
