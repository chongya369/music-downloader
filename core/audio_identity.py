"""本地音频文件身份识别、音质推断与同名文件判定。

用途：
1. 下载写入前，目标路径已存在同名文件时判断它是不是同一首歌、音质如何，
   据此决定「跳过并登记为已下载」「覆盖重下」还是「停下提示」。
   不同歌曲或无法确认归属的同名文件绝不自动覆盖。
2. 音频库管理：扫描目录时读取标签与音质，供内容重复 / 同曲不同版本分组使用。

纯函数 + mutagen 读取，不访问数据库；数据库回写由调用方处理。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from core import import_list

logger = logging.getLogger(__name__)

# 无损与等效无损档位（含网易云特有的等效无损档，避免把它们误判成有损而
# 触发重复升级）。全仓唯一权威定义：其他模块一律从这里导入。
LOSSLESS_QUALITY_KEYS = frozenset({
    "lossless", "hires", "jymaster", "jyeffect", "dolby", "vivid", "sky",
})

_QUALITY_RANK = {
    "standard": 1,
    "higher": 2,
    "exhigh": 3,
    "lossless": 4,
    "hires": 5,
    "jymaster": 6,
    "jyeffect": 5,
    "dolby": 5,
    "vivid": 5,
    "sky": 5,
}

QUALITY_LABELS = {
    "standard": "标准",
    "higher": "较高",
    "exhigh": "极高（约320K）",
    "lossless": "无损",
    "hires": "Hi-Res",
    "jymaster": "母带",
    "jyeffect": "沉浸环绕声",
    "dolby": "杜比全景声",
    "vivid": "超清母带",
    "sky": "天空环绕声",
}

# 可识别的音频扩展名（扫描目录、回收站校验共用）
AUDIO_EXTS = frozenset({
    ".flac", ".mp3", ".m4a", ".aac", ".wav", ".ape", ".aiff", ".aif",
    ".ogg", ".opus", ".wma", ".alac", ".dsf", ".dff", ".wv", ".mka",
})

_LOSSLESS_EXTS = frozenset({".flac", ".wav", ".ape", ".aiff", ".aif", ".alac", ".wv", ".dsf", ".dff"})
_LOSSY_EXTS = frozenset({".mp3", ".m4a", ".aac", ".ogg", ".opus", ".wma", ".mka"})

# 无损编码名（mutagen info.codec）：扩展名无法区分 .m4a 里的 ALAC 与 AAC、
# .mka 里的 FLAC 与有损编码，故有 codec 时优先按编码判定，扩展名只作兜底。
_LOSSLESS_CODECS = frozenset({
    "alac", "flac", "wavpack", "wv", "ape", "monkeysaudio", "tta", "tak",
    "shorten", "pcm", "lpcm", "aiff", "dsd", "dsf", "dff",
})

# 读取音频信息时可预期的异常类型：文件读写/解析类 + mutagen 自身异常基类。
# 未知异常不静默吞掉——先记 debug 再按「读不出」兜底（见各 except 兜底分支）。
_PROBE_ERRORS: tuple = (OSError, ValueError, TypeError, LookupError, AttributeError)


def _probe_error_types() -> tuple:
    """已知可预期的读取异常；mutagen 可用时补上其异常基类。"""
    types = list(_PROBE_ERRORS)
    try:
        import mutagen
        types.append(mutagen.MutagenError)
    except Exception:
        pass
    return tuple(types)


def quality_rank(quality) -> int:
    """音质档位排名（越高越好）；未知返回 0。"""
    return _QUALITY_RANK.get(str(quality or "").strip().lower(), 0)


def is_lossless(quality) -> bool:
    """是否无损（含等效无损档）。"""
    return str(quality or "").strip().lower() in LOSSLESS_QUALITY_KEYS


def quality_label(quality) -> str:
    q = str(quality or "").strip().lower()
    return QUALITY_LABELS.get(q, q or "未知")


def infer_quality(ext: str, bitrate: int | None = None,
                  sample_rate: int | None = None, bits: int | None = None,
                  codec: str = "") -> str:
    """由文件格式 / 码率 / 采样率推断音质档位（沿用平台档位命名）。

    bitrate 允许传入 bps（>10000 时自动折算为 kbps）。无法判断返回空串。

    codec 非空且命中无损编码（alac / flac 等）时优先按编码判定——扩展名
    无法区分 .m4a 里的 ALAC 与 AAC、.mka 里的 FLAC 与有损编码；只用扩展名
    会把已有的无损文件判成有损，进而被 classify_existing 判为「覆盖重下」，
    用新下载覆盖用户的无损文件。
    """
    ext = (ext or "").lower()
    if ext and not ext.startswith("."):
        ext = "." + ext
    br = int(bitrate or 0)
    if br > 10000:
        br = br // 1000
    sr = int(sample_rate or 0)
    bt = int(bits or 0)
    if str(codec or "").strip().lower() in _LOSSLESS_CODECS:
        if sr >= 88200 or (sr >= 48000 and bt >= 24):
            return "hires"
        return "lossless"
    if ext in _LOSSLESS_EXTS:
        if sr >= 88200 or (sr >= 48000 and bt >= 24):
            return "hires"
        return "lossless"
    if ext in _LOSSY_EXTS:
        if br <= 0:
            return ""
        if br >= 256:
            return "exhigh"
        if br >= 160:
            return "higher"
        return "standard"
    return ""


def _extract_tag(mf, key: str) -> str:
    try:
        val = mf.get(key)
    except _probe_error_types():
        return ""
    except Exception as e:      # 兜底：未知异常记 debug 后按「读不出」处理
        logger.debug("读取标签 %s 失败（未知异常）: %s", key, e)
        return ""
    if isinstance(val, (list, tuple)):
        val = val[0] if val else ""
    return str(val or "").strip()


def _split_filename(stem: str) -> tuple[str, str]:
    """无标签时从「歌手 - 歌名」形式的文件名猜歌手与歌名。"""
    for sep in (" - ", " – ", " — "):
        if sep in stem:
            artist, title = stem.split(sep, 1)
            return title.strip(), artist.strip()
    return stem.strip(), ""


def probe_file(path) -> dict:
    """读取单个音频文件的标签、时长、码率与推断音质。

    读不出标签不算错误：退回文件名解析（source=filename），完全无法判断时
    source 为空。返回字段固定，供上层直接使用。
    """
    p = Path(path)
    info = {
        "path": str(p),
        "name": p.name,
        "ext": p.suffix.lower(),
        "size": 0,
        "mtime": 0.0,
        "title": "",
        "artist": "",
        "album": "",
        "duration": 0.0,
        "bitrate": 0,
        "sample_rate": 0,
        "bits": 0,
        "quality": "",
        "quality_rank": 0,
        "source": "",
        "tags_ok": False,
        "codec": "",
    }
    try:
        st = p.stat()
        info["size"] = int(st.st_size)
        info["mtime"] = float(st.st_mtime)
    except OSError:
        info["missing"] = True
        return info

    mf = None
    try:
        import mutagen
        mf = mutagen.File(str(p), easy=True)
    except _probe_error_types():
        mf = None
    except Exception as e:      # 兜底：未知异常记 debug 后按「读不出」处理
        logger.debug("mutagen 打开文件失败（未知异常）: %s", e)
        mf = None
    if mf is not None:
        try:
            info["duration"] = round(float(getattr(mf.info, "length", 0) or 0), 2)
            info["bitrate"] = int(getattr(mf.info, "bitrate", 0) or 0)
            info["sample_rate"] = int(getattr(mf.info, "sample_rate", 0) or 0)
            info["bits"] = int(getattr(mf.info, "bits", 0) or 0)
            info["codec"] = str(getattr(mf.info, "codec", "") or "").strip().lower()
        except _probe_error_types():
            pass
        except Exception as e:      # 兜底：未知异常记 debug 后按「读不出」处理
            logger.debug("读取音频参数失败（未知异常）: %s", e)
        info["title"] = _extract_tag(mf, "title")
        info["artist"] = _extract_tag(mf, "artist")
        info["album"] = _extract_tag(mf, "album")
        if info["title"] or info["artist"]:
            info["source"] = "tag"
            info["tags_ok"] = True
    if not info["title"] and not info["artist"]:
        t, a = _split_filename(p.stem)
        if t:
            info["title"] = t
            info["artist"] = a
            info["source"] = "filename"
    info["quality"] = infer_quality(
        info["ext"], info["bitrate"], info["sample_rate"], info["bits"],
        info.get("codec") or "")
    info["quality_rank"] = quality_rank(info["quality"])
    return info


def track_signature(title, artist) -> tuple[str, frozenset[str], frozenset[str]]:
    """曲目身份三元组：(歌名主干, 版本标记集合, 歌手集合)。"""
    base, tags = import_list.split_version(str(title or ""))
    artists = frozenset(import_list.artist_tokens(artist or ""))
    return base, tags, artists


def group_key_or_none(title, artist):
    """曲目身份签名；**无法确认归属时返回 None**。

    判定与 ``same_track`` 完全一致：歌名主干为空、或歌手集合为空即视为
    无法确认（双方都缺歌手也不能顺势判为同曲——否则只剩 {title} 命中、
    无标签的同名文件会被误判为同一首）。音频库版本分组与同曲判定共用
    本函数，杜绝两处口径分叉。

    Returns:
        (base, tags, artists) 三元组，或 None。
    """
    base, tags, artists = track_signature(title, artist)
    if not base or not artists:
        return None
    return base, tags, artists


def same_track(title_a, artist_a, title_b, artist_b) -> bool:
    """是否同一首歌：歌名主干一致、版本标记一致、歌手有交集。

    现场版与录音室版、伴奏与正式版版本标记不同，视为不同版本，避免把
    同名不同版本当成同一首而跳过或覆盖。
    """
    # 歌手归属：任一方缺失即无法确认是否同一首（包括双方都缺失），由
    # group_key_or_none 统一拦下，与音频库版本分组共用同一判定
    sig_a = group_key_or_none(title_a, artist_a)
    sig_b = group_key_or_none(title_b, artist_b)
    if sig_a is None or sig_b is None:
        return False
    base_a, tags_a, art_a = sig_a
    base_b, tags_b, art_b = sig_b
    if base_a != base_b:
        return False
    if tags_a != tags_b:
        return False
    if not (art_a & art_b):
        return False
    return True


def _strip_album_suffix(title: str, album: str) -> str:
    """无标签文件按「歌手 - 歌名 [专辑]」解析时，末尾方括号是专辑名而非版本标记。

    只有括号内容与候选专辑名一致时才剥离（避免把歌名里真正的 [Live] 等
    版本标记当专辑删掉）。
    """
    if not title or not album:
        return title
    m = re.match(r"^(.+?)\s*\[([^\[\]]+)\]\s*$", title)
    if not m:
        return title
    if import_list.core_text(m.group(2)) != import_list.core_text(album):
        return title
    return m.group(1).strip()


def classify_existing(path, *, title: str, artists: str = "",
                      target_quality: str = "", policy: str = "smart",
                      expected_size: int | None = None, probe=None,
                      album: str = "", require_quality: bool = False) -> dict:
    """目标路径已有同名文件时的判定。

    policy:
      smart（默认）—— 同一首歌：音质已达目标或无法确认音质 → adopt（跳过并登记为
        已下载）；音质低于目标 → overwrite（覆盖重下）。不同歌曲或无法确认归属
        → conflict（停下，不下载也不改动原文件）。
      overwrite    —— 一律 overwrite（用户明确选择覆盖）。
      stop         —— 一律 conflict（停下等待人工处理）。

    require_quality: True 时，音质无法识别的同名同曲文件一律返回 conflict
      而非 adopt——升级替换任务用它保证「拿不到目标音质就不算成功」，
      避免任务成功后旧文件被删除而实际保留的仍是原文件。

    返回 dict：action / reason / same / quality / quality_rank / readable。
    """
    probe_fn = probe or probe_file
    info = probe_fn(path) or {}
    res = {
        "action": "conflict",
        "reason": "",
        "same": False,
        "quality": str(info.get("quality") or ""),
        "quality_rank": int(info.get("quality_rank") or quality_rank(info.get("quality"))),
        "readable": bool(info.get("source")),
        "file_title": str(info.get("title") or ""),
        "file_artist": str(info.get("artist") or ""),
        "file_size": int(info.get("size") or 0),
    }
    pol = (policy or "smart").strip().lower()
    if pol == "overwrite":
        res.update(action="overwrite", reason="按设置：同名文件存在时覆盖重新下载")
        return res
    if pol == "stop":
        res.update(action="conflict", reason="同名文件已存在，按设置停下等待人工处理")
        return res

    same = False
    file_title = str(info.get("title") or "")
    file_artist = str(info.get("artist") or "")
    if info.get("source") == "filename":
        file_title = _strip_album_suffix(file_title, str(album or ""))
    if file_title or file_artist:
        same = same_track(file_title, file_artist, title, artists)
    elif expected_size and info.get("size"):
        # 读不出任何标签时，退回文件大小判断（同平台同一首文件大小一致）
        same = abs(int(info["size"]) - int(expected_size)) <= 1024

    if same:
        res["same"] = True
        ex_rank = res["quality_rank"]
        target_rank = quality_rank(target_quality)
        if require_quality and not ex_rank:
            # 升级替换任务强制不降档：已有文件音质无法识别时不得 adopt
            # （否则任务"成功"却保留原文件，旧文件随后还会被删除）
            res.update(
                action="conflict",
                reason="升级任务要求确认音质：目标位置已有同名文件但音质无法识别，"
                       "已停下，未下载也未改动原文件",
            )
            return res
        if ex_rank and target_rank and ex_rank < target_rank:
            res.update(
                action="overwrite",
                reason=f"同一首歌已有更低音质文件（{quality_label(res['quality'])}），覆盖重下",
            )
        else:
            q_desc = quality_label(res["quality"]) if res["quality"] else "音质未知"
            res.update(
                action="adopt",
                reason=f"同一首歌已存在（{q_desc}），跳过下载并登记为已下载",
            )
        return res

    res.update(action="conflict",
               reason="同名文件属于其他歌曲或无法确认是否为同一首，已停下，未下载也未改动原文件")
    return res
