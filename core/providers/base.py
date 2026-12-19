"""统一 Provider 抽象基类与数据结构

窄接口（方案 A）：仅覆盖下载管线必要能力，
专辑/榜单/发现/账号详情等为平台专有旁路。
"""

from abc import ABC, abstractmethod


def _check_abort(abort_check) -> None:
    """命中中止则抛 DownloadAborted（延迟导入避免 provider 包循环依赖）

    ``DownloadAborted`` 定义在 ``core.downloader``，而 ``core.downloader`` 不
    依赖 provider 包，故此处可安全延迟导入。异常必须抛出而非返回标记：
    既有 worker 收尾路径就是 ``except DownloadAborted``。
    """
    if abort_check is None:
        return
    try:
        hit = abort_check()
    except Exception:      # 检查回调自身异常不得影响取流
        return
    if not hit:
        return
    from core.downloader import DownloadAborted
    raise DownloadAborted(None)


def _rank_of(order: list[str], level: str) -> int:
    """档位在有序表中的秩（越高越大）；未知档位返回 -1

    L-5 已知取舍（本次不改行为）：调用方在 `_rank_of(act) > _rank_of(chain[i+1])`
    中比较时，若 act 为链外档位（不在 QUALITY_ORDER 内）则 -1 > X 恒 False，
    不会触发「跳过中间档」的保存兜底，而是走「已降到链尾」分支直接返回结果。
    实测三平台 get_song_urls 回填的 info["level"] 均取自各自 QUALITY_ORDER
    （QQ 的 ogg640 也不进降级链、由 client 内部降 128），未观测到链外档位，
    故按已知取舍处理；若后续取证发现链外档位，再改为「链外跳过、继续试中间档」。
    """
    try:
        return order.index(level)
    except ValueError:
        return -1


class MusicProvider(ABC):
    """音乐 Provider 抽象基类

    子类必须实现 5 个窄接口方法 + set_cookie/set_custom_base_url。
    """

    platform: str = ""

    # 音质从高到低的完整顺序（子类可覆写为去重后的子集）
    # 表内档位参与统一降级链；不在表内的档位（QQ ogg640、网易云
    # jyeffect/dolby/vivid/sky）经 quality_chain 返回 [level] 即不降级
    QUALITY_ORDER: list[str] = [
        "jymaster", "hires", "lossless", "exhigh", "higher", "standard",
    ]

    @abstractmethod
    def get_song_urls(self, song_ids: list[str], level: str) -> list[dict]:
        """批量获取歌曲下载链接

        Returns:
            UrlInfo 列表（见下方统一数据结构）
        """
        ...

    @abstractmethod
    def get_song_detail(self, song_ids: list[str]) -> list[dict]:
        """获取歌曲详情

        Returns:
            SongMeta 列表（见下方统一数据结构）
        """
        ...

    @abstractmethod
    def get_lyric(self, song_id: str) -> dict:
        """获取歌词

        Returns:
            {"lrc": str, "tlyric": str}
        """
        ...

    @abstractmethod
    def is_vip_song(self, fee) -> bool:
        """判断歌曲是否 VIP

        歌曲维度而非账号维度，由 fee 字段决定。
        """
        ...

    def set_cookie(self, cred: str) -> None:
        """注入凭证（需在业务调用前完成）"""
        raise NotImplementedError

    def set_custom_base_url(self, url: str) -> None:
        """注入自定义 API 地址"""
        raise NotImplementedError

    # ------------------------------------------------------------------
    # 音质降级链（具体方法，子类按需覆写）
    # ------------------------------------------------------------------
    def quality_key(self, level: str) -> str:
        """归一化到平台实际请求参数值，用于链内去重

        默认原样返回；QQ 的 hires/lossless 同为 flac、exhigh/higher
        同为 320，覆写本方法映射后可去掉重复档位。
        """
        return level

    def quality_chain(self, level: str) -> list[str]:
        """从 level 起（含自身）向下递减的候选档位列表，按 quality_key 去重

        level 不在 QUALITY_ORDER 中时返回 [level]（保守不降级）。
        """
        try:
            start = self.QUALITY_ORDER.index(level)
        except ValueError:
            return [level]
        chain: list[str] = []
        seen: set[str] = set()
        for lv in self.QUALITY_ORDER[start:]:
            k = self.quality_key(lv)
            if k in seen:
                continue
            seen.add(k)
            chain.append(lv)
        return chain

    def get_song_url_with_fallback(self, song_id: str, level: str,
                                   abort_check=None) -> tuple[dict, str]:
        """逐档尝试取流，返回 (url_info, 实际生效档位)

        ``abort_check``（0.11.0 需求 4，窗口 1）：逐档循环的**每档之间**调用；
        命中即抛 ``DownloadAborted``，让 worker 在用户中止后立即让出，不等
        当前档的 provider 请求自然返回。已发出的那一档请求由 provider 内部的
        可放弃封装负责关闭（见 ``core.abortable``）。

        - 首档精确命中即返回（命中时零额外请求）
        - client 内部降级（url_info["level"] 与请求档不一致，如 QQ/酷狗
          目标档失败自动落 128）时：保留该结果为兜底，继续沿链试中间档，
          音质优先；若内部已降到链尾档则直接返回
        - 诊断 ``err_fatal`` 为真时立即终止降档（接口/鉴权级失败，降档无意义）；
          为假时（如 QQ 104004 VKey、104013 设备受限、该档无直链）继续降档，
          末档结果仍携带 err_kind 交上层分类
        - code == -110（网易云无音源语义）立即终止：降档也无音源
        - 全链失败返回末档结果与 level

        返回的 url_info 附 ``fallback_trace``：逐档诊断列表
        ``[{level, err_kind, err_fatal}]``（仅记有诊断的档位；单档时为空），
        供上层取首个 fatal 作主因并生成降档轨迹。
        """
        chain = self.quality_chain(level)
        order = self.QUALITY_ORDER
        last: dict = {}
        best: dict = {}
        best_level = level
        trace: list[dict] = []

        def _done(info: dict, lv: str) -> tuple[dict, str]:
            """回填生效档并挂诊断轨迹（所有返回路径共用）"""
            info["level"] = lv
            if trace:
                info["fallback_trace"] = trace
            return info, lv

        for i, cand in enumerate(chain):
            # 档间中止检查：命中即抛（不进入下一档请求）。抛 DownloadAborted
            # 而非返回标记——复用既有收尾路径（方案 §7.4 待确认项 2 的处置）
            _check_abort(abort_check)
            lst = self.get_song_urls([song_id], level=cand)
            info = lst[0] if lst else {}
            last = info
            err_kind = str(info.get("err_kind") or "")
            err_fatal = bool(info.get("err_fatal", True))
            if info.get("err") or err_kind:
                trace.append({"level": cand, "err_kind": err_kind,
                              "err_fatal": err_fatal})
            # 接口/鉴权级失败且 fatal：降档无意义，终止降档（上层据此换账号）；
            # 非 fatal 落到下方 continue，继续试更低档
            if (info.get("err") or err_kind) and err_fatal:
                break
            # 无音源：与档位无关，终止降级
            if info.get("code") == -110 and not (info.get("err") or ""):
                break
            # 试听片段视为未命中（会员权益不足），继续沿链降档：
            # fee=8（低音质免费）歌曲可降档拿到免费完整 128k；
            # 全档试听（fee=1 非 VIP）链耗尽后由上层 is_trial 拦截拒绝下载
            if not info.get("url") or info.get("is_trial"):
                continue
            act = str(info.get("level") or cand)
            if act == cand:
                return _done(info, act)
            if i + 1 < len(chain) and _rank_of(order, act) > _rank_of(order, chain[i + 1]):
                # 内部降级跳过了中间档（如 flac 失败直接落 128），先记兜底继续
                best, best_level = info, act
                continue
            # 已降到链尾 / 无更优中间档可试
            return _done(info, act)
        if best:
            return _done(best, best_level)
        return _done(last, level)


