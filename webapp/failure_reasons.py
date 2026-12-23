"""下载失败原因分类与用户可见文案渲染（0.8.5）

纯函数模块：不读写数据库、不发网络请求，可独立单测。

分类依据（唯一）：
- 取流侧读 provider 输出的结构化诊断字段 ``err_kind`` / ``err_fatal``
  （见 ``core/providers/base.py`` 的 UrlInfo 注释），``err`` 仅保留兼容与日志
- 传输侧读 ``Downloader.last_error`` 的异常类型

文案硬规则（方案 §5）：
- R1 禁用「失败 / 异常 / 系统错误 / 未知错误 / 出错」
- R2 三要素：对象 + 归因 + 建议
- R3 保留码值，``None`` 不外显（改为「上游未返回错误码」）
- R4 总长 ≤ 80 字符（生成侧截断并记全量日志）
- R5 单值（不合并多账号原因）
- R7 平台差异显式（同一 reason_code 的码值由 detail 带入，不写死）

provider 侧以字面量写 ``err_kind``（core 不反向依赖 webapp），
``test_failure_reasons.py`` 会断言两侧取值一致，避免漂移。

``apple.*`` 原因码由 AppleManager 状态映射直接产生，不经 provider ``err_kind``
（Apple Music 走 AMDL 下载桥，不走三平台直链管线）。
"""

import logging
import re

from requests import exceptions as rex

from core.downloader import SizeMismatchError

logger = logging.getLogger(__name__)

# 生成侧长度上限（R4）：DB 列 500 足够，此限为展示可读性
_MAX_LEN = 80
# 单个细节值上限（如上游 msg / strerror）：超长先压缩，避免挤掉建议
_VALUE_MAX = 24


class ReasonCode:
    """reason_code 常量（分类唯一依据，取值即 UrlInfo.err_kind）

    改值必须同步：``REASON_TEXT``、三个 provider 的 err_kind 字面量、
    前端兜底词（``history.js``）。
    """

    # ---- 调度 ----
    ACC_NONE = "acc.none"
    ACC_MONTHLY_FULL = "acc.monthly_full"
    ACC_HOURLY_FULL = "acc.hourly_full"

    # ---- 取流 ----
    FETCH_NO_RIGHT = "fetch.no_right"
    FETCH_VKEY = "fetch.vkey"
    FETCH_DEVICE_LIMIT = "fetch.device_limit"
    FETCH_UPSTREAM_CODE = "fetch.upstream_code"
    FETCH_PAID_ONLY = "fetch.paid_only"
    FETCH_NO_SOURCE = "fetch.no_source"
    FETCH_TRIAL_ONLY = "fetch.trial_only"
    FETCH_NO_URL = "fetch.no_url"
    FETCH_API_ERROR = "fetch.api_error"
    FETCH_RESPONSE_MISSING = "fetch.response_missing"
    FETCH_HASH_MISSING = "fetch.hash_missing"
    FETCH_EMPTY_RESPONSE = "fetch.empty_response"

    # ---- 传输 ----
    TRANSFER_SIZE_SHORT = "transfer.size_short"
    TRANSFER_SIZE_OVER = "transfer.size_over"
    TRANSFER_HTTP_STATUS = "transfer.http_status"
    TRANSFER_TIMEOUT = "transfer.timeout"
    TRANSFER_NETWORK = "transfer.network"
    TRANSFER_LOCAL_IO = "transfer.local_io"
    TRANSFER_UNEXPECTED = "transfer.unexpected"
    TRANSFER_NO_DETAIL = "transfer.no_detail"

    # ---- 元数据 ----
    META_EMPTY_TITLE = "meta.empty_title"
    META_TAG_WRITE = "meta.tag_write"

    # ---- Apple Music（AMDL 下载桥） ----
    APPLE_UNREACHABLE = "apple.unreachable"
    APPLE_ACCOUNT_MISSING = "apple.account_missing"
    APPLE_REGION_MISMATCH = "apple.region_mismatch"
    APPLE_RATE_LIMITED = "apple.rate_limited"
    APPLE_CATALOG_NOT_FOUND = "apple.catalog_not_found"
    APPLE_UPSTREAM_TIMEOUT = "apple.upstream_timeout"
    APPLE_UPSTREAM_ERROR = "apple.upstream_error"
    APPLE_QUEUE_FULL = "apple.queue_full"
    APPLE_INVALID_URL = "apple.invalid_url"
    APPLE_ALREADY_DOWNLOADED = "apple.already_downloaded"
    APPLE_ITEM_FAILED = "apple.item_failed"
    APPLE_MOVE_FAILED = "apple.move_failed"
    APPLE_PENDING_FAILED = "apple.pending_failed"
    APPLE_STORE_NOT_ACTIVATED = "apple.store_not_activated"
    APPLE_AUTH_REJECTED = "apple.auth_rejected"
    APPLE_LOGIN_EXPIRED = "apple.login_expired"
    APPLE_TWOFA_REJECTED = "apple.twofa_rejected"

    # ---- 兜底 ----
    INTERNAL_UNEXPECTED = "internal.unexpected"


