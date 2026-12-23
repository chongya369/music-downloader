"""下载文件名模板（纯函数，无 DB / Flask 依赖）。

模板为空表示沿用旧规则（``歌手 - 歌名 [专辑].ext``，由 ``build_filename``
生成），存量行为逐字节不变；非空时按模板生成文件名，``filename_include_album``
不再生效。

可用变量：``{artist}`` 主歌手、``{artists}`` 全部歌手、``{title}`` 曲名、
``{album}`` 专辑名、``{year}`` 发行年份、``{platform}`` 平台键。

渲染规则：
1. 空值变量不留下残渣：所在括号组（``[]``/``()``/``（）``/``【】``）整体丢弃，
   连续分隔符收敛为一个，首尾多余分隔符去掉；
2. 结果整体交 ``sanitize_filename`` 处理非法字符、Windows 保留名与 80 字符截断；
3. 扩展名由调用方传入、自动追加，模板中不写扩展名；
4. 模板为空或非法时返回空串，调用方回退旧规则（``build_filename``）。
"""

import logging
import re

from core.downloader import sanitize_filename

logger = logging.getLogger(__name__)

MAX_TEMPLATE_LEN = 120

FILENAME_VARS = ("artist", "artists", "title", "album", "year", "platform")
_VALID_VARS = frozenset(FILENAME_VARS)

_VAR_RE = re.compile(r"\{([^{}]*)\}")
_DRIVE_RE = re.compile(r"^[A-Za-z]:")

# 括号组：内部不含同型括号，且含变量时按变量是否为空决定去留
_BRACKET_PAIRS = (("[", "]"), ("(", ")"), ("（", "）"), ("【", "】"))
# 分隔符集合（含中英文标点与常见连接符）
_SEP_CLASS = r"\-–—_|·,，、"
_SEP_RUN_RE = re.compile(rf"(\s*)([{_SEP_CLASS}])(?:\s*[{_SEP_CLASS}])+(\s*)")
_SEP_EDGE_RE = rf"^[\s{_SEP_CLASS}]+|[\s{_SEP_CLASS}]+$"
_EMPTY_BRACKET_RE = re.compile(r"[\[\(（【]\s*[\]\)）】]")


def variables(template: str) -> set[str]:
    """提取模板中引用的变量名集合（未做合法性校验）。"""
    return set(_VAR_RE.findall(str(template or "")))


def distinctiveness_hint(template: str) -> str:
    """模板区分度提示（**不阻塞保存**，只作告警）。

    只含 ``{title}`` 一个变量时，配合 ``sanitize_filename`` 的 80 字符截断，
    前 80 字符相同的长标题会生成同名文件 → 触发 conflict，或（同曲判定成立时）
    静默 adopt。返回空串表示区分度足够。
    """
    tpl = str(template or "").strip()
    if not tpl:
        return ""
    names = set(_VAR_RE.findall(tpl))
    if not names:
        return ""
    if len(names) >= 2 or (names & {"artists", "artist"}):
        return ""
    return ("文件名模板区分度偏低：建议至少使用 2 个变量或包含 {artists}/{artist}，"
            "否则长标题被截断后可能生成同名文件")


def validate(template: str) -> str:
    """校验模板合法性。

    空模板合法（表示沿用旧命名规则）。

    Returns:
        错误提示；空串表示合法。
    """
    if not isinstance(template, str):
        return "文件名模板必须为字符串"
    tpl = template.strip()
    if not tpl:
        return ""
    if len(tpl) > MAX_TEMPLATE_LEN:
        return f"文件名模板过长（上限 {MAX_TEMPLATE_LEN} 字符）"
    if "/" in tpl or "\\" in tpl:
        return "文件名模板不能包含 / 或 \\（文件名不能分目录）"
    if _DRIVE_RE.match(tpl):
        return "文件名模板不能包含盘符"
    if tpl.startswith("."):
        return "文件名模板不能以 . 开头"

    for name in _VAR_RE.findall(tpl):
        if not name:
            return "文件名模板变量名不能为空（形如 {title}）"
        if name not in _VALID_VARS:
            valid = "、".join("{" + v + "}" for v in FILENAME_VARS)
            return f"未知文件名模板变量: {{{name}}}（可用变量: {valid}）"
    remainder = _VAR_RE.sub("", tpl)
    if "{" in remainder or "}" in remainder:
        return "文件名模板变量格式错误（请使用 {变量名}，避免单独出现花括号）"

    names = set(_VAR_RE.findall(tpl))
    if not names:
        return "文件名模板至少需包含一个变量（如 {title}）"
    if not (names & {"title", "artists", "artist"}):
        return "文件名模板需包含 {title}、{artists} 或 {artist} 之一，否则不同歌曲会重名"
    # 区分度只告警不拒绝：存量 {title} 单变量模板仍可用，避免保存设置时被 400 拦下
    hint = distinctiveness_hint(tpl)
    if hint:
        logger.warning("文件名模板 %r：%s", tpl, hint)
    return ""


def _is_blank(value) -> bool:
    if value is None:
        return True
    return not str(value).strip()


def _strip_blank_brackets(tpl: str, ctx: dict) -> str:
    """括号组内含空变量时整组丢弃（如专辑为空时的 ``[{album}]``）。"""
    for left, right in _BRACKET_PAIRS:
        pattern = re.compile(
            re.escape(left) + r"([^" + re.escape(left) + re.escape(right) + r"]*)" + re.escape(right)
        )

        def _repl(m, _ctx=ctx):
            inner = m.group(1)
            names = _VAR_RE.findall(inner)
            if names and any(_is_blank(_ctx.get(n)) for n in names):
                return ""
            return m.group(0)

        tpl = pattern.sub(_repl, tpl)
    return tpl


def _clean(text: str) -> str:
    """收掉空值留下的多余分隔符与空括号，压缩空白。"""
    s = re.sub(r"\s+", " ", text).strip()
    s = _EMPTY_BRACKET_RE.sub("", s)
    # 连续分隔符收敛为一个，保留原有两侧空格形态（" -  - " → " - "）
    s = _SEP_RUN_RE.sub(
        lambda m: (m.group(1) or "") + m.group(2) + (m.group(3) or ""), s
    )
    s = re.sub(r"\s+", " ", s).strip()
    s = re.sub(_SEP_EDGE_RE, "", s)
    return s.strip()


def render_base(template: str, ctx: dict | None = None) -> str:
    """按模板渲染不含扩展名的文件名主干；模板为空/非法/渲染为空时返回空串。"""
    tpl = str(template or "").strip()
    if not tpl:
        return ""
    err = validate(tpl)
    if err:
        logger.warning("文件名模板非法（%s），回退旧命名规则: %r", err, template)
        return ""
    ctx = ctx or {}
    work = _strip_blank_brackets(tpl, ctx)
    work = _VAR_RE.sub(
        lambda m: "" if ctx.get(m.group(1)) is None else str(ctx.get(m.group(1))),
        work,
    )
    work = _clean(work)
    if not work:
        return ""
    cleaned = sanitize_filename(work)
    if cleaned != work:
        # 非法字符替换或 80 字符截断都会改变结果：截断后可能与其他歌曲重名
        logger.warning("文件名模板渲染结果被清洗/截断: %r -> %r", work, cleaned)
    return cleaned


def render(template: str, ctx: dict | None = None, ext: str = "") -> str:
    """按模板渲染完整文件名（含扩展名）；模板为空/非法/渲染为空时返回空串。"""
    base = render_base(template, ctx)
    if not base:
        return ""
    e = str(ext or "").strip().lstrip(".").lower()
    return f"{base}.{e}" if e else base
