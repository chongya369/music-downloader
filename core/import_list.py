"""导入歌单/清单解析与匹配打分（纯函数，无 DB / Flask / 网络依赖）。

支持三种清单格式：
- CSV：表头 ``歌名,歌手,专辑,时长(秒)``（兼容常见别名与无表头按列序）；
- M3U / M3U8：``#EXTINF:时长,歌手 - 歌名`` + 可选 ``#EXTALB:专辑``，路径行忽略；
- TXT：一行一首，制表符或逗号分隔 歌名、歌手、专辑、时长。

匹配打分（满分 100）：
- 歌名完全一致 +60 / 去掉版本括号后一致 +50 / 包含 +25；
- 歌手有交集 +30 / 包含 +15；
- 专辑一致 +10 / 包含 +5；
- 版本标记（Live/伴奏/Remix 等括号内容）不一致扣分（一方为空 −15，双方不同 −20）。

分档：最高分 ≥80 且与第二名分差 >5 → ``matched``；最高分 ≥50 → ``needs_confirm``；
否则 ``not_found``。绝不默认取第一条。
"""

import csv
import re
import unicodedata
from io import StringIO

MAX_CANDIDATES = 5

_HEADER_ALIASES = {
    "title": {"歌名", "歌曲", "曲名", "标题", "歌曲名", "title", "name", "song"},
    "artist": {"歌手", "艺术家", "演唱者", "歌手名", "artist", "artists", "singer"},
    "album": {"专辑", "专辑名", "album"},
    "duration": {"时长", "时长(秒)", "时长（秒）", "秒", "duration", "duration(s)", "time"},
}
_POSITIONAL = ("title", "artist", "album", "duration")

_BRACKET_RE = re.compile(r"[\(（\[【]([^\)）\]】]*)[\)）\]】]")

# 版本标记白名单：只有命中关键词且长度受限的括号内容才算「版本标记」。
# 说明性括号（如「电视剧《XX》主题曲」）保留在主干里——否则同曲的两种写法
# 会被判成不同版本，下载频繁报「同名文件冲突」，音频库也不把它们归为一组。
_VERSION_KEYWORDS = (
    "live", "remix", "伴奏", "instrumental", "inst", "demo", "acoustic",
    "cover", "remaster", "feat", "ft.", "edit", "mix", "version", "现场",
    "翻唱", "原版", "剧场", "ost", "theme", "explicit", "clean", "radio",
    "extended", "unplugged", "piano", "karaoke", "tv size", "solo",
)
_VERSION_MAX_LEN = 24


def _is_version_tag(inner: str) -> bool:
    text = str(inner or "").strip()
    if not text or len(text) > _VERSION_MAX_LEN:
        return False
    low = text.lower()
    return any(k in low for k in _VERSION_KEYWORDS)
_ARTIST_SPLIT_RE = re.compile(r"\s*(?:/|&|、|;|；|,|，|\bfeat\.?\b|\bft\.?\b)\s*", re.IGNORECASE)
_PUNCT_RE = re.compile(r"[\s\-–—_·.,，。'\"!?！？]")


# ======================================================================
# 解码与格式识别
# ======================================================================

def decode_bytes(data: bytes | str) -> str:
    """文件字节转文本：UTF-8（带不带 BOM）→ GB18030 → UTF-8 替换兜底。"""
    if isinstance(data, str):
        return data
    raw = bytes(data or b"")
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def detect_format(filename: str, text: str = "") -> str:
    """按扩展名优先、内容兜底识别格式，返回 csv / m3u8 / txt。"""
    name = str(filename or "").lower()
    if name.endswith(".csv"):
        return "csv"
    if name.endswith(".m3u") or name.endswith(".m3u8"):
        return "m3u8"
    if name.endswith(".txt"):
        return "txt"
    head = "\n".join(str(text or "").splitlines()[:5]).lstrip("\ufeff").strip()
    if head.upper().startswith("#EXTM3U") or "#EXTINF" in head.upper():
        return "m3u8"
    first = next((ln for ln in str(text or "").splitlines() if ln.strip()), "")
    if "," in first and _looks_like_header(first):
        return "csv"
    return "txt"


