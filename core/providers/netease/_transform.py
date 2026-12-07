"""网易云字段 → 统一结构转换层

仅被窄接口方法调用（get_song_urls / get_song_detail）。
上层永不 import/调用此模块。
"""

from datetime import datetime


def _to_int(value) -> int:
    """宽容整型转换（None/脏值 → 0），避免 None 透传到下游 mutagen/DB"""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _diagnose(item: dict) -> tuple[str, bool]:
    """单曲诊断 → (reason_code, err_fatal)

    取值同 ``webapp/failure_reasons.ReasonCode``（core 不反向依赖 webapp，
    两侧一致性由 test_failure_reasons 断言）：
    - 接口级失败（err=api:...）        → fetch.api_error（终止降档，换号）
    - code=-110                        → fetch.no_source（终态，不换号）
    - code=-105                        → fetch.paid_only（终态，不换号）
    - freeTrialInfo 非空               → fetch.trial_only（继续降档）
    其余（url 为空且无上述信号）        → 不在此处定码，由上层落 fetch.no_url
    """
    err = str(item.get("err") or "")
    if err.startswith("api:"):
        return "fetch.api_error", True
    try:
        code = item.get("code")
        code_int = None if code is None or isinstance(code, bool) else int(code)
    except (TypeError, ValueError):
        code_int = None
    if code_int == -110:
        return "fetch.no_source", True
    if code_int == -105:
        return "fetch.paid_only", True
    if item.get("freeTrialInfo"):
        return "fetch.trial_only", False
    return "", True


def transform_song_urls(raw_list: list[dict], song_ids: list[str]) -> list[dict]:
    """将网易云 /song/url/v1 返回转换为 UrlInfo 列表

    Args:
        raw_list: NeteaseClient.get_song_urls() 返回的原始 data 列表
        song_ids: 传入的歌曲 ID 列表（用于顺序对齐）

    Returns:
        UrlInfo 列表，与 song_ids 顺序对齐
    """
    # 以 str(id) 为键建映射
    mapping: dict[str, dict] = {}
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or "")
        err_kind, err_fatal = _diagnose(item)
        mapping[sid] = {
            "url": item.get("url"),
            "ext": str(item.get("type") or "mp3").lower(),
            "size": item.get("size"),
            "is_trial": bool(item.get("freeTrialInfo")),
            # 诊断字段：code=-110 无音源/-105 需付费/200 正常；err 接口级失败信息
            "code": item.get("code"),
            "fee": item.get("fee"),
            "level": item.get("level"),
            "err": item.get("err") or "",
            # 结构化诊断（0.8.5）：err_kind 是分类唯一依据，
            # err_fatal=False 表示该诊断不终止音质降档
            "err_kind": err_kind,
            "err_fatal": err_fatal,
        }

    # 按 song_ids 顺序重排，缺项填空结构
    result = []
    for sid in song_ids:
        sid_str = str(sid)
        result.append(mapping.get(sid_str, {
            "url": None,
            "ext": "mp3",
            "size": None,
            "is_trial": False,
            "code": None,
            "fee": None,
            "level": None,
            "err": "response missing",
            # 上游缺该曲目条目：降档同样缺，不终止降档
            "err_kind": "fetch.response_missing",
            "err_fatal": False,
        }))
    return result


def transform_song_detail(raw_list: list[dict], song_ids: list[str]) -> list[dict]:
    """将网易云 /song/detail 返回转换为 SongMeta 列表

    Args:
        raw_list: NeteaseClient.get_song_detail() 返回的原始 songs 列表
        song_ids: 传入的歌曲 ID 列表（用于顺序对齐）

    Returns:
        SongMeta 列表，与 song_ids 顺序对齐
    """
    # 以 str(id) 为键建映射
    mapping: dict[str, dict] = {}
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        sid = str(item.get("id") or "")
        album_info = item.get("al") if isinstance(item.get("al"), dict) else {}
        artists_list = item.get("ar") if isinstance(item.get("ar"), list) else []

        # 主歌手（ar 可能为 null / [null]，逐层守卫）
        first = artists_list[0] if artists_list and isinstance(artists_list[0], dict) else {}
        primary_artist = str(first.get("name") or "").strip()
        if not primary_artist:
            primary_artist = "群星"

        # 发行年份
        year = ""
        pub = item.get("publishTime")
        if pub and pub > 0:
            try:
                year = datetime.fromtimestamp(pub / 1000).strftime("%Y")
            except (OSError, ValueError):
                year = ""

        mapping[sid] = {
            "title": str(item.get("name") or ""),
            "artist": primary_artist,
            "album": str(album_info.get("name") or ""),
            "year": year,
            "cover_url": str(album_info.get("picUrl") or ""),
            "duration_ms": _to_int(item.get("dt")),
            # 专辑 ID：供 provider 层经 /album 补全音轨号/碟号/专辑歌手
            "album_id": album_info.get("id") or "",
            # /song/detail 无音轨号/碟号/专辑歌手，默认空，由 provider 层补全
            "track_no": 0,
            "disc_no": 0,
            "albumartist": "",
        }

    # 按 song_ids 顺序重排，缺项填空结构
    result = []
    for sid in song_ids:
        sid_str = str(sid)
        result.append(mapping.get(sid_str, {
            "title": "",
            "artist": "群星",
            "album": "",
            "year": "",
            "cover_url": "",
            "duration_ms": 0,
            "album_id": "",
            "track_no": 0,
            "disc_no": 0,
            "albumartist": "",
        }))
    return result


def is_vip_song(fee) -> bool:
    """判断歌曲是否为 VIP 歌曲

    网易云 fee 语义：
        0=免费
        1=VIP
        4=购买专辑
        8=低音质免费
    """
    try:
        fee_int = int(fee)
    except (TypeError, ValueError):
        return False
    return fee_int == 1