# 终态原因：与账号、音质均无关，换号重试无意义（方案 §4「终态」）
TERMINAL_REASONS = frozenset({
    ReasonCode.FETCH_NO_SOURCE,
    ReasonCode.FETCH_PAID_ONLY,
    ReasonCode.TRANSFER_LOCAL_IO,
})

# 文案模板。占位符：{code}/{msg}/{actual}/{expected}/{status}/{kind}/{sec}/
# {type}/{errno}/{strerror}/{ext}/{stage}/{hint}
REASON_TEXT: dict[str, str] = {
    # ---------------- 取流 ----------------
    ReasonCode.FETCH_NO_RIGHT:
        "该曲需会员权限，当前账号无权益（上游码 {code}）｜请启用或更换会员账号",
    ReasonCode.FETCH_VKEY:
        "上游未签发播放凭证（VKey，上游码 104004）｜已降档重试仍不可用，请重新登录该账号",
    ReasonCode.FETCH_DEVICE_LIMIT:
        "上游限制播放设备（上游码 104013）｜请重新登录该账号后再试",
    ReasonCode.FETCH_UPSTREAM_CODE:
        "上游返回未收录状态码 {code}｜请反馈该码值以便补充映射",
    ReasonCode.FETCH_PAID_ONLY:
        "该曲需单独购买后才能下载（{hint}）｜会员权益不覆盖此曲",
    ReasonCode.FETCH_NO_SOURCE:
        "上游无该曲音源（已下架或版权限制）｜更换账号或音质均无效",
    ReasonCode.FETCH_TRIAL_ONLY:
        "仅提供试听片段，无完整音源｜请启用会员账号后重试",
    ReasonCode.FETCH_NO_URL:
        "上游未返回该音质直链｜已降档至最低档仍无链接",
    ReasonCode.FETCH_API_ERROR:
        "取流接口未返回结果（上游码 {code}：{msg}）｜请稍后重试",
    ReasonCode.FETCH_RESPONSE_MISSING:
        "上游响应缺少该曲目条目｜请稍后重试",
    ReasonCode.FETCH_HASH_MISSING:
        "未获取到该曲音质标识（hash）｜上游元数据缺失，请稍后重试",
    ReasonCode.FETCH_EMPTY_RESPONSE:
        "上游返回成功但未含直链字段｜请稍后重试",
    # ---------------- 传输 ----------------
    ReasonCode.TRANSFER_SIZE_SHORT:
        "已下载内容短于上游声明（{actual}/{expected} 字节），"
        "为试听片段或音源不完整｜请启用会员账号后重试",
    ReasonCode.TRANSFER_SIZE_OVER:
        "已下载内容超出上游声明（{actual}/{expected} 字节），"
        "上游返回了非预期内容｜已丢弃，请稍后重试",
    ReasonCode.TRANSFER_HTTP_STATUS:
        "音频直链返回 HTTP {status}｜上游链接已失效，请稍后重试",
    # {sec} 为「，超过 N 秒」整体（秒数不可得时为空，避免输出「超过 None 秒」）
    ReasonCode.TRANSFER_TIMEOUT:
        "音频直链下载超时（{kind}{sec}）｜请检查网络后重试",
    ReasonCode.TRANSFER_NETWORK:
        "音频直链传输中断（{type}）｜请检查网络后重试",
    ReasonCode.TRANSFER_LOCAL_IO:
        "本地写入未完成（errno {errno}：{strerror}）｜请检查下载目录权限与磁盘空间",
    ReasonCode.TRANSFER_UNEXPECTED:
        "音频直链下载中断（{type}）｜请反馈该类型名",
    ReasonCode.TRANSFER_NO_DETAIL:
        "音频直链下载未完成（未记录末次原因）｜请查看日志",
    # ---------------- 元数据 ----------------
    ReasonCode.META_EMPTY_TITLE:
        "上游未返回曲名，为避免产出无名文件已中止｜请稍后重试",
    ReasonCode.META_TAG_WRITE:
        "音频已落盘，标签未写入（{ext}）｜文件已保留，可手动补标签",
    # ---------------- 调度 ----------------
    ReasonCode.ACC_NONE:
        "未找到可用账号｜请在账号页添加并启用账号",
    ReasonCode.ACC_MONTHLY_FULL:
        "全部账号本月下载额度已满｜请跨月后重试或调整额度",
    ReasonCode.ACC_HOURLY_FULL:
        "全部账号本小时下载额度已满，等待恢复后自动继续",
    # ---------------- Apple Music（AMDL） ----------------
    ReasonCode.APPLE_UNREACHABLE:
        "Apple 服务未就绪（{msg}）｜请检查内置服务状态与端口占用",
    ReasonCode.APPLE_ACCOUNT_MISSING:
        "未登录 Apple Music 账号｜请管理员在账号管理页完成登录（含两步验证）",
    ReasonCode.APPLE_REGION_MISMATCH:
        "账号区域不覆盖该曲目区域（{msg}）｜请更换账号或改用账号区域内的链接",
    ReasonCode.APPLE_RATE_LIMITED:
        "Apple 接口限流｜请稍后重试（等待时长见服务日志）",
    ReasonCode.APPLE_CATALOG_NOT_FOUND:
        "该区域目录中不存在此资源｜请确认链接或切换区域",
    ReasonCode.APPLE_UPSTREAM_TIMEOUT:
        "Apple 目录响应超时｜请稍后重试",
    ReasonCode.APPLE_UPSTREAM_ERROR:
        "Apple 接口暂不可用（{msg}）｜请稍后重试或查看服务日志",
    ReasonCode.APPLE_QUEUE_FULL:
        "Apple 下载队列已满｜稍后自动重试",
    ReasonCode.APPLE_INVALID_URL:
        "链接不受支持（需带区域；不支持音乐视频与直播电台）｜请使用搜索结果给出的链接",
    ReasonCode.APPLE_ALREADY_DOWNLOADED:
        "该曲目在 Apple 侧已完成｜如需重下请使用「重新下载」",
    ReasonCode.APPLE_ITEM_FAILED:
        "Apple 侧未完成该曲目（{msg}）｜可在下载历史重试",
    ReasonCode.APPLE_MOVE_FAILED:
        "文件搬运未完成（{msg}）｜请检查下载目录权限与磁盘空间",
    ReasonCode.APPLE_PENDING_FAILED:
        "Apple 侧解析未完成（{msg}）｜可重试或更换链接",
    ReasonCode.APPLE_STORE_NOT_ACTIVATED:
        "此 Apple ID 尚未在 App Store 激活（上游码 5001）｜请先用该账号登录一次 App Store 或 Apple Music 后重试",
    ReasonCode.APPLE_AUTH_REJECTED:
        "Apple ID 认证未通过（{code}）｜请核对密码，或在 Apple 设备上确认账号状态后重试",
    ReasonCode.APPLE_LOGIN_EXPIRED:
        "Apple 登录会话已失效或需重新认证｜请重新登录该 Apple ID 并完成两步验证",
    ReasonCode.APPLE_TWOFA_REJECTED:
        "两步验证码不正确或已过期｜请核对后重新输入；连续不通过请重新登录",
    # ---------------- 兜底 ----------------
    ReasonCode.INTERNAL_UNEXPECTED:
        "任务处理中断（阶段={stage}，类型={type}）｜请反馈该信息",
}