def _to_int(value, default: int = 0) -> int:
    if value is None:
        return default
    if isinstance(value, (int, float)):
        return max(0, int(value))
    if isinstance(value, str) and value.strip().startswith("-"):
        return default
    m = re.search(r"\d+", str(value))
    return int(m.group(0)) if m else default


def _clean_row(title: str, artist: str, album: str, duration) -> dict:
    return {
        "title": str(title or "").strip(),
        "artist": str(artist or "").strip(),
        "album": str(album or "").strip(),
        "duration": _to_int(duration, 0),
    }


# ======================================================================
# 各格式解析
# ======================================================================

def _norm_header(cell: str) -> str:
    s = unicodedata.normalize("NFKC", str(cell or "")).strip().lower()
    return re.sub(r"\s+", "", s)


def _header_mapping(cells: list[str]) -> dict:
    mapping = {}
    for idx, cell in enumerate(cells):
        key = _norm_header(cell)
        for field, aliases in _HEADER_ALIASES.items():
            if key in {_norm_header(a) for a in aliases}:
                mapping.setdefault(field, idx)
    return mapping


def _looks_like_header(line: str) -> bool:
    cells = re.split(r"[,\t;]", line)
    return len(_header_mapping(cells)) >= 2


def _cell(cells, mapping, field: str) -> str:
    """按表头映射取单元格（提到循环外，避免每行重建一次闭包）。"""
    idx = mapping.get(field)
    if idx is None or idx >= len(cells):
        return ""
    return cells[idx]


def parse_csv(text: str) -> list[dict]:
    """解析 CSV：自动识别逗号/制表符/分号分隔与有无表头，空行与缺歌名行跳过。"""
    content = str(text or "").lstrip("\ufeff")
    lines = content.splitlines()
    first = next((ln for ln in lines if ln.strip()), "")
    if "\t" in first and "," not in first:
        delim = "\t"
    elif ";" in first and "," not in first:
        delim = ";"
    else:
        delim = ","
    rows: list[dict] = []
    reader = csv.reader(StringIO(content), delimiter=delim)
    mapping: dict | None = None
    header_checked = False
    for cells in reader:
        if not cells or not any(str(c).strip() for c in cells):
            continue
        if not header_checked:
            header_checked = True
            mapping = _header_mapping(cells)
            if len(mapping) >= 2 and "title" in mapping:
                continue
            mapping = {field: idx for idx, field in enumerate(_POSITIONAL)}
        row = _clean_row(_cell(cells, mapping, "title"), _cell(cells, mapping, "artist"),
                         _cell(cells, mapping, "album"), _cell(cells, mapping, "duration"))
        if row["title"]:
            rows.append(row)
    return rows


def parse_m3u(text: str) -> list[dict]:
    """解析 M3U/M3U8：只取 #EXTINF 与 #EXTALB，路径行仅用于触发落行。"""
    rows: list[dict] = []
    pending: dict | None = None
    album = ""
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        upper = line.upper()
        if upper.startswith("#EXTINF:"):
            if pending:
                rows.append(pending)
                pending = None
                album = ""
            payload = line[len("#EXTINF:"):]
            head, _, rest = payload.partition(",")
            rest = rest.strip()
            artist, title = "", rest
            if " - " in rest:
                artist, title = rest.split(" - ", 1)
            pending = _clean_row(title, artist, album, head)
            album = ""
        elif upper.startswith("#EXTALB:"):
            album = line[len("#EXTALB:"):].strip()
            # #EXTALB 既可写在 #EXTINF 之前，也可写在 #EXTINF 与路径行之间
            if pending is not None and not pending.get("album"):
                pending["album"] = album
        elif line.startswith("#"):
            continue
        else:
            if pending:
                rows.append(pending)
                pending = None
            album = ""
    if pending:
        rows.append(pending)
    return [r for r in rows if r["title"]]


