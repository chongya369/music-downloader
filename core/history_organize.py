"""历史下载文件整理：判定与目标路径计算（纯函数，无 DB / Flask 依赖）。

原则：只处理 ``songs`` 表里下载成功且带 ``file_path`` 的记录，不扫描磁盘——
用户手动拷入的文件天然不在表里，永远不会被处理。

每条记录（同一路径的多条记录合并为一组）依次通过：
1. 旧路径与目标路径都在 ``output_dir`` 之内；
2. 旧文件存在；
3. 磁盘大小与记录 ``file_size`` 一致；记录为 0 标「未校验大小」（默认不勾选，
   需人工显式勾选才执行）；大小不符标「记录与文件不一致」；
4. 相关歌曲没有进行中 / 排队中的任务；
5. 目标路径不存在（只差大小写视为可改名，绝不覆盖已有文件）；
6. 同一路径的多条记录算出的目标不一致时标「记录冲突」不处理。
"""

import os
import re
from pathlib import Path

from core.downloader import build_filename, sanitize_filename
from core.filename_template import render as render_filename_template
from core.path_template import render as render_path_template
from core.paths import is_library_path

RESULT_LABELS = {
    "ok": "可整理",
    "size_unverified": "未校验大小",
    "target_exists": "目标已存在",
    "missing": "文件缺失",
    "size_mismatch": "记录与文件不一致",
    "unchanged": "名字未变",
    "conflict": "记录冲突",
    "outside_output": "超出下载目录",
    "active_task": "有进行中任务",
}

_ARTIST_SPLIT_RE = re.compile(r"[/、]")


def is_within(path, base) -> bool:
    """路径是否位于 base 目录内（含 base 本身），大小写按平台归一。"""
    try:
        p = os.path.normcase(os.path.abspath(str(path)))
        b = os.path.normcase(os.path.abspath(str(base)))
        return os.path.commonpath([p, b]) == b
    except (ValueError, OSError):
        return False


def _primary_artist(artists: str) -> str:
    text = str(artists or "").strip()
    first = _ARTIST_SPLIT_RE.split(text)[0].strip() if text else ""
    return sanitize_filename(first) if first else "群星"


def compute_target(rec: dict, base, *, path_template: str, filename_template: str,
                   include_album: bool, rename: bool, move: bool) -> Path:
    """按当前设置计算某条记录的目标路径。

    历史记录没有年份字段：``{year}`` 一律按空值处理（目录段跳过、文件名中收掉）。
    """
    old = Path(str(rec.get("file_path") or ""))
    ext = old.suffix.lstrip(".") or "mp3"
    artists = str(rec.get("artists") or "")
    title = str(rec.get("name") or "")
    album = str(rec.get("album") or "")
    platform = str(rec.get("platform") or "")
    primary = _primary_artist(artists)

    if rename:
        fname = render_filename_template(filename_template, {
            "artist": primary,
            "artists": artists,
            "title": title,
            "album": album,
            "year": "",
            "platform": platform,
        }, ext) or build_filename(artists, title, ext, album if include_album else "")
    else:
        fname = old.name

    if move:
        segments = render_path_template(path_template, {
            "artist": primary,
            "artists": artists,
            "album": album,
            "title": title,
            "year": "",
            "platform": platform,
            "quality": str(rec.get("quality") or ""),
            "playlist": str(rec.get("source_name") or ""),
        })
        new_dir = Path(base).joinpath(*segments)
    else:
        new_dir = old.parent
    return new_dir / fname