# 未知 reason_code 的兜底模板（防御：不应出现，避免渲染抛 KeyError）
_FALLBACK_TEXT = "任务未完成（原因码 {code}）｜请反馈该信息"

# 缺失细节值的替代文案：码值缺失按 B11 显式说明，其余不外显 None
_MISSING_TEXT = {"code": "上游未返回错误码"}


class _SafeDetail(dict):
    """模板插值兜底：缺键不抛 KeyError，按语义给出替代文案"""

    def __missing__(self, key):                       # noqa: D105
        return _MISSING_TEXT.get(key, "未记录")


def _squash(value, key: str) -> str:
    """单值归一：None/空 → 替代文案；超长截断（R3 / R4）"""
    text = "" if value is None else str(value).strip()
    if not text:
        return _MISSING_TEXT.get(key, "未记录")
    if len(text) > _VALUE_MAX:
        text = text[:_VALUE_MAX - 1] + "…"
    return text


def _fmt(template: str, detail: dict | None) -> str:
    """按 detail 插值（逐键归一后 format_map，缺键走 _SafeDetail）"""
    values = {k: _squash(v, k) for k, v in (detail or {}).items()}
    return template.format_map(_SafeDetail(values))


# ----------------------------------------------------------------------
# 取流分类
# ----------------------------------------------------------------------
def _as_code(value):
    """原始状态码 → int；无法解析返回 None（不把 None/脏值当 0）"""
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


