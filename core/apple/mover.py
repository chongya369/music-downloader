"""Apple 缓存文件 → Deen 规则目录搬运。

语义：移动不复制（同卷 os.replace 原子改名，跨卷 shutil.move 先拷后删）；
落地前校验源文件大小与 AMDL 声明的 file_size 一致；目标已存在时按
overwrite_existing 语义处理（默认不覆盖、任务记 skipped 并立即删除缓存）。
"""

import errno
import logging
import os
import re
import shutil
from pathlib import Path
from typing import NamedTuple

from core.downloader import Downloader, build_filename, sanitize_filename
from core.path_template import render as render_path_template
from core.filename_template import render as render_filename_template

logger = logging.getLogger(__name__)

# 主歌手拆分符：, / & / / / 、
_ARTIST_SPLIT_RE = re.compile(r"\s*&\s*|,\s*|/|、")


class MoveError(Exception):
    """搬运/校验未完成（映射为 apple.move_failed）。"""


class MoveOutcome(NamedTuple):
    """path: 目标文件路径；produced: 本次是否真正搬运了文件（False=跳过既有文件）；
    skipped_existing: 目标已存在且 overwrite=False（缓存已删除）。"""
    path: Path
    produced: bool
    skipped_existing: bool = False


def split_primary_artist(artists: str) -> str:
    """从艺人串取第一个主歌手并清洗；空则「群星」。"""
    text = str(artists or "").strip()
    if not text:
        return "群星"
    first = _ARTIST_SPLIT_RE.split(text)[0].strip()
    cleaned = sanitize_filename(first) if first else ""
    return cleaned or "群星"


def move_to_deen(cache_path: str | Path, output_dir: str | Path, *,
                 title: str, artists: str, album: str = "",
                 ext: str | None = None, file_size: int | None = None,
                 include_album: bool = True, overwrite: bool = False,
                 path_template: str = "{artist}",
                 playlist_name: str = "",
                 filename_template: str = "") -> MoveOutcome:
    """将缓存文件按 Deen 规则搬到 output_dir/<分类路径模板>/<歌手> - 歌名 [专辑].ext。

    path_template / playlist_name 为新增带默认值形参：默认 {artist} 与旧行为等价，
    playlist_name 提供 {playlist} 变量的值（Apple 侧由调用方传入 task.playlist_name）。
    抛出 MoveError（中文原因）表示搬运未完成；缓存文件在可恢复场景下保留。
    """
    src = Path(cache_path)
    if not str(cache_path or "").strip():
        raise MoveError("缺少缓存文件路径")
    try:
        if not src.is_file():
            raise MoveError(f"缓存文件不存在: {src.name}")
        src_size = src.stat().st_size
    except OSError as e:
        raise MoveError(f"读取缓存文件属性未完成: {e}") from e

    if file_size is not None and int(file_size) > 0 and src_size != int(file_size):
        raise MoveError(f"文件大小不符（期望 {int(file_size)}，实际 {src_size}）")

    use_ext = (ext or src.suffix or "").lstrip(".")
    if not use_ext:
        raise MoveError("无法确定文件扩展名")

    artist_text = str(artists or "").strip()
    title_text = str(title or "").strip()
    if not title_text:
        raise MoveError("曲名为空，无法生成目标文件名")
    primary = split_primary_artist(artist_text)
    # 文件名模板非空时按模板生成（空/非法时回退旧规则）；Apple 无 {year} 数据，留空
    filename = render_filename_template(filename_template, {
        "artist": primary,
        "artists": artist_text,
        "title": title_text,
        "album": album or "",
        "year": "",
        "platform": "apple",
    }, use_ext) or build_filename(artist_text, title_text, use_ext,
                                  album if include_album else "")
    # Apple 侧变量：{artist}/{artists}/{album}/{title}/{playlist} 有值；
    # {year} 无来源、{quality} 语义与三平台音质档不可比，对应段按空值丢弃
    sub_dir = "/".join(render_path_template(path_template, {
        "artist": primary,
        "artists": artist_text,
        "album": album or "",
        "title": title_text,
        "platform": "apple",
        "playlist": playlist_name or "",
    }))

    try:
        downloader = Downloader(output_dir=Path(output_dir), overwrite=bool(overwrite))
        target = downloader.target_path(sub_dir=sub_dir, filename=filename)
    except OSError as e:
        raise MoveError(f"目标目录不可写: {e}") from e

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise MoveError(f"目标目录不可写: {e}") from e

    if target.exists():
        if not overwrite:
            # 目标已存在且不覆盖：不碰用户文件，按跳过处理并立即删除缓存
            try:
                src.unlink()
            except OSError as e:
                logger.warning("跳过既有文件后删除缓存未完成: %s (%s)", src, e)
            return MoveOutcome(target, False, True)
        # overwrite=True：继续走原子替换

    try:
        os.replace(str(src), str(target))
    except OSError as e:
        if getattr(e, "errno", None) != errno.EXDEV:
            # 同卷替换失败（占用/权限/非法名）：保留缓存，报 move_failed
            raise MoveError(f"移动文件未完成: {e.strerror or e}") from e
        try:
            shutil.move(str(src), str(target))
        except OSError as e2:
            raise MoveError(f"跨卷搬运未完成: {e2}") from e2

    try:
        dest_size = target.stat().st_size
    except OSError as e:
        raise MoveError(f"目标文件校验未完成: {e}") from e
    if dest_size != src_size:
        raise MoveError(f"搬运后大小不符（期望 {src_size}，实际 {dest_size}）")

    return MoveOutcome(target, True, False)
