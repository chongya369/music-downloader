"""下载分类路径模板（纯函数，无 DB / Flask 依赖）。

模板以 ``/`` 分隔多级目录，支持变量：
``{artist}`` 主歌手、``{artists}`` 全部歌手、``{album}`` 专辑名、
``{title}`` 曲名、``{year}`` 发行年份、``{platform}`` 平台、
``{quality}`` 实际生效音质档、``{playlist}`` 来源歌单名。

保留值 ``__flat__`` 表示平铺：所有歌曲直接落在下载根目录（渲染为空目录段
列表），不建任何子目录。它不含花括号，与变量写法不冲突。

渲染处理顺序为硬约束（不可调换）：
1. 按 ``/`` 拆段；
2. 逐段替换变量得到原始渲染值（此步不做任何清洗）；
3. 对原始渲染值判空 / 判 ``.`` / 判 ``..`` → 命中即丢弃该段
   （必须在 sanitize 之前：``sanitize_filename("")`` 返回 ``"未知"``）；
4. 对存活段逐段 ``sanitize_filename``；
5. 拼接后校验相对路径总长，超过 ``MAX_REL_PATH_LEN`` 回退为单段
   ``{artist}`` 并记 warning；回退结果仍走同一次长度校验。
"""

import logging
import re

from core.downloader import sanitize_filename

logger = logging.getLogger(__name__)

# 模块级固定阈值：不暴露为配置项、不读环境变量、不做动态调整
MAX_SEGMENTS = 6
MAX_TEMPLATE_LEN = 120
MAX_REL_PATH_LEN = 100

# 平铺保留值：不建子目录，所有歌曲落在 output_dir 根下
FLAT = "__flat__"

TEMPLATE_VARS = (
    "artist", "artists", "album", "title",
    "year", "platform", "quality", "playlist",
)
_VALID_VARS = frozenset(TEMPLATE_VARS)

_VAR_RE = re.compile(r"\{([^{}]*)\}")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")


def variables(template: str) -> set[str]:
    """提取模板中引用的变量名集合（未做合法性校验）。"""
    return set(_VAR_RE.findall(str(template or "")))


def validate(template: str) -> str:
    """校验模板合法性。

    Returns:
        错误提示；空串表示合法。
    """
    if not isinstance(template, str):
        return "路径模板必须为字符串"
    tpl = template.strip()
    if not tpl:
        return "路径模板不能为空"
    if tpl == FLAT:
        return ""
    if len(tpl) > MAX_TEMPLATE_LEN:
        return f"路径模板过长（上限 {MAX_TEMPLATE_LEN} 字符）"
    if tpl.startswith("/") or tpl.startswith("\\"):
        return "路径模板不能是绝对路径"
    if _DRIVE_RE.match(tpl):
        return "路径模板不能包含盘符"
    if "\\" in tpl:
        return "路径模板请使用 / 作为目录分隔符，不能包含反斜杠"

    for name in _VAR_RE.findall(tpl):
        if not name:
            return "路径模板变量名不能为空（形如 {artist}）"
        if name not in _VALID_VARS:
            valid = "、".join("{" + v + "}" for v in TEMPLATE_VARS)
            return f"未知模板变量: {{{name}}}（可用变量: {valid}）"
    remainder = _VAR_RE.sub("", tpl)
    if "{" in remainder or "}" in remainder:
        return "路径模板变量格式错误（请使用 {变量名}，避免单独出现花括号）"

    segments = tpl.split("/")
    if len(segments) > MAX_SEGMENTS:
        return f"路径模板最多 {MAX_SEGMENTS} 级目录"
    for seg in segments:
        if not seg.strip():
            return "路径模板不能包含连续分隔符或首尾 /"
        if _DRIVE_RE.match(seg.strip()):
            return "路径模板不能包含盘符"
        literal = _VAR_RE.sub("", seg)
        if ".." in literal or seg.strip() in (".", ".."):
            return "路径模板不能包含 .. 或 . 目录段"
    return ""


def _is_blank(value) -> bool:
    """空值判定：None / 空串 / 纯空白（含其他类型转字符串后判空）。"""
    if value is None:
        return True
    return not str(value).strip()


def _fallback_artist(ctx: dict) -> list[str]:
    """回退为单段 ``{artist}`` 的 sanitize 结果（仍走同一次长度校验）。"""
    artist = sanitize_filename(str(ctx.get("artist") or ""))
    if len(artist) > MAX_REL_PATH_LEN:
        # 常规不可达（sanitize_filename 默认 max_len=80）；防御未来阈值调整
        logger.warning("回退歌手目录仍超长（%d > %d），按长度上限截断: %s",
                       len(artist), MAX_REL_PATH_LEN, artist)
        artist = artist[:MAX_REL_PATH_LEN].rstrip() or "未知"
    return [artist]


def render(template: str, ctx: dict | None = None) -> list[str]:
    """渲染路径模板为相对目录段列表（不含 output_dir 与文件名）。

    Args:
        template: 路径模板串（展 `/` 分隔多级）
        ctx: 变量字典；``artist`` 必须由调用方保证非空（回退目标）

    Returns:
        相对目录段列表；平铺保留值返回空列表；全部段被丢弃或渲染后
        总长超限时回退为 ``[sanitize_filename(ctx["artist"])]``。
    """
    ctx = ctx or {}
    tpl = str(template or "").strip()
    if tpl == FLAT:
        return []
    err = validate(tpl)
    if err:
        logger.warning("路径模板非法（%s），回退为 {artist}: %r", err, template)
        return _fallback_artist(ctx)

    segments: list[str] = []
    for raw_seg in tpl.split("/"):
        names = _VAR_RE.findall(raw_seg)
        # 段内任一所引用变量为空（空串 / None / 纯空白）→ 丢弃整段
        if any(_is_blank(ctx.get(name)) for name in names):
            continue
        raw_value = _VAR_RE.sub(
            lambda m: str(ctx.get(m.group(1)) if ctx.get(m.group(1)) is not None else ""),
            raw_seg,
        ).strip()
        # 判空 / 判 "." / 判 ".." 必须在 sanitize 之前
        if not raw_value or raw_value in (".", ".."):
            continue
        seg = sanitize_filename(raw_value)
        if not seg or seg in (".", ".."):
            continue
        segments.append(seg)

    if not segments:
        return _fallback_artist(ctx)

    rel_path = "/".join(segments)
    if len(rel_path) > MAX_REL_PATH_LEN:
        logger.warning(
            "路径模板渲染结果过长（%d > %d 字符），回退为 {artist}: template=%r rendered=%s",
            len(rel_path), MAX_REL_PATH_LEN, template, rel_path,
        )
        return _fallback_artist(ctx)
    return segments