_API_ERR_RE = re.compile(r"^api:(-?\d+):(.*)$", re.S)
_KG_STATUS_RE = re.compile(r"status=([^,)\s]+)")


def _api_error_detail(info: dict) -> dict:
    """api_error 的码值与上游文案（网易云 err=api:{code}:{msg}；酷狗 status=…）"""
    raw = str(info.get("err") or "")
    detail: dict = {}
    m = _API_ERR_RE.match(raw)
    if m:
        detail["code"] = m.group(1) if info.get("code") in (None, "") else info.get("code")
        detail["msg"] = m.group(2)
        return detail
    m = _KG_STATUS_RE.search(raw)
    if m:
        detail["msg"] = f"status={m.group(1)}"
    return detail


def _infer_fetch_kind(info: dict) -> str:
    """无 err_kind 时的兜底推断（方案 §4 的 2.2-2.5 顺序）"""
    code = _as_code(info.get("code"))
    if code == -110:
        return ReasonCode.FETCH_NO_SOURCE
    if code == -105:
        return ReasonCode.FETCH_PAID_ONLY
    if info.get("is_trial"):
        return ReasonCode.FETCH_TRIAL_ONLY
    return ReasonCode.FETCH_NO_URL


def classify_fetch(url_info: dict) -> tuple[str, dict]:
    """取流结果 → (reason_code, detail)

    ``err_kind`` 非空时优先（provider 的结构化诊断，与 code 并存时胜出）；
    否则按网易云原始 code / is_trial 兜底推断。
    """
    info = url_info if isinstance(url_info, dict) else {}
    kind = str(info.get("err_kind") or "").strip() or _infer_fetch_kind(info)
    detail: dict = {}
    if info.get("code") is not None:
        detail["code"] = info.get("code")
    if kind == ReasonCode.FETCH_API_ERROR:
        detail.update(_api_error_detail(info))
    elif kind == ReasonCode.FETCH_PAID_ONLY:
        # {hint} 由平台决定：QQ 带售价（provider 的 pay_hint），
        # 网易云带上游码；都没有时显式说明，不外显 None（R3/B11）
        hint = str(info.get("pay_hint") or "").strip()
        if not hint:
            code_val = info.get("code")
            hint = f"上游码 {code_val}" if code_val is not None else "未提供价格信息"
        detail["hint"] = hint
    return kind, detail