def parse_txt(text: str) -> list[dict]:
    """解析 TXT：一行一首，制表符或逗号分隔；# 开头为注释。"""
    rows: list[dict] = []
    for raw in str(text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "\t" in line:
            parts = line.split("\t")
        else:
            parts = line.split(",")
        parts = [p.strip() for p in parts]
        row = _clean_row(
            parts[0] if len(parts) > 0 else "",
            parts[1] if len(parts) > 1 else "",
            parts[2] if len(parts) > 2 else "",
            parts[3] if len(parts) > 3 else 0,
        )
        if row["title"]:
            rows.append(row)
    return rows


def parse_file(filename: str, data: bytes | str) -> list[dict]:
    """按文件名与内容解析清单，返回去重后的行列表（同歌名+歌手只保留首条）。"""
    text = decode_bytes(data)
    fmt = detect_format(filename, text)
    if fmt == "csv":
        rows = parse_csv(text)
    elif fmt == "m3u8":
        rows = parse_m3u(text)
    else:
        rows = parse_txt(text)
    return dedupe_rows(rows)


def parse_text(text: str, fmt: str = "auto") -> list[dict]:
    """解析直接粘贴的文本（auto 时按内容嗅探）。"""
    text = str(text or "")
    if fmt == "csv":
        rows = parse_csv(text)
    elif fmt in ("m3u8", "m3u"):
        rows = parse_m3u(text)
    elif fmt == "txt":
        rows = parse_txt(text)
    else:
        detected = detect_format("", text)
        rows = parse_csv(text) if detected == "csv" else (
            parse_m3u(text) if detected == "m3u8" else parse_txt(text)
        )
    return dedupe_rows(rows)


def dedupe_rows(rows: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for r in rows:
        key = (_norm_header(r.get("title", "")), _norm_header(r.get("artist", "")))
        if key in seen:
            continue
        seen.add(key)
        out.append(r)
    return out


# ======================================================================
# 规范化与打分
# ======================================================================

def normalize_text(value) -> str:
    s = unicodedata.normalize("NFKC", str(value or "")).lower()
    return re.sub(r"\s+", " ", s).strip()


def _core(value) -> str:
    return _PUNCT_RE.sub("", normalize_text(value))


def core_text(value) -> str:
    """公开入口：文本主干归一（跨模块调用请用本函数，_core 为内部实现）。"""
    return _core(value)


def split_version(name: str) -> tuple[str, frozenset[str]]:
    """拆出歌名主干与括号内版本标记（live / 伴奏 / remix 等）。

    只把命中版本白名单且长度受限的括号内容当版本标记；说明性括号原样保留在
    主干里（见 _VERSION_KEYWORDS 注释）。
    """
    tags: list[str] = []

    def _take(m):
        inner = normalize_text(m.group(1))
        if inner and _is_version_tag(inner):
            tags.append(inner)
            return " "
        return m.group(0)

    base = _BRACKET_RE.sub(_take, str(name or ""))
    return _core(base), frozenset(tags)


def artist_tokens(value) -> set[str]:
    text = normalize_text(value)
    if not text:
        return set()
    return {t.strip() for t in _ARTIST_SPLIT_RE.split(text) if t.strip()}


def build_search_keyword(row: dict) -> str:
    title = str(row.get("title") or "").strip()
    artist = str(row.get("artist") or "").strip()
    return f"{title} {artist}".strip() if artist else title


def score_candidate(row: dict, cand: dict) -> tuple[int, list[str]]:
    """单候选打分，返回 (0-100 分, 得分/扣分说明列表)。"""
    score = 0
    reasons: list[str] = []

    row_base, row_tags = split_version(row.get("title"))
    cand_base, cand_tags = split_version(cand.get("name"))
    row_full = _core(row.get("title"))
    cand_full = _core(cand.get("name"))

    title_score = 0
    if row_full and row_full == cand_full:
        title_score = 60
        reasons.append("歌名完全一致 +60")
    elif row_base and row_base == cand_base:
        title_score = 50
        reasons.append("歌名一致（版本标记不同）+50")
    elif row_base and cand_base and (row_base in cand_base or cand_base in row_base):
        title_score = 25
        reasons.append("歌名包含 +25")
    score += title_score

    if row_tags != cand_tags:
        penalty = 15 if (not row_tags or not cand_tags) else 20
        score -= penalty
        reasons.append(f"版本标记不一致 -{penalty}")

    row_arts = artist_tokens(row.get("artist"))
    cand_arts = artist_tokens(cand.get("artists"))
    if row_arts and cand_arts:
        if row_arts & cand_arts:
            score += 30
            reasons.append("歌手一致 +30")
        elif any(a in c or c in a for a in row_arts for c in cand_arts):
            score += 15
            reasons.append("歌手包含 +15")

    row_album = _core(row.get("album"))
    cand_album = _core(cand.get("album"))
    if row_album and cand_album:
        if row_album == cand_album:
            score += 10
            reasons.append("专辑一致 +10")
        elif row_album in cand_album or cand_album in row_album:
            score += 5
            reasons.append("专辑包含 +5")

    score = max(0, min(100, score))
    if not title_score:
        # 歌名完全对不上时，仅靠歌手/专辑不足以进入待确认
        score = min(score, 40)
        reasons.append("歌名未匹配，最高 40 分")
    return score, reasons


def match_row(row: dict, candidates: list[dict]) -> dict:
    """对一行清单在候选列表上打分分档。

    Returns:
        {"status": matched/needs_confirm/not_found, "score": int,
         "candidates": [{index, candidate, score, reasons}], "selected": dict|None,
         "reason": str}
    """
    scored = []
    for idx, cand in enumerate(candidates or []):
        if not isinstance(cand, dict):
            continue
        score, reasons = score_candidate(row, cand)
        scored.append({
            "index": len(scored),
            "candidate": dict(cand),
            "score": score,
            "reasons": reasons,
        })
    scored.sort(key=lambda x: (-x["score"], x["index"]))
    top = scored[:MAX_CANDIDATES]
    if not top or top[0]["score"] < 50:
        best_score = top[0]["score"] if top else 0
        return {
            "status": "not_found",
            "score": best_score,
            "candidates": top,
            "selected": None,
            "reason": "未找到匹配度 50% 以上的候选" if top else "搜索无结果",
        }
    best = top[0]["score"]
    close = len(top) > 1 and (best - top[1]["score"]) <= 5
    if best >= 80 and not close:
        status = "matched"
    else:
        status = "needs_confirm"
    reason = "；".join(top[0]["reasons"]) or "已匹配"
    if close:
        reason += "；存在分数接近的候选，请人工确认"
    return {
        "status": status,
        "score": best,
        "candidates": top,
        "selected": top[0]["candidate"],
        "reason": reason,
    }


# ======================================================================
# 模板与 AI 填写说明（界面下载与复制）
# ======================================================================

TEMPLATE_CSV = (
    "歌名,歌手,专辑,时长(秒)\n"
    "晴天,周杰伦,叶惠美,269\n"
    "十年,陈奕迅,,310\n"
)

TEMPLATE_M3U8 = (
    "#EXTM3U\n"
    "#EXTINF:269,周杰伦 - 晴天\n"
    "#EXTALB:叶惠美\n"
    "晴天.flac\n"
    "#EXTINF:-1,陈奕迅 - 十年\n"
    "十年.flac\n"
)

TEMPLATE_TXT = (
    "# 一行一首，制表符或逗号分隔：歌名、歌手、专辑、时长(秒)\n"
    "晴天\t周杰伦\t叶惠美\t269\n"
    "十年\t陈奕迅\t\t310\n"
)

AI_GUIDE = """请根据我提供的歌曲列表，按下面规则生成可导入的清单文件：
1. 只输出一种格式：CSV（推荐，表头固定为「歌名,歌手,专辑,时长(秒)」），或 M3U8（每首三行：#EXTINF:时长,歌手 - 歌名；#EXTALB:专辑；下一行写歌名.flac），或 TXT（一行一首，制表符分隔：歌名、歌手、专辑、时长）。
2. 不要修改表头、不要添加序号列、不要合并同名歌曲、不要额外输出解释文字。
3. 一行一首，保持我给你的顺序；歌名和歌手不要省略，专辑不知道就留空，时长不知道就留空（M3U8 写 -1）。
4. 不要编造专辑和时长；歌名里的括号版本标记（Live、伴奏、Remix 等）原样保留。
5. 文件编码用 UTF-8；CSV 字段里如果含英文逗号，用英文双引号把整个字段包起来。
6. 输出后请自查：每行都有歌名，列数一致，没有多余空行。"""

TEMPLATES = {
    "csv": ("导入歌单模板.csv", TEMPLATE_CSV, "text/csv; charset=utf-8"),
    "m3u8": ("导入歌单模板.m3u8", TEMPLATE_M3U8, "audio/x-mpegurl; charset=utf-8"),
    "txt": ("导入歌单模板.txt", TEMPLATE_TXT, "text/plain; charset=utf-8"),
}