def build_plan(records: list[dict], base, *, path_template: str,
               filename_template: str, include_album: bool,
               rename: bool, move: bool,
               fs_exists=None, fs_size=None, active_check=None) -> dict:
    """生成整理计划（只读，不产生任何磁盘写入）。

    Args:
        records: songs 表记录（dict，含 id/platform/name/artists/album/quality/
                 file_path/file_size/source_name/status）
        base: 下载根目录（Path / str）
        fs_exists / fs_size: 文件系统检查回调，默认 os.path.isfile / stat 大小
        active_check: 回调 rec -> bool，是否存在进行中任务

    Returns:
        {"items": [...], "summary": {结果码: 数量}, "warnings": [...]}
    """
    base = Path(base)
    fs_exists = fs_exists or (lambda p: os.path.isfile(str(p)))
    fs_size = fs_size or (lambda p: os.path.getsize(str(p)))
    active_check = active_check or (lambda rec: False)

    groups: dict[str, list[dict]] = {}
    for rec in records:
        fp = str(rec.get("file_path") or "").strip()
        if not fp:
            continue
        key = os.path.normcase(os.path.abspath(fp))
        groups.setdefault(key, []).append(rec)

    items: list[dict] = []
    summary: dict[str, int] = {}
    for _key, recs in groups.items():
        first = recs[0]
        old_path = Path(str(first.get("file_path")))
        targets = []
        for rec in recs:
            targets.append(compute_target(
                rec, base, path_template=path_template,
                filename_template=filename_template, include_album=include_album,
                rename=rename, move=move,
            ))
        norm_targets = {os.path.normcase(os.path.abspath(str(t))) for t in targets}
        target = targets[0]
        recorded_sizes = [int(r.get("file_size") or 0) for r in recs]
        title = str(first.get("name") or "")
        artist = str(first.get("artists") or "")

        result = "ok"
        detail = ""
        disk_size = None
        if len(norm_targets) > 1:
            result, detail = "conflict", "同一文件的几条下载记录算出的目标不一致"
        elif (not is_library_path(old_path, base)
              or not is_library_path(target, base)):
            # 回收站子树同样标 outside_output：隔离待审的文件不得被搬回库目录
            result, detail = "outside_output", "路径不在下载目录内（或位于回收站）"
        elif not fs_exists(old_path):
            result, detail = "missing", "记录指向的文件不存在"
        else:
            try:
                disk_size = int(fs_size(old_path))
            except OSError as e:
                result, detail = "missing", f"无法读取文件：{e}"
            if result == "ok":
                if any(s > 0 and s != disk_size for s in recorded_sizes):
                    result, detail = "size_mismatch", "磁盘文件大小与下载记录不一致"
                elif all(s == 0 for s in recorded_sizes):
                    result, detail = "size_unverified", "历史记录未保存文件大小，无法校验是否被改动"
        if result == "ok" and any(active_check(r) for r in recs):
            result, detail = "active_task", "该歌曲有进行中或排队中的下载任务"
        if result == "ok":
            same = str(target) == str(old_path)
            case_only = (not same) and os.path.normcase(os.path.abspath(str(target))) == \
                os.path.normcase(os.path.abspath(str(old_path)))
            if same:
                result, detail = "unchanged", "按当前设置无需改动"
            elif (not case_only) and fs_exists(target):
                result, detail = "target_exists", "目标文件已存在，不覆盖"

        summary[result] = summary.get(result, 0) + 1
        items.append({
            "key": str(old_path),
            "song_ids": [[str(r.get("id")), str(r.get("platform") or "")] for r in recs],
            "old_path": str(old_path),
            "new_path": str(target),
            "result": result,
            "label": RESULT_LABELS.get(result, result),
            "detail": detail,
            "disk_size": disk_size,
            "recorded_size": recorded_sizes[0] if recorded_sizes else 0,
            "title": title,
            "artist": artist,
            "album": str(first.get("album") or ""),
            "needs_confirm": result == "size_unverified",
        })

    warnings = []
    for label, tpl in (("分类路径模板", path_template), ("文件名模板", filename_template)):
        if "{year}" in str(tpl or ""):
            warnings.append(f"{label}含 {{year}}：历史下载记录未保存年份，整理时按空值处理（对应段跳过）")
    return {"items": items, "summary": summary, "warnings": warnings}