# ----------------------------------------------------------------------
# 传输分类
# ----------------------------------------------------------------------
# 下载器在「落盘显著超出声明」时抛 IOError("文件大小超出预期: 期望 X, 实际 Y")。
# 该异常与其它 OSError 同型（IOError 即 OSError），只能按文案取字节数。
_SIZE_OVER_RE = re.compile(r"文件大小超出预期[:：]\s*期望\s*(\d+)[，,]\s*实际\s*(\d+)")
_TIMEOUT_OVER_RE = re.compile(r"超过\s*(\d+)\s*[s秒]")
_TIMEOUT_KW_RE = re.compile(r"timeout\s*=\s*(\d+)")
_TIMEOUT_GT_RE = re.compile(r">\s*(\d+)\s*s")


def _timeout_detail(err: Exception) -> dict:
    """超时细节：kind=超时类型，sec=「，超过 N 秒」（秒数不可得时为空串）"""
    msg = str(err)
    n = None
    for pattern in (_TIMEOUT_OVER_RE, _TIMEOUT_KW_RE, _TIMEOUT_GT_RE):
        m = pattern.search(msg)
        if m:
            n = m.group(1)
            break
    if isinstance(err, rex.ReadTimeout):
        kind = "读取超时"
    elif isinstance(err, (rex.ConnectTimeout, TimeoutError)):
        kind = "连接超时"
    elif "空闲" in msg:
        kind = "空闲超时"
    elif "总时长" in msg:
        kind = "总时长超时"
    elif "请求超时" in msg:
        kind = "连接超时"
    else:
        kind = "传输超时"
    return {"kind": kind, "sec": f"，超过 {n} 秒" if n else ""}


def classify_transfer(err: Exception | None) -> tuple[str, dict]:
    """download() 失败原因 → (reason_code, detail)

    判定顺序（方案 §4）：SizeMismatchError → HTTPError → Timeout →
    ConnectionError → OSError → Exception。

    ``SizeMismatchError`` 是 ``OSError`` 子类，必须最先判；内置
    ``ConnectionError`` / ``TimeoutError`` 也是 ``OSError`` 子类，在
    落 ``transfer.local_io`` 之前判为网络类（否则断连会被误判成
    「本地写入未完成」并终态化任务，见方案 §11 风险项）。
    """
    if err is None:
        return ReasonCode.TRANSFER_NO_DETAIL, {}
    if isinstance(err, SizeMismatchError):
        return (ReasonCode.TRANSFER_SIZE_SHORT,
                {"actual": err.actual, "expected": err.expected})
    if isinstance(err, rex.HTTPError):
        status = getattr(getattr(err, "response", None), "status_code", None)
        return ReasonCode.TRANSFER_HTTP_STATUS, {"status": status}
    if isinstance(err, (rex.Timeout, TimeoutError)):
        return ReasonCode.TRANSFER_TIMEOUT, _timeout_detail(err)
    if isinstance(err, (rex.ConnectionError, rex.ChunkedEncodingError,
                        ConnectionError)):
        return ReasonCode.TRANSFER_NETWORK, {"type": type(err).__name__}
    if isinstance(err, OSError):
        m = _SIZE_OVER_RE.search(str(err))
        if m:
            return (ReasonCode.TRANSFER_SIZE_OVER,
                    {"expected": m.group(1), "actual": m.group(2)})
        strerror = getattr(err, "strerror", None) or str(err)
        return (ReasonCode.TRANSFER_LOCAL_IO,
                {"errno": getattr(err, "errno", None), "strerror": strerror})
    return ReasonCode.TRANSFER_UNEXPECTED, {"type": type(err).__name__}


# ----------------------------------------------------------------------
# Apple 认证 / 登录态分类
# ----------------------------------------------------------------------
_APPLE_FAILURE_CODE_RE = re.compile(r"failure\s+(\d+)", re.IGNORECASE)
# AMDL 登录态同族错误码（二进制 OpenAPI 注释：Apple rejected the stored session
# or requires fresh authentication）
_APPLE_LOGIN_STATE_CODES = frozenset({"login_not_found", "session_expired", "reauth_required"})
_APPLE_TWOFA_RE = re.compile(r"two[-_ ]?step|verification code", re.IGNORECASE)