# ------------------------------------------------------------------
# 统一数据结构（类型注解用）
# ------------------------------------------------------------------

# Song: 歌曲基础信息
# {
#     "platform": str,          # 平台标识（如 "netease"）
#     "song_id": str,           # 歌曲 ID（统一 str）
#     "name": str,              # 歌曲名
#     "artists": str,           # 歌手名（多歌手用 "/" 连接）
#     "album": str,             # 专辑名
#     "duration_ms": int,       # 时长（毫秒）
#     "is_vip_song": bool,      # 是否 VIP 歌曲
# }

# UrlInfo: 下载链接信息
# {
#     "url": str | None,        # 下载 URL
#     "ext": str,               # 文件扩展名（如 "mp3", "flac"）
#     "size": int | None,       # 文件大小（字节）
#     "is_trial": bool,         # 是否为试听片段
#     "level": str,             # 实际生效音质档（内部降级时与请求档不同；可选）
#     "code": int,              # 平台原始状态码（网易云 data[].code；可选）
#     "err": str,               # 取流失败诊断原文（url=None 时非空；可选）
#                               #   0.8.5 起仅用于日志与向后兼容，不再作为分类依据
#     "err_kind": str,          # 失败原因码 reason_code（分类唯一依据；可选）
#                               #   取值 = webapp/failure_reasons.ReasonCode
#     "err_fatal": bool,        # 该诊断是否终止音质降档（缺省 True；可选）
#                               #   缺省 True 保证仅输出 err 的旧 provider 行为不变
#     "fallback_trace": list,   # 逐档诊断轨迹（仅 get_song_url_with_fallback 附加）
#                               #   每项 {level, err_kind, err_fatal}；非空表示多档尝试
# }

# SongMeta: 歌曲元数据
# {
#     "title": str,             # 歌曲名
#     "artist": str,            # 主歌手
#     "album": str,             # 专辑名
#     "year": str,              # 发行年份
#     "cover_url": str,         # 封面 URL
#     "duration_ms": int,       # 时长（毫秒）
# }

# AccountInfo: 账号信息
# {
#     "ok": bool,               # 凭证是否有效
#     "nickname": str,          # 昵称
#     "vip_type": int,          # VIP 类型（0=非会员, 11=黑胶VIP, 12=SVIP）
#     "vip_expire_at": int | None,  # VIP 到期时间戳（毫秒）
#     "vip_text": str,          # VIP 文本描述
# }