def classify_apple_auth(code: str, message: str, *, twofa: bool = False):
    """AMDL 认证/登录态错误 → (reason_code, detail)；未命中返回 None。

    仅按错误码与 message 判定，刻意不依赖 HTTP 状态码（登录态错误的实际状态码
    可能是 404 或 401）；其余错误保持 AppleManager 现有映射不变。
    twofa=True 时（仅 2FA 路由传入）才启用验证码错误分支。
    """
    c = str(code or "").strip().lower()
    msg = str(message or "")
    if c in _APPLE_LOGIN_STATE_CODES:
        return ReasonCode.APPLE_LOGIN_EXPIRED, {}
    if c == "authentication_failed":
        m = _APPLE_FAILURE_CODE_RE.search(msg)
        num = m.group(1) if m else ""
        if num == "5001" or "not yet been used with the itunes store" in msg.lower():
            return ReasonCode.APPLE_STORE_NOT_ACTIVATED, {}
        if twofa and _APPLE_TWOFA_RE.search(msg):
            return ReasonCode.APPLE_TWOFA_REJECTED, {}
        detail = {"code": f"上游码 {num}" if num else "上游未返回错误码"}
        return ReasonCode.APPLE_AUTH_REJECTED, detail
    if twofa and _APPLE_TWOFA_RE.search(msg):
        return ReasonCode.APPLE_TWOFA_REJECTED, {}
    return None


# ----------------------------------------------------------------------
# 渲染
# ----------------------------------------------------------------------
def _main_from_trace(trace: list | None, fallback: str) -> str:
    """多档失败时取首个 fatal 诊断为主因（B1：末档非 fatal 不覆盖）"""
    for item in trace or []:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("err_kind") or "").strip()
        if kind and item.get("err_fatal", True):
            return kind
    return fallback


def _trace_text(trace: list | None) -> str:
    """降档轨迹后缀：仅当链上出现多个不同档位时追加"""
    if not trace or len(trace) < 2:
        return ""
    first = str((trace[0] or {}).get("level") or "")
    last = str((trace[-1] or {}).get("level") or "")
    if not first or not last or first == last:
        return ""
    return f"｜已降档 {first}→{last}"


def _truncate(text: str) -> str:
    """R4 截断：优先保留「主因 + 建议」，丢弃中间细节；全量记日志"""
    if len(text) <= _MAX_LEN:
        return text
    head, sep, tail = text.partition("｜")
    if sep:
        budget = _MAX_LEN - len(tail) - 1        # 1 = 「｜」
        if budget >= 8:
            logger.warning("失败原因文案超长，保留主因与建议: %s", text)
            keep = head[:budget - 1].rstrip()
            # 仅在主因确实被截断时补省略号，避免短主因尾部出现多余符号
            return keep + ("" if keep == head.rstrip() else "…") + sep + tail
    logger.warning("失败原因文案超长已截断: %s", text)
    return text[:_MAX_LEN - 1] + "…"


def render(code: str, detail: dict | None = None,
           *, tried_n: int = 0, trace: list | None = None) -> str:
    """reason_code → 用户可见文案

    Args:
        code: reason_code（``ReasonCode`` 常量）
        detail: 模板占位符取值（码值/字节数/异常类型等）
        tried_n: 接力模式已尝试账号数；>1 时追加「（已尝试 N 个账号）」（D2）
        trace: ``get_song_url_with_fallback`` 的 ``fallback_trace``；
            含 fatal 项时以其为主因（B1），多项时追加降档轨迹
    """
    main = _main_from_trace(trace, code)
    template = REASON_TEXT.get(main)
    if template is None:
        template = _FALLBACK_TEXT
        detail = dict(detail or {}, code=main)

    text = _fmt(template, detail)
    if tried_n > 1:
        text += f"（已尝试 {tried_n} 个账号）"
    extra = _trace_text(trace)
    if extra:
        if len(text) + len(extra) <= _MAX_LEN:
            text += extra
        else:
            # B10：超长时舍弃轨迹，保留主因 + 码值 + 建议
            logger.warning("失败原因文案超长，已舍弃降档轨迹: %s%s", text, extra)
    return _truncate(text)
