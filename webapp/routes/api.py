"""JSON API 路由

接口列表（仅列常用主路径；完整路由见本文件 @api_bp.route 定义）：
- GET    /api/playlists           获取关注的歌单列表
- POST   /api/playlists           添加歌单（支持分享链接自动解析 ID）
- PUT    /api/playlists/<pid>     更新歌单设置（启用/limit）
- DELETE /api/playlists/<pid>     取消关注
- GET    /api/discover/toplists   获取官方排行榜列表（?platform=netease|qq|kugou；未知值 400，apple 友好提示）
- POST   /api/discover/search     搜索（platform 可为 apple；Apple 支持 playlist 类型与分页 has_more）
- POST   /api/discover/album-download 下载专辑/歌单（Apple 支持 kind=album|playlist）
- GET    /api/discover/playlists  获取热门/分类歌单（?platform&cat&limit&order&page|offset；Apple 为关键词聚合伪榜单）
- GET    /api/discover/categories 获取歌单分类名列表（?platform；Apple 返回预设关键词词表，无「全部」）
- POST   /api/sync/<pid>          立即同步某歌单
- POST   /api/sync-all            同步所有已启用歌单
- GET    /api/songs               分页查询下载历史
- DELETE /api/songs/<pk>          删除记录（?delete_file=1 删文件并级联删除所有关联记录）
- POST   /api/songs/batch-delete  批量删除选中的下载历史记录
- POST   /api/songs/redownload    批量重新下载选中的下载历史记录
- POST   /api/import/batches    创建导入批次（文件上传 / 粘贴文本 / 跨平台歌单链接）
- GET    /api/import/batches    导入批次列表
- GET    /api/import/batches/<id> 批次详情（含条目、候选与选中结果）
- POST   /api/import/batches/<id>/pause|resume|enqueue  暂停/继续匹配、将已确认条目入队
- POST   /api/import/items/<id>/select|research  人工选候选/跳过、换平台重搜
- GET    /api/import/batches/<id>/summary|export  下载结果汇总与 CSV 导出
- GET    /api/import/templates/<fmt>  下载清单模板（csv / m3u8 / txt）
- GET    /api/accounts/<aid>/playlists 获取指定账号的全部歌单（四平台，本地分页）
- GET    /api/discover/album-songs 获取专辑内歌曲列表（展示用；Apple 支持 kind=album|playlist）
- GET    /api/apple/status         Apple Music（AMDL）服务状态（所有登录用户只读）
- POST   /api/apple/start          启动内置 Apple Music（AMDL）服务（仅管理员，幂等）
- POST   /api/apple/stop           停止内置 Apple Music（AMDL）服务（仅管理员，幂等）
- POST   /api/apple/login          Apple 账号登录代理（仅管理员；密码不落库）
- POST   /api/apple/2fa            Apple 两步验证（仅管理员）
- POST   /api/apple/logout         Apple 账号登出代理（仅管理员）
- GET    /api/apple/accounts       AMDL 账号列表（所有登录用户只读；不含 token 明文）
- POST   /api/apple/accounts/sync  AMDL↔本地 accounts 对账（仅管理员）
- PATCH  /api/apple/accounts/<external_id>  修改 Apple 账号 enabled/position（仅管理员）
- DELETE /api/apple/accounts/<external_id>  删除 Apple 账号（AMDL 成功后再删本地，仅管理员）
- POST   /api/apple/accounts/<external_id>/logout  仅登出 Apple 账号（本地行保留，仅管理员）
- POST   /api/retry               重试失败歌曲（支持单首/全部，可带 platform 限定平台）
- GET    /api/tasks               分页获取在途任务（?page&per_page&status，默认 50/页，上限 200）
- GET    /api/tasks/status        轻量在途状态（全站轮询专用：counts/has_active/paused_all/downloading）
- POST   /api/tasks/<pk>/pause    暂停指定下载任务（保留 .part 断点）
- POST   /api/tasks/<pk>/resume   继续指定下载任务（断点续传）
- DELETE /api/tasks/<pk>          删除指定下载任务（中止传输并清理临时文件）
- POST   /api/tasks/pause-all     暂停全部下载任务
- POST   /api/tasks/resume-all    继续全部下载任务
- POST   /api/tasks/<pk>/prioritize     置顶任务（插队，仅 pending 且非 Apple）
- DELETE /api/tasks/<pk>/prioritize     取消置顶（回到队尾）
- POST   /api/tasks/prioritize          批量置顶（pks，上限 500 截断）
- GET    /api/stats               获取统计数据（总览页用）
- GET    /api/settings            获取配置（含 output_dir_effective / output_dir_fallback）
- PUT    /api/settings            保存配置（提交 apple_cache_dir 强制置空；改 output_dir 校验可读写）
- GET    /api/announcement        获取应展示的公告（最新一期；?force=1 绕过已读与本次登录已展示）
- POST   /api/announcement/dismiss 记录「不再提示」（按公告日期）
- GET    /api/announcement/status 公告抓取状态（仅管理员）
- POST   /api/announcement/refresh 弹窗【获取最新公告】重新抓取（所有登录用户；全局 60s 节流）
- GET    /api/ncm/status          获取内置网易云API服务状态
- POST   /api/ncm/start           启动内置网易云API服务
- POST   /api/ncm/stop            停止内置网易云API服务
- GET    /api/qq/status           获取内置QQ音乐API服务状态
- POST   /api/qq/start            启动内置QQ音乐API服务
- POST   /api/qq/stop             停止内置QQ音乐API服务
- POST   /api/qq/qr/create        生成QQ音乐扫码登录二维码（login_type: qq/wx）
- POST   /api/qq/qr/check         轮询QQ音乐扫码登录状态（成功含 cookie）
- POST   /api/ncm/qr/create       生成网易云扫码登录二维码
- POST   /api/ncm/qr/check        轮询网易云扫码登录状态（成功含 cookie）
- POST   /api/accounts/<aid>/test 测试账号登录（netease/qq 平台）
"""

import logging
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
import json as _json

import sqlite3

from flask import Blueprint, current_app, jsonify, request, Response, session

from auth import current_user
import models
from core.paths import resolve_output_dir as _paths_resolve_output_dir
from task_manager import SyncBusyError
from models import (
    ACCOUNT_PLATFORMS,
    ACTIVE_TASK_STATUSES,
    APPLE_PLATFORM,
    PLATFORMS,
    PLAYLIST_PLATFORMS,
    PLATFORM_NAMES,
    SEARCH_PLATFORMS,
    allocate_apple_playlist_id,
    get_playlist_by_external_id,
    Account,
    Playlist,
    Setting,
    Song,
    DownloadTask,
    User,
    db_conn,
    get_account,
    get_api_base_url,
    get_first_enabled_account,
    get_playlist,
    get_playlist_by_platform,
    get_song,
    get_user,
    get_user_by_username,
    get_user_by_fnos_uid_excluding,
    get_user_by_username_excluding,
    list_accounts,
    list_playlists,
    vip_text_for,
)
from core.apple.media_library_adapter import (
    NO_CATALOG_KINDS,
    catalog_ref_of,
    is_library_playlist_id,
    playlist_kind_of,
)
from routes.views import _clear_login_failures, _login_key
from core.providers.base import MusicProvider
from core.providers.netease.parse_links import parse_playlist_id
from core.providers.kugou import bridge as kugou_bridge
from core.providers.kugou.client import register_gcid
from core.providers.kugou.parse_links import parse_kugou_playlist_id, parse_kugou_share
from core.providers.qq.parse_links import parse_qq_playlist_id
from core.providers import get_provider
from core.providers.netease import bridge
from core.providers.qq import bridge as qq_bridge
from core.apple.client import AmdlError
from core.apple import bridge as apple_bridge
from failure_reasons import ReasonCode, render

api_bp = Blueprint("api", __name__)
logger = logging.getLogger(__name__)

# 网关模式（Unix Socket）：只有该模式下 X-Trim-* 头才可信。
# 直接读环境变量而非 import app，避免与 app.py 形成循环导入。
_GATEWAY_MODE = bool(os.environ.get("FNNAS_GATEWAY_SOCKET"))


def _gateway_identity():
    """当前请求的飞牛身份 {"uid","username"}；TCP 模式返回 None（头可伪造）"""
    if not _GATEWAY_MODE:
        return None
    return {
        "uid": (request.headers.get("X-Trim-Userid") or "").strip(),
        "username": (request.headers.get("X-Trim-Username") or "").strip(),
    }


def _clean_fnos_uid(raw) -> str:
    """飞牛 UID 归一：去空白、限长、拒控制字符（前端 maxlength 只是体验层）"""
    uid = str(raw or "").strip()
    if not uid:
        return ""
    if len(uid) > 32:
        return ""
    if any(ord(c) < 0x20 or ord(c) == 0x7F for c in uid):
        return ""
    return uid


# ======================================================================
# 全局登录态校验：所有 /api/* 请求均需登录
# ======================================================================
@api_bp.before_request
def _api_require_login():
    """所有 API 请求均需登录，未登录返回 401"""
    # 放行 OPTIONS 预检请求
    if request.method == "OPTIONS":
        return None
    uid = session.get("uid")
    if not uid:
        return jsonify({"code": 401, "msg": "未登录或登录已过期"}), 401
    user = get_user(uid)
    if not user or not user.enabled:
        session.clear()
        return jsonify({"code": 401, "msg": "用户已被禁用或不存在"}), 401
    # 首登强制改密：默认密码未修改前，仅放行自助改密接口，其余 API 一律 403
    # （带 must_change_password 标记，前端 app.js 据此跳改密页而非报"无权限"）
    if getattr(user, "must_change_password", False):
        if request.path.rstrip("/") != "/api/users/me/password":
            return jsonify({"code": 403, "msg": "请先修改默认密码", "must_change_password": True}), 403
    return None


def _month_start() -> datetime:
    """本月 1 号 0 点"""
    now = datetime.now()
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _monthly_downloaded(account_id: int) -> int:
    """统计账号本月成功下载数"""
    return models.count_monthly_success(account_id, _month_start())


def _refresh_account_info(acc: Account, cookie: str | None = None) -> tuple[dict, str]:
    """刷新账号信息：昵称、会员类型、会员到期时间

    netease / qq 平台支持自动刷新；酷狗等平台跳过。

    ⚠️ 返回字段字典而非原地改写对象：直连 SQLite 后普通对象赋值只留在内存，
    数据库不会有任何变化且不抛异常（原 ORM 靠 session 脏跟踪自动落库）。
    调用方必须用 update_account(conn, acc.id, **fields) 落库，并把 fields
    同步回实例后再 to_dict()/拼提示文案。

    Args:
        acc: 账号对象（只读，用于取 name/platform/cookie）
        cookie: 用指定 cookie 测试；None 时用 acc.cookie

    Returns:
        (待落库字段字典, 提示信息)。字段字典只含本次确实刷新到的列；
        提示信息空串=正常，非空=部分成功提示（如 QQ 昵称未取到）
    """
    if acc.platform == "qq":
        return _refresh_qq_account_info(acc, cookie)
    if acc.platform == "kugou":
        return _refresh_kugou_account_info(acc, cookie)
    if acc.platform != "netease":
        return {}, ""
    use_cookie = cookie if cookie is not None else (acc.cookie or "")
    if not use_cookie:
        return {}, ""
    fields: dict = {}
    try:
        client = _create_client(cookie=use_cookie)
        info = client.get_account_info()
        if info.get("code") == 200:
            a = info.get("account") or {}
            p = info.get("profile") or {}
            # profile 为空即匿名态（/user/account 未登录也返回 code=200）：
            # 不覆盖账号原有信息，返回错误提示让用户重新扫码/检查 cookie
            if not p:
                logger.warning("网易云 Cookie 未生效(profile=null): %s", acc.name)
                return {}, "Cookie 未生效，请重新扫码获取"
            # 昵称权威字段在 profile.nickname（account 无 nickname，userName
            # 是登录名非昵称）。⚠️ account.vipType 不可信：新版黑胶 SVIP 账号
            # 该字段恒返 11（上游老编码已弃用），SVIP 标识仅在 profile.vipType=110
            # 与 /vip/info 的 redplus 包（vipCode=300）中，故此处先按 account.vipType
            # 兜底，再在下方用 vip_package=="redplus" 修正为 12
            fields["nickname"] = (p.get("nickname") or "").strip() or (a.get("userName") or "")
            fields["vip_type"] = int(a.get("vipType") or 0)
            fields["last_check_at"] = datetime.now()
        # 获取会员到期时间（接口失败则不更新该字段）
        vip_info = client.get_vip_info()
        if vip_info:
            # SVIP 修正：redplus = 黑胶SVIP（vipCode=300）。account.vipType 对
            # SVIP 账号恒返 11，若不修正会错误显示为「黑胶VIP」
            if vip_info.get("vip_package") == "redplus":
                fields["vip_type"] = 12
            expire_ms = vip_info.get("expire_time")
            if expire_ms:
                try:
                    fields["vip_expire_at"] = datetime.fromtimestamp(int(expire_ms) / 1000)
                except (TypeError, ValueError, OSError, OverflowError):
                    pass
    except Exception as e:
        logger.warning("刷新账号信息失败 (%s): %s", acc.name, e)
    return fields, ""


def _refresh_qq_account_info(acc: Account, cookie: str | None = None) -> tuple[dict, str]:
    """刷新QQ音乐账号信息（会员等级、到期时间）

    调 QQ API /user/get_vip_info。cookie 无效（HTTP 401）时保留账号原有
    信息不覆盖（避免误清空），记日志返回空字段。新服务端无昵称接口，
    昵称保留存量值。

    Returns:
        (待落库字段字典, 提示信息)：空字典=未刷新；提示信息空串=完全正常
    """
    use_cookie = cookie if cookie is not None else (acc.cookie or "")
    if not use_cookie:
        return {}, ""
    try:
        client = _create_client(cookie=use_cookie, platform="qq")
        info = client.get_user_info()
        if not info.get("ok"):
            logger.warning("刷新QQ音乐账号信息失败 (%s): %s", acc.name, info.get("msg"))
            return {}, ""
        fields: dict = {"vip_type": info.get("vip_type") or 0}
        # 新服务端无昵称接口（返回空串），仅在取到时覆盖，避免误清空存量昵称
        if info.get("nickname"):
            fields["nickname"] = info.get("nickname")
        expire_ts = info.get("vip_expire_ts") or 0
        if expire_ts > 0:
            try:
                fields["vip_expire_at"] = datetime.fromtimestamp(expire_ts)
            except (TypeError, ValueError, OSError, OverflowError):
                fields["vip_expire_at"] = None
        else:
            fields["vip_expire_at"] = None
        fields["last_check_at"] = datetime.now()
        return fields, (info.get("msg") or "")
    except Exception as e:
        logger.warning("刷新QQ音乐账号信息失败 (%s): %s", acc.name, e)
    return {}, ""


def _refresh_kugou_account_info(acc: Account, cookie: str | None = None) -> tuple[dict, str]:
    """刷新酷狗音乐账号信息（昵称/VIP 状态）

    调 /user/detail，需 token+userid Cookie。失败时保留账号原有信息
    不覆盖（与 QQ 行为一致），记日志返回空字段。

    Returns:
        (待落库字段字典, 提示信息)：空字典=未刷新
    """
    use_cookie = cookie if cookie is not None else (acc.cookie or "")
    if not use_cookie:
        return {}, ""
    try:
        client = _create_client(cookie=use_cookie, platform="kugou")
        info = client.get_user_info()
        if not info.get("ok"):
            logger.warning("刷新酷狗音乐账号信息失败 (%s): %s", acc.name, info.get("msg"))
            return {}, ""
        fields: dict = {
            "nickname": info.get("nickname") or "",
            "vip_type": info.get("vip_type") or 0,
        }
        expire_ts = info.get("vip_expire_ts") or 0
        if expire_ts > 0:
            try:
                fields["vip_expire_at"] = datetime.fromtimestamp(expire_ts)
            except (TypeError, ValueError, OSError, OverflowError):
                fields["vip_expire_at"] = None
        else:
            fields["vip_expire_at"] = None
        fields["last_check_at"] = datetime.now()
        return fields, (info.get("msg") or "")
    except Exception as e:
        logger.warning("刷新酷狗音乐账号信息失败 (%s): %s", acc.name, e)
    return {}, ""


def _get_task_manager():
    return current_app.config["TASK_MANAGER"]


def _create_client(cookie: str = "", platform: str = "netease") -> MusicProvider:
    """创建指定平台的 Provider（返回 provider，自动按平台应用 API 服务地址设置）

    API 地址按平台分流：qq → use_custom_qq_api_url + qq_api_base_url
    （为空走内置 qqmusic-api bridge）；kugou → use_custom_kugou_api_url +
    kugou_api_base_url（为空走内置 kugou-api bridge）；netease → 现有
    自定义 API URL 逻辑（为空走内置 bridge）。
    """
    p = get_provider(platform)
    p.set_custom_base_url(get_api_base_url(platform))
    if cookie:
        p.set_cookie(cookie)
    return p


def _get_client(platform: str = "netease") -> MusicProvider:
    """用第一个启用的指定平台账号 cookie 创建 provider（用于歌曲搜索/添加歌单等公开接口）

    无启用账号时用空 cookie。
    """
    acc = get_first_enabled_account(platform)
    cookie = acc.cookie if acc else ""
    return _create_client(cookie=cookie or "", platform=platform)


def _raw_platform() -> str:
    """从请求读取平台原始值（POST 取 body.platform，GET 取 query.platform）"""
    if request.method == "POST":
        data = _json_body()
        raw = data.get("platform")
    else:
        raw = request.args.get("platform")
    return str(raw or "").strip()


def _req_platform() -> str:
    """兼容旧调用：未传/空串回落 netease，未知值回落 netease（仅非发现页使用）"""
    raw = _raw_platform().lower()
    if not raw:
        return "netease"
    return raw if raw in PLATFORMS else "netease"


class _PlatformReject(Exception):
    def __init__(self, msg: str, status: int = 400):
        super().__init__(msg)
        self.msg = msg
        self.status = status


def _req_platform_strict(allowed=None) -> str:
    """严格读取平台标识（8 个发现页端点共用）。

    - 未传/空串：回落 netease（保持前端默认与既有调用不变）
    - 非空未知值：抛 _PlatformReject(400)
    - 合法值大小写归一（KUGOU → kugou）
    - 已知平台但不在该端点允许集（如 apple 榜单）：
      抛 _PlatformReject("Apple Music 暂不支持该功能", 200)
    """
    allowed = tuple(allowed) if allowed else tuple(SEARCH_PLATFORMS)
    raw = _raw_platform()
    if not raw:
        return "netease"
    p = raw.lower()
    if p in allowed:
        return p
    if p == APPLE_PLATFORM:
        raise _PlatformReject("Apple Music 暂不支持该功能", 200)
    raise _PlatformReject(
        f"未知平台: {raw}（可选: {' / '.join(SEARCH_PLATFORMS)}）", 400)


def _platform_or_error(allowed=None):
    """返回 (platform, error_response)；校验失败时 platform 为 None。"""
    try:
        return _req_platform_strict(allowed), None
    except _PlatformReject as e:
        return None, (jsonify({"code": 1, "msg": e.msg}), e.status)


def _safe_int(value, default: int, lo: int | None = None, hi: int | None = None) -> int:
    """安全解析整数：非法值返回 default，可选范围限制"""
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = default
    if lo is not None and n < lo:
        n = lo
    if hi is not None and n > hi:
        n = hi
    return n


def _json_body() -> dict:
    """安全解析 JSON 请求体；非对象（数组/字符串/非法 JSON）一律返回空 dict"""
    data = request.get_json(force=True, silent=True)
    return data if isinstance(data, dict) else {}


# ======================================================================
# 歌单管理
# ======================================================================
@api_bp.route("/playlists")
def get_playlists():
    """获取已关注的歌单列表"""
    playlists = list_playlists()
    return jsonify({"code": 0, "data": [p.to_dict() for p in playlists]})


@api_bp.route("/playlists", methods=["POST"])
def add_playlist():
    """添加歌单

    请求体：
        {"source": "3778678" 或 "https://music.163.com/playlist?id=xxx" 或榜单ID,
         "type": "official" 或 "user",
         "limit": 100,
         "platform": "netease" / "qq" / "kugou" / "apple",
         "account_id": 可选，添加该歌单所用账号 ID（收藏歌单弹窗传入，Apple 传则拒绝）}
    """
    data = _json_body()
    source = (data.get("source") or "").strip()
    pl_type = data.get("type", "user")
    limit = _safe_int(data.get("limit", 100), 100, lo=1, hi=9999)
    platform = (data.get("platform") or "").strip().lower() or "netease"

    # platform 显式白名单（与 add_account 同款）：platform 会原样入库并经
    # 前端 innerHTML 输出，脏值既有 XSS 面、也会污染复合主键维度
    if platform not in PLAYLIST_PLATFORMS:
        return jsonify({"code": 1, "msg": f"不支持的平台: {platform}，可选: {SEARCH_PLATFORMS}"}), 400

    # 可选账号绑定：未传时写空值（原「添加歌单」弹窗没有账号选择，
    # 不替用户隐式绑定，QQ / 酷狗既有歌单的同步行为保持不变）
    aid = _safe_int(data.get("account_id"), 0, lo=0)
    add_account = None
    if aid and platform == APPLE_PLATFORM:
        return jsonify({"code": 1, "msg": "Apple Music 歌单无需绑定账号"}), 400
    if aid:
        add_account = get_account(aid)
        if not add_account:
            return jsonify({"code": 1, "msg": "账号不存在"})
        if (add_account.platform or "netease") != platform:
            return jsonify({"code": 1, "msg": "账号与歌单平台不一致"}), 400

    if not source:
        return jsonify({"code": 1, "msg": "请输入歌单 ID 或链接"})

    # Apple Music 歌单分支：目录歌单 pl.xxx / pl.u-xxx，或媒体库歌单 p.xxx
    if platform == APPLE_PLATFORM:
        ext, perr = _apple_parse_playlist_id(source)
        if perr:
            return jsonify({"code": 1, "msg": perr})
        existing_ext = get_playlist_by_external_id(APPLE_PLATFORM, ext)
        if existing_ext:
            return jsonify({"code": 1, "msg": f"歌单已存在: {existing_ext.name}"})
        am = _get_apple_manager()
        if am is None:
            return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
        # 媒体库歌单（p.）与目录歌单（pl.）走两套上游与两套必存字段（R3-6）
        if is_library_playlist_id(ext):
            return _add_apple_library_playlist(am, ext, pl_type, limit)
        try:
            client = am.client()
            detail = client.playlist(ext, storefront=_apple_storefront()) or {}
        except AmdlError as e:
            return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
        except Exception as e:
            logger.exception("获取 Apple 歌单信息失败: %s", e)
            return jsonify({"code": 1, "msg": f"获取歌单信息失败: {e}"})
        name = str(detail.get("title") or "").strip()
        if not name:
            return jsonify({"code": 1, "msg": "上游返回歌单信息为空"}), 200
        raw_tracks = detail.get("tracks")
        track_count = _safe_int(detail.get("track_count"),
                                len(raw_tracks) if isinstance(raw_tracks, list) else 0,
                                lo=0)
        with db_conn(write=True) as conn:
            pid = allocate_apple_playlist_id(conn)
            pl = Playlist(
                id=pid,
                platform=APPLE_PLATFORM,
                name=name,
                type=pl_type or "user",
                enabled=True,
                limit_count=limit,
                track_count=track_count,
                account_id=None,
                external_id=ext,
            )
            models.insert_playlist(conn, pl)
        logger.info("添加 Apple 歌单: %s (external_id=%s, id=%s)", name, ext, pid)
        return jsonify({"code": 0, "data": pl.to_dict(), "msg": f"已添加: {name}"})

    # 链接解析按平台分流（QQ disstid / 酷狗 rankid 与网易云 ID 均为纯数字，可共用 int 主键）
    if platform == "qq":
        pid = parse_qq_playlist_id(source)
    elif platform == "kugou":
        # 分享短链 / zlist 长链优先（含 gcid 参数或可展开），
        # 未命中回退 rankid / PC 歌单链接 / 纯数字解析
        parsed = parse_kugou_share(source)
        if parsed:
            pid = parsed["id"]
            # 预写 specialid/合成 id → gcid 缓存：详情拉取与每日同步直接命中
            register_gcid(pid, parsed["gcid"])
        else:
            pid = parse_kugou_playlist_id(source)
    else:
        pid = parse_playlist_id(source)
    if pid is None:
        return jsonify({"code": 1, "msg": "无法解析歌单 ID，请检查输入"})

    # 检查是否已存在（同平台同 ID 视为重复）；按纯主键维度取行，
    # 同 ID 已被另一平台占用时给出明确提示而非 commit 时 IntegrityError 500
    existing_any = get_playlist(pid)
    if existing_any:
        if existing_any.platform == platform:
            return jsonify({"code": 1, "msg": f"歌单已存在: {existing_any.name}"})
        return jsonify({"code": 1,
                        "msg": f"ID {pid} 已被平台「{PLATFORM_NAMES.get(existing_any.platform, existing_any.platform)}」的歌单占用"}), 400

    # 拉取歌单信息确认有效
    try:
        # 传了 account_id 用该账号 Cookie 拉详情（私密歌单仅账号可见）；
        # 未传维持原「添加歌单」弹窗行为（平台默认账号）
        client = (_create_client(cookie=add_account.cookie, platform=platform)
                  if add_account else _get_client(platform))
        detail = client.get_playlist_detail(pid, limit=1)
        if not detail:
            # QQ 榜单（pid<10000，判据来源 qq/client.py get_playlist_detail
            # 分流规则，两处须保持同步）区分「非歌曲类榜单」与真无效 ID：
            # 专辑/有声/MV 类榜单上游详情顶层 songs 恒为空，是产品层不支持
            # 而非 Cookie/ID 问题，给明确文案避免误导排查
            if platform == "qq" and pid < 10000:
                meta = client.get_toplist_meta(pid)
                if meta.get("exists") and not meta.get("has_songs"):
                    return jsonify({"code": 1, "msg":
                        f"「{meta.get('name') or pid}」为专辑/非歌曲类榜单，"
                        "无歌曲列表，无法添加"})
            if platform == "kugou":
                # 中性文案：不暴露 gcid 内部术语，兼容「歌单失效/空歌单/私密」
                return jsonify({"code": 1, "msg":
                    f"酷狗歌单 {pid} 暂无法获取内容（歌单可能已失效或为空），"
                    "可在酷狗网页版打开确认后重试"})
            return jsonify({"code": 1, "msg": "无法获取歌单信息，请检查 ID 或 Cookie"})
        # 上游歌单名为空（键存在值为 null）时不再回落 str(pid)：Playlist.name 是
        # nullable=False，"18398083374" 这种无名记录同样是脏数据，明确拒绝更一致
        name = detail.get("name")
        if not (name or "").strip():
            return jsonify({"code": 1, "msg": "上游返回歌单信息为空"}), 200
        track_count = detail.get("track_count", 0)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)})
    except Exception as e:
        return jsonify({"code": 1, "msg": f"获取歌单信息失败: {e}"})

    pl = Playlist(
        id=pid,
        platform=platform,
        name=name,
        type=pl_type,
        enabled=True,
        limit_count=limit,
        track_count=track_count,
        account_id=add_account.id if add_account else None,
    )
    models.create_playlist(pl)
    logger.info("添加歌单: %s (id=%s)", name, pid)
    return jsonify({"code": 0, "data": pl.to_dict(), "msg": f"已添加: {name}"})


def _add_apple_library_playlist(am, ext: str, pl_type: str, limit: int):
    """添加 Apple 媒体库歌单（0.11.0 R3-6）

    必存字段三件套（缺一即缺陷）：
    - ``external_id`` = ``p.`` 原始 ID（「已添加」判定键）
    - ``catalog_ref`` = catalog ID 或下载 URL（**下载链路实际使用**）
    - ``type`` = ``playlist_kind``（区分有无 catalog 对应物）

    ``favorites`` 类（喜爱歌曲）**无 catalog 对应物**，入库时必须判定并给出
    可区分提示，不得静默入库为可下载歌单。
    """
    try:
        client = am.client()
        # 从媒体库列表里定位该 p. 条目，取 catalog_ref 与 playlist_kind
        entry = _find_apple_library_item(client, ext)
    except AmdlError as e:
        return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
    except Exception as e:
        logger.exception("读取 Apple 媒体库歌单信息失败: %s", e)
        return jsonify({"code": 1, "msg": f"获取歌单信息失败: {e}"})
    if entry is None:
        return jsonify({"code": 1,
                        "msg": "媒体库中未找到该歌单，请先在账号页触发媒体库同步"})

    kind = playlist_kind_of(entry)
    catalog_ref = catalog_ref_of(entry)
    name = str(entry.get("name") or "").strip()
    if not name:
        return jsonify({"code": 1, "msg": "上游返回歌单信息为空"}), 200
    # favorites 类（不可删除且无 catalog ID）→ 明确拒绝，不静默入库
    if kind in NO_CATALOG_KINDS or not catalog_ref:
        return jsonify({"code": 1, "msg":
            f"「{name}」没有对应的目录歌单（类型：{_apple_kind_text(kind)}），"
            "无法作为可下载歌单添加"})
    track_count = _safe_int(entry.get("track_count"), 0, lo=0)
    with db_conn(write=True) as conn:
        pid = allocate_apple_playlist_id(conn)
        pl = Playlist(
            id=pid,
            platform=APPLE_PLATFORM,
            name=name,
            # type 列复用承载歌单类型标记（R3-6）：favorites/own/editorial/
            # replay/shared 五个值均不等于 official，前端渲染为「自定义」
            type=kind,
            enabled=True,
            limit_count=limit,
            track_count=track_count,
            account_id=None,
            external_id=ext,
            catalog_ref=catalog_ref,
        )
        models.insert_playlist(conn, pl)
    logger.info("添加 Apple 媒体库歌单: %s (p=%s, kind=%s, catalog_ref=%s, id=%s)",
                name, ext, kind, catalog_ref, pid)
    return jsonify({"code": 0, "data": pl.to_dict(),
                    "msg": f"已添加: {name}（{_apple_kind_text(kind)}）"})


def _apple_kind_text(kind: str) -> str:
    """歌单类型的中文文案（仅用于提示）"""
    return {"favorites": "喜爱歌曲", "own": "自建歌单", "editorial": "编辑精选",
            "replay": "年度回顾", "shared": "他人分享"}.get(kind, kind or "未知")


def _find_apple_library_item(client, ext: str):
    """在媒体库歌单列表中定位指定 p. ID 的条目（分页遍历，上限内）"""
    offset = 0
    limit = 200
    for _ in range(_USER_PLAYLIST_MAX_PAGES):
        page = client.list_apple_library("playlists", limit=limit, offset=offset,
                                         sort="added") or {}
        batch = page.get("items")
        batch = batch if isinstance(batch, list) else []
        for raw in batch:
            if isinstance(raw, dict) and str(raw.get("id") or "").strip() == ext:
                return raw
        total = _safe_int(page.get("total"), 0, lo=0)
        if not batch or len(batch) < limit or (total and offset + limit >= total):
            break
        offset += limit
    return None


@api_bp.route("/playlists/<int:pid>", methods=["PUT"])
def update_playlist(pid: int):
    """更新歌单设置（enabled / limit_count / name）"""
    # platform 优先从 body 取、缺失回退 query（向后兼容，老脚本不传 platform
    # 仍按原逻辑 Playlist.query.get(pid)），避免同 ID 跨平台歌单混淆。
    # 统一走 _json_body()（silent=True + isinstance 归一）：原
    # request.get_json(force=True) 在空体/非法 JSON 时抛 BadRequest，
    # Flask 返回 HTML 400 页，前端 resp.json() 抛 SyntaxError
    body = _json_body()
    platform = (body.get("platform") or request.args.get("platform") or "").strip()
    pl = (get_playlist_by_platform(pid, platform)
          if platform else get_playlist(pid))
    if not pl:
        return jsonify({"code": 1, "msg": "歌单不存在"})
    if getattr(pl, "type", "") == "import":
        return jsonify({"code": 1, "msg": "导入批次虚拟歌单不可修改，请在导入批次页面操作"}), 400

    # 统一用 body（非 dict 时为空 dict），避免 data 为 list/标量时下标或 .get 崩 500
    changes: dict = {}
    if "enabled" in body:
        changes["enabled"] = bool(body["enabled"])
    if "limit_count" in body:
        changes["limit_count"] = _safe_int(body["limit_count"], pl.limit_count, lo=1, hi=9999)
    if "name" in body:
        # 拒绝空/None：Playlist.name 是 NOT NULL，None 会抛 IntegrityError 500
        new_name = (body.get("name") or "").strip()
        if not new_name:
            return jsonify({"code": 1, "msg": "歌单名不能为空"})
        changes["name"] = new_name
    if changes:
        with db_conn(write=True) as conn:
            models.update_playlist(conn, pid, **changes)
        for k, v in changes.items():
            setattr(pl, k, v)
    return jsonify({"code": 0, "data": pl.to_dict()})


@api_bp.route("/playlists/<int:pid>", methods=["DELETE"])
def delete_playlist(pid: int):
    """取消关注歌单（不删除已下载的歌曲记录）"""
    # DELETE 无 body，platform 从 query 取；缺失时回退纯主键查询（向后兼容）
    platform = request.args.get("platform", "").strip()
    pl = (get_playlist_by_platform(pid, platform)
          if platform else get_playlist(pid))
    if not pl:
        return jsonify({"code": 1, "msg": "歌单不存在"})
    if getattr(pl, "type", "") == "import":
        return jsonify({"code": 1, "msg": "导入批次虚拟歌单请在导入批次页面删除"}), 400
    name = pl.name
    with db_conn(write=True) as conn:
        models.delete_playlist(conn, pid)
    logger.info("删除歌单: %s (id=%s)", name, pid)
    return jsonify({"code": 0, "msg": f"已删除: {name}"})


# ======================================================================
# 同步
# ======================================================================
@api_bp.route("/sync/<int:pid>", methods=["POST"])
def sync_playlist(pid: int):
    """立即同步某个歌单"""
    pl = get_playlist(pid)
    if not pl:
        return jsonify({"code": 1, "msg": "歌单不存在"})
    if getattr(pl, "type", "") == "import":
        return jsonify({"code": 1, "msg": "导入批次虚拟歌单不支持同步，请到导入批次页面查看"}), 400
    tm = _get_task_manager()
    errors: list = []
    # 兜底为业务错误码：上游/解析层意外异常时前端能正常提示，而不是弹 HTML 报错页
    try:
        count = tm.sync_playlist(pid, errors=errors)
    except SyncBusyError:
        # 互斥拒绝：前端按「稍后再试」提示，不再叠加第二个并发同步
        return jsonify({"code": 1, "msg": "该歌单正在同步中，请稍后再试"})
    except Exception as e:
        logger.exception("同步歌单 %s 失败: %s", pid, e)
        return jsonify({"code": 1, "msg": f"同步失败: {e}"}), 200
    if errors:
        # 上游无响应/歌单不存在：不得再报「已加入 0 首新歌」的成功
        name, reason = errors[0]
        return jsonify({"code": 1, "msg": f"歌单「{name}」同步失败：{reason}"})
    return jsonify({"code": 0, "msg": f"已加入 {count} 首新歌到下载队列"})


@api_bp.route("/sync-all", methods=["POST"])
def sync_all():
    """同步所有已启用的歌单"""
    tm = _get_task_manager()
    errors: list = []
    skipped_busy: list = []
    try:
        count = tm.sync_all(errors=errors, skipped_busy=skipped_busy)
    except Exception as e:
        logger.exception("同步全部歌单失败: %s", e)
        return jsonify({"code": 1, "msg": f"同步失败: {e}"}), 200
    if errors or skipped_busy:
        # 部分失败仍按 code 1 返回，但保留已入队数量，避免把部分成功报成完全失败
        parts = [f"已加入 {count} 首新歌"]
        if errors:
            names = "、".join(name for name, _reason in errors)
            parts.append(f"{len(errors)} 个歌单失败：{names}")
        if skipped_busy:
            parts.append(f"{len(skipped_busy)} 个歌单正在同步中已跳过：{'、'.join(skipped_busy)}")
        return jsonify({"code": 1, "msg": "；".join(parts)})
    return jsonify({"code": 0, "msg": f"已加入 {count} 首新歌到下载队列"})


# ======================================================================
# 下载历史
# ======================================================================
@api_bp.route("/songs")
def get_songs():
    """分页查询下载历史

    数据源改为 download_tasks 表（支持同一首歌在多个歌单多条记录）。
    通过 LEFT JOIN songs 表补充文件信息（file_path/file_size/quality）。

    参数：
        page (默认 1)
        per_page (默认 20)
        status (可选: success/failed/skipped)
        keyword (可选: 搜索歌名/歌手)
    """
    # page 上限同 /api/tasks：offset 超 int64 会让 sqlite3 抛 OverflowError
    page = _safe_int(request.args.get("page", 1), 1, lo=1, hi=100000)
    per_page = _safe_int(request.args.get("per_page", 20), 20, lo=1, hi=500)
    status = request.args.get("status", "")
    keyword = request.args.get("keyword", "").strip()

    # download_tasks.status: done/skipped/failed/pending/downloading/paused
    # 前端筛选 status: success/failed/skipped
    # 映射：success → done, skipped → skipped, failed → failed
    # 注意：无筛选时不按状态过滤，因此在途任务（pending/downloading/paused）
    # 也会出现在下载历史「全部」视图，display_status 原样为 paused
    # JOIN 补 platform 条件：两平台并存后防止跨平台 song_id 撞号导致文件信息张冠李戴
    # 白名单映射：未列出的值显式 400，避免 "?status=pending" 这类未知值
    # 静默不进入任何分支 → 返回全部记录，与调用方语义正好相反
    status_map = {"success": "done", "skipped": "skipped", "failed": "failed"}
    mapped_status = None
    if status:
        mapped_status = status_map.get(status)
        if mapped_status is None:
            return jsonify({"code": 1,
                            "msg": f"无效的 status 参数: {status}"
                                   f"（可选: success/skipped/failed）"}), 400

    # COUNT 与 SELECT 在同一 db_conn() 内 BEGIN DEFERRED，保证同一读快照
    total, rows = models.query_history_page(mapped_status, keyword, page, per_page)

    data = []
    for row in rows:
        task = models._row_to(DownloadTask, row)
        # 状态映射回前端：done → success
        display_status = "success" if task.status == "done" else task.status
        # 获取平台信息：JOIN 条件已含 t.platform = s.platform，故 song 侧平台与
        # task 侧恒等；task.platform 为空串时同样回落 netease（与原逻辑等价）
        platform = task.platform or "netease"
        data.append({
            "id": task.song_id,
            "pk": task.pk,
            "platform": platform,
            "platform_name": PLATFORM_NAMES.get(platform, platform),
            "name": task.song_name,
            "artists": task.artists,
            "album": row["s_album"] or "",
            "duration_ms": row["s_duration_ms"] if row["s_duration_ms"] is not None else 0,
            "quality": row["s_quality"] or "",
            "file_path": row["s_file_path"] or "",
            "file_size": row["s_file_size"] if row["s_file_size"] is not None else 0,
            "playlist_id": task.playlist_id,
            "playlist_name": task.playlist_name,
            "downloaded_at": task.updated_at.strftime("%Y-%m-%d %H:%M:%S") if task.updated_at else None,
            "status": display_status,
            "error_msg": task.error_msg,
            "account_id": task.account_id,
        })

    # total==0 时 pages=0（与原 paginate().pages 一致）
    pages = (total + per_page - 1) // per_page if total else 0
    return jsonify({
        "code": 0,
        "data": data,
        "total": total,
        "pages": pages,
        "page": page,
    })


@api_bp.route("/songs/failed", methods=["DELETE"])
def delete_all_failed_songs():
    """清除所有下载失败记录（download_tasks + songs 两表）

    失败记录不涉及 pending/downloading 任务，无竞态风险；
    失败记录无本地音乐文件，无需处理文件删除。
    清除后该歌曲可重新下载（songs 表 failed 去重记录已删）。
    """
    # 同一事务内两条 DELETE：用 cur.rowcount 分别取数量（返回文案不变）
    with db_conn(write=True) as conn:
        task_count = models.delete_failed_tasks(conn)
        song_count = models.delete_failed_songs(conn)
    logger.info("批量清除失败记录: tasks=%d, songs=%d", task_count, song_count)
    return jsonify({
        "code": 0,
        "msg": f"已清除 {task_count} 条失败记录",
        "task_count": task_count,
        "song_count": song_count,
    })


def _delete_song_record(pk: int, delete_file: bool) -> tuple[bool, str]:
    """删除单条下载记录，返回 (是否成功, 提示文案)

    0.11.0（R1-9/R1-10）：下载历史页对在途记录不再硬阻断，改为路由到任务删除语义。
    **判定顺序硬约束**：
    1. **先**判定本行（按 pk）是否为在途状态 → 是则走任务删除语义；
    2. **再**（本行为终态时）查同 (song_id, platform) 是否另有在途任务
       → 有则维持现状阻断。

    顺序不可颠倒：若先查 ``find_active_task``（按 song_id + platform，不限 pk），
    在途记录本身会被误判为「同歌曲另有在途」而走错分支。
    """
    task = models.get_task(pk)
    if not task:
        return False, "记录不存在"

    # ---- ① 先判本行（按 pk）是否为在途状态 ----
    if task.status in ACTIVE_TASK_STATUSES:
        # 删除在途记录本身 = 走任务删除语义（等价任务页删除）：
        # 不触碰 songs 表；delete_file 对在途记录无意义（尚无成品文件），
        # 忽略该参数并在提示中说明（R1-10）
        tm = _get_task_manager()
        ok, msg = tm.delete_task(pk)
        if not ok:
            return False, msg
        tail = "（在途记录无成品文件，已忽略「同时删除文件」）" if delete_file else ""
        logger.info("下载历史删除在途记录: pk=%s (原状态 %s)", pk, task.status)
        return True, "已删除在途任务" + tail

    # ---- ② 本行为终态时，才查同歌曲是否另有在途任务 ----
    # 维持现状阻断：级联模式（delete_file=1）会删掉进行中的任务行，
    # 与 worker 竞态——这正是既有阻断的存在理由（R1-10）
    active = models.find_active_task(task.song_id, task.platform)
    if active:
        # 按实际状态区分提示：paused 任务并非"正在下载"，
        # 笼统说"正在下载中"会让用户困惑该去哪里处理
        if active.status == "paused":
            return False, "该歌曲存在已暂停的下载任务，请先在「下载任务」中继续或删除后再删除记录"
        return False, "该歌曲正在下载中，请等待完成后再删除"

    song = get_song(task.song_id, task.platform)

    if delete_file:

        # 先删文件（失败则整体中断，数据库不动）
        file_msg = ""
        if not song or not song.file_path:
            file_msg = "（无关联音乐文件）"
        else:
            ok, err = _delete_song_file(song.file_path)
            if err:
                return False, f"删除音乐文件失败：{err}，记录未删除"
            file_msg = "和音乐文件" if ok else "（音乐文件已不存在）"

        # 级联删除：该歌曲在所有歌单的关联任务记录 + songs 表记录（同一事务）
        log_ctx = (task.artists, task.song_name, task.song_id, task.platform)
        with db_conn(write=True) as conn:
            deleted_rows = models.delete_tasks_by_song(conn, task.song_id, task.platform)
            if song:
                models.delete_song(conn, task.song_id, task.platform)

        logger.info("级联删除下载记录: pk=%s %s - %s (song_id=%s, platform=%s, 共%d条, 删文件=%s)",
                    pk, *log_ctx, deleted_rows, delete_file)
        return True, f"已删除 {deleted_rows} 条关联记录{file_msg}"

    # ---- 仅删除记录：单条删除 ----

    # 是否还有其他 done 任务引用同一首歌（多歌单场景）
    with db_conn() as conn:
        other_done = conn.execute(
            "SELECT 1 FROM download_tasks WHERE pk != ? AND song_id = ? "
            "AND platform = ? AND status = 'done' LIMIT 1",
            (pk, task.song_id, task.platform),
        ).fetchone() is not None

    # 清理 songs 记录：
    # - 无其他 done 任务引用：success/failed 记录一并删除（方案 A 核心，
    #   删除后 download_single_song 等去重查询不再命中，可重新下载）
    # - 仍有其他 done 任务引用：保留 success 记录（其他历史行的
    #   file_path/quality 靠它 JOIN 补充），仅清理 failed 记录
    drop_song = bool(song) and (not other_done or song.status != "success")
    # 日志字段需在删行前取出（原注释：commit 后对象过期）
    log_ctx = (task.artists, task.song_name, task.song_id, task.platform)
    with db_conn(write=True) as conn:
        models.delete_task(conn, pk)
        if drop_song:
            models.delete_song(conn, task.song_id, task.platform)

    logger.info("删除下载记录: pk=%s %s - %s (song_id=%s, platform=%s)",
                pk, *log_ctx)
    return True, "已删除"


@api_bp.route("/songs/<int:pk>", methods=["DELETE"])
def delete_song(pk: int):
    """删除下载记录（按 download_tasks.pk 删除）

    可选 query 参数：
        delete_file=1  同时删除本地音乐文件，并级联删除该歌曲在所有歌单的关联记录

    行为说明：
    - 仅删记录：删除该条 download_tasks 记录；若该歌曲 (song_id, platform)
      没有其他 done 任务引用，则一并删除 songs 表记录，使重新下载不再被
      "已下载"去重拦截；
    - delete_file=1：先删本地文件，再级联删除同 (song_id, platform) 的所有
      download_tasks 记录（done/failed/skipped）及 songs 表记录；
      文件删除失败则整体中断，数据库不动。
    - 两种模式均要求该歌曲无未结束任务（pending/downloading/paused），避免与
      下载中的 worker 竞态（任务行/Song 行被删后 worker 状态更新落空）。
    """
    delete_file = request.args.get("delete_file") in ("1", "true", "True")
    ok, msg = _delete_song_record(pk, delete_file)
    return jsonify({"code": 0 if ok else 1, "msg": msg})


# 批量操作单次请求的 pk 上限：与 /api/songs 的 per_page 上限（500）一致
_BATCH_PKS_MAX = 500
# 失败明细回报条数上限（仅用于前端提示，不改变统计值）
_BATCH_DETAIL_MAX = 20


def _normalize_pks(raw) -> tuple[list[int] | None, str, int]:
    """归一批量操作的 pks 参数（整型归一 + 去重保序 + 上限截断）

    Returns:
        (pks, err_msg, http_status)。pks 非 None 表示校验通过；
        err_msg 非空时按 http_status 返回（非数组 400，空选择 200+code 1）
    """
    if not isinstance(raw, list):
        return None, "pks 必须为数组", 400
    out: list[int] = []
    seen: set[int] = set()
    for p in raw:
        n = _safe_int(p, 0)
        if n <= 0 or n in seen:
            continue
        seen.add(n)
        out.append(n)
    if not out:
        return None, "未选择任何记录", 200
    if len(out) > _BATCH_PKS_MAX:
        logger.warning("批量操作超过上限 %d 条，已截断（原 %d 条）",
                       _BATCH_PKS_MAX, len(out))
        out = out[:_BATCH_PKS_MAX]
    return out, "", 200


def _load_task_song_map(pks: list[int]) -> dict[int, tuple[str, str]]:
    """一次读连接批量取 pk → (song_id, platform)（不存在的 pk 不在结果中）"""
    ph = ", ".join("?" * len(pks))
    with db_conn() as conn:
        rows = conn.execute(
            f"SELECT pk, song_id, platform FROM download_tasks WHERE pk IN ({ph})",
            pks,
        ).fetchall()
    return {r["pk"]: (r["song_id"], r["platform"] or "netease") for r in rows}


@api_bp.route("/songs/batch-delete", methods=["POST"])
def batch_delete_songs():
    """批量删除选中的下载历史记录

    请求体：{"pks": [1,2,3], "delete_file": false}
    返回：{"code":0, "msg": "...", "data": {"deleted": N, "failed": M, "details": [...]}}
    """
    data = _json_body()
    pks, err, status = _normalize_pks(data.get("pks"))
    if pks is None:
        return jsonify({"code": 1, "msg": err}), status

    delete_file = bool(data.get("delete_file"))

    # delete_file=true 时删文件分支会级联删除该歌的全部任务行，
    # 同歌的后续 pk 必然返回「记录不存在」⇒ 先按 (song_id, platform) 去重，
    # 每首歌只调用一次，避免把正常级联计为失败
    targets = pks
    if delete_file:
        song_map = _load_task_song_map(pks)
        seen_songs: set[tuple[str, str]] = set()
        targets = []
        for pk in pks:
            key = song_map.get(pk)
            if key is None:
                # 记录本就不存在：交给单条删除如实计为失败
                targets.append(pk)
                continue
            if key in seen_songs:
                continue
            seen_songs.add(key)
            targets.append(pk)

    deleted = 0
    failed = 0
    details: list[dict] = []
    for pk in targets:
        ok, msg = _delete_song_record(pk, delete_file)
        if ok:
            deleted += 1
        else:
            failed += 1
            if len(details) < _BATCH_DETAIL_MAX:
                details.append({"pk": pk, "msg": msg})

    logger.info("批量删除下载记录: 请求 %d 条（去重后 %d），成功 %d，失败 %d，删文件=%s",
                len(pks), len(targets), deleted, failed, delete_file)
    # 部分失败仍返回 code:0：前端 api() 对 code≠0 抛错，提示文案以 data.failed 为准
    # 删文件分支的 deleted 是「去重后的歌曲数」（每首歌只级联删一次），
    # 文案用歌曲口径，避免与弹窗的「已选中 N 条记录」对不上
    if delete_file:
        msg = f"成功删除{deleted} 首歌曲的记录，失败{failed} 条"
    else:
        msg = f"成功删除{deleted} 条记录，失败{failed} 条"
    return jsonify({
        "code": 0,
        "msg": msg,
        "data": {"deleted": deleted, "failed": failed, "details": details},
    })


@api_bp.route("/songs/redownload", methods=["POST"])
def redownload_songs():
    """批量重新下载选中的下载历史记录

    请求体：{"pks": [1,2,3], "delete_file": false}
    返回：{"code":0, "msg": "...", "data": {"enqueued": N, "skipped_active": M,
                                          "missing": K, "file_failed": J, "file_details": [...]}}
    """
    data = _json_body()
    pks, err, status = _normalize_pks(data.get("pks"))
    if pks is None:
        return jsonify({"code": 1, "msg": err}), status

    delete_file = bool(data.get("delete_file"))

    # delete_file=true 时只删文件、不删行（行由 redownload 删除并重新入队）：
    # 单次请求完成，不走「先 batch-delete 再 redownload」两步——前者的删文件
    # 分支会级联删除任务行，后一步将找不到任何记录
    file_failed = 0
    file_details: list[dict] = []
    # 删文件前预检拦下的记录数（存在在途任务，文件不删、也不入队）
    pre_skipped = 0
    targets = pks
    if delete_file:
        targets = []
        for pk in pks:
            task = models.get_task(pk)
            if not task:
                # 记录不存在：留给 redownload 计入 missing
                targets.append(pk)
                continue
            # 预检在途任务：该歌存在未结束任务时 redownload 必然跳过它，若仍先删
            # 文件就会落得「文件已删、记录仍在、没有重下任务」的数据损失。
            # 残留窗口：预检与 redownload 锁内复检之间若有新任务入队，redownload
            # 仍会跳过该歌，此时文件已删——概率极低，彻底消除需把删文件下沉到
            # redownload 的同一写事务（改动面更大，本次按预检方案处理）
            plat = task.platform or "netease"
            if models.find_active_task(task.song_id, plat):
                pre_skipped += 1
                continue
            song = get_song(task.song_id, plat)
            # 失败记录无 file_path（或文件本就不存在）时视为无需删文件
            if song and song.file_path:
                _ok, file_err = _delete_song_file(song.file_path)
                if file_err:
                    file_failed += 1
                    if len(file_details) < _BATCH_DETAIL_MAX:
                        file_details.append({"pk": pk, "msg": file_err})
                    continue
            targets.append(pk)

    result = _get_task_manager().redownload(targets)
    # enqueued 按歌曲计（同歌多条记录只入队一条），skipped_active / missing 按记录计
    enqueued = result.get("enqueued", 0)
    skipped_active = result.get("skipped_active", 0) + pre_skipped
    missing = result.get("missing", 0)

    if enqueued > 0:
        msg = f"已重新加入{enqueued} 首到下载队列"
        if file_failed > 0:
            msg += f"；{file_failed} 条因文件删除失败未重新下载"
        if skipped_active > 0:
            tail = "未删除文件也未重新下载" if delete_file else "未重新下载"
            msg += f"；{skipped_active} 条存在未完成的下载任务，{tail}"
    elif file_failed > 0:
        msg = "本地文件删除失败，未重新下载"
    elif skipped_active > 0:
        msg = ("选中的记录存在未完成的下载任务，未删除文件，无法重新下载"
               if delete_file
               else "选中的记录存在未完成的下载任务，无法重新下载")
    else:
        msg = "没有可重新下载的记录"

    return jsonify({
        "code": 0,
        "msg": msg,
        "data": {
            "enqueued": enqueued,
            "skipped_active": skipped_active,
            "missing": missing,
            "file_failed": file_failed,
            "file_details": file_details,
        },
    })


def _output_dir_base() -> Path:
    """相对 output_dir 的基准目录（冻结态 = exe 所在目录；源码态 = code 根）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # api.py 位于 webapp/routes/，项目根为上上级目录
    return Path(__file__).resolve().parent.parent.parent


def _resolve_output_dir(output_dir: str | None = None, *,
                        create_default: bool = False):
    """解析有效下载目录（委托 core.paths 统一解析器，返回 OutputDir）。

    ``output_dir`` 为 None 时读取当前配置；配置目录不存在/非目录时回退
    默认下载目录。只读场景默认 ``create_default=False``，不产生建目录副作用。
    """
    if output_dir is None:
        output_dir = Setting.get("output_dir", "downloads")
    return _paths_resolve_output_dir(output_dir, _output_dir_base(),
                                     create_default=create_default)


def _resolve_candidate_output_dir(output_dir: str) -> Path:
    """解析保存设置时的候选目录（不回退：候选目录不可用需拒绝保存）。"""
    p = Path(output_dir)
    if not p.is_absolute():
        p = _output_dir_base() / output_dir
    return p.resolve()


# 保存配置时下载目录读写校验的统一提示（前端直接 toast 展示）
_OUTPUT_DIR_PERM_MSG = "当前设置下载目录无读写权限，请检查"


def _check_output_dir_writable(output_dir: str) -> str:
    """校验候选下载目录可用（仅当保存配置且 output_dir 被修改时调用）

    权限判定不能依赖 os.access（Windows 只检查只读属性、不检查 ACL），
    改为实际创建目录并写入/读回探针文件，结果与 worker 运行时一致。
    清理探针失败不作为权限判定依据（Windows 下杀毒/索引器瞬时占用会
    导致删除报错，不应误拦保存）。
    与 core.paths.probe_writable（启动自愈使用）为独立实现，语义须长期
    保持一致（docstring 互标 + 一致性用例）。

    Returns:
        空串表示通过；否则返回用户可见错误提示
    """
    path = _resolve_candidate_output_dir(output_dir)
    tmp = None
    try:
        path.mkdir(parents=True, exist_ok=True)
        if not path.is_dir():
            return _OUTPUT_DIR_PERM_MSG
        fd, tmp = tempfile.mkstemp(prefix=".deen_rw_", dir=str(path))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("ok")
        with open(tmp, "r", encoding="utf-8") as f:
            if f.read() != "ok":
                return _OUTPUT_DIR_PERM_MSG
    except (OSError, ValueError) as e:
        logger.warning("下载目录读写校验未通过: %s (%s)", path, e)
        return _OUTPUT_DIR_PERM_MSG
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError as e:
                logger.warning("下载目录探针文件清理失败: %s (%s)", tmp, e)
    return ""


def _delete_song_file(file_path: str) -> tuple[bool, str]:
    """删除本地音乐文件

    Returns:
        (是否实际删除了文件, 错误信息)。err 非空表示不应继续删库。
        文件本来就不存在时返回 (False, "")，视为可继续删库。
    """
    try:
        path = Path(file_path).resolve()
    except (OSError, ValueError) as e:
        return False, f"无效的文件路径（{e}）"

    # 安全校验：只允许删除下载目录内的文件，防止误删任意路径。
    # 回退态下生效目录与配置目录可能不同，两者均由配置派生，任一命中即放行
    out = _resolve_output_dir()
    if not any(path.is_relative_to(d) for d in (out.path, out.configured)):
        return False, "文件不在下载目录内，为安全起见未删除"

    if not path.exists():
        return False, ""

    try:
        path.unlink()
        return True, ""
    except OSError as e:
        # Windows 下文件被占用（如正在播放）会走到这里
        logger.warning("删除音乐文件失败: %s (%s)", path, e)
        return False, str(e)


# ======================================================================
# 重试
# ======================================================================
@api_bp.route("/retry", methods=["POST"])
def retry_failed():
    """重试失败的歌曲

    请求体：
        {"song_ids": [1,2,3]}  指定重试
        {"song_ids": [1,2,3], "platform": "netease"}  指定平台重试
        {} 或 {"song_ids": null}  全部重试
    不传 platform 时行为与旧版一致（全部平台）；传 platform 时仅重试该平台
    （Song 为 (id, platform) 复合主键，同 id 双平台并存时避免误重试）
    """
    data = _json_body()
    song_ids = data.get("song_ids")
    platform = (data.get("platform") or "").strip() or None
    tm = _get_task_manager()
    count = tm.retry_failed(song_ids, platform)
    if count == 0:
        return jsonify({"code": 0, "msg": "没有需要重试的歌曲"})
    return jsonify({"code": 0, "msg": f"已加入 {count} 首到重试队列"})


# ======================================================================
# 任务进度
# ======================================================================
@api_bp.route("/tasks")
def get_tasks():
    """分页获取在途任务（pending + downloading + paused）

    参数：
        page (默认 1)
        per_page (默认 50，上限 200)
        status (可选: pending/downloading/paused；非法值 400)

    响应：
        data     当前页任务（含 account_name），排序为「下载中置顶 + created_at + pk」
        total    过滤后的记录数；pages / page / per_page 为分页元信息
        counts   全量在途状态计数（**不随 status 筛选变化**），驱动徽章与批量按钮
        paused_all / has_active  全局标志（保留字段，前端与既有测试依赖）
    """
    # page 必须设上限：offset = (page-1)*per_page 超过 int64 时 sqlite3 抛
    # OverflowError（表现为 500 HTML 页，破坏 JSON 契约）
    page = _safe_int(request.args.get("page", 1), 1, lo=1, hi=100000)
    per_page = _safe_int(request.args.get("per_page", 50), 50, lo=1, hi=200)
    status = (request.args.get("status") or "").strip()
    if status and status not in ACTIVE_TASK_STATUSES:
        return jsonify({"code": 1,
                        "msg": f"无效的 status 参数: {status}"
                               f"（可选: pending/downloading/paused）"}), 400

    total, counts, rows = models.query_active_tasks_page(page, per_page, status or None)
    tm = _get_task_manager()
    pages = (total + per_page - 1) // per_page if total else 0
    return jsonify({
        "code": 0,
        "data": rows,
        "total": total,
        "pages": pages,
        "page": page,
        "per_page": per_page,
        "counts": counts,
        "paused_all": tm.is_globally_paused(),
        # 与 has_runnable_task 等价，但取自同一读快照：少一次建连，且与 counts 自洽
        "has_active": (counts["pending"] + counts["downloading"]) > 0,
    })


@api_bp.route("/tasks/status")
def get_tasks_status():
    """轻量在途状态（全站轮询专用）

    响应体与在途任务数 N 无关（≤1KB），整个请求只建 2 个连接：
    before_request 的 get_user + get_active_task_summary。
    paused_all 取内存态，不建连。
    """
    tm = _get_task_manager()
    counts, has_active, downloading = tm.get_task_summary()
    return jsonify({
        "code": 0,
        "has_active": has_active,
        "paused_all": tm.is_globally_paused(),
        "counts": counts,
        "downloading": downloading,
    })


@api_bp.route("/tasks/<int:pk>/pause", methods=["POST"])
def pause_task(pk: int):
    """暂停指定下载任务"""
    tm = _get_task_manager()
    ok, msg = tm.pause_task(pk)
    return jsonify({"code": 0 if ok else 1, "msg": msg})


@api_bp.route("/tasks/<int:pk>/resume", methods=["POST"])
def resume_task(pk: int):
    """继续（恢复）指定已暂停任务"""
    tm = _get_task_manager()
    ok, msg = tm.resume_task(pk)
    return jsonify({"code": 0 if ok else 1, "msg": msg})


@api_bp.route("/tasks/<int:pk>", methods=["DELETE"])
def delete_task(pk: int):
    """删除指定下载任务

    下载中的任务会被中止，残留 .part 临时文件由 worker 收尾清理。
    注意与 DELETE /api/songs/<pk> 的区别：本接口删的是"任务"，
    不动 songs 表（下载历史记录）。
    """
    tm = _get_task_manager()
    ok, msg = tm.delete_task(pk)
    return jsonify({"code": 0 if ok else 1, "msg": msg})


@api_bp.route("/tasks/pause-all", methods=["POST"])
def pause_all_tasks():
    """暂停全部在途任务"""
    tm = _get_task_manager()
    n = tm.pause_all()
    return jsonify({"code": 0, "msg": f"已暂停 {n} 个任务" if n else "没有可暂停的任务"})


@api_bp.route("/tasks/resume-all", methods=["POST"])
def resume_all_tasks():
    """继续全部已暂停任务"""
    tm = _get_task_manager()
    n = tm.resume_all()
    return jsonify({"code": 0, "msg": f"已继续 {n} 个任务" if n else "没有已暂停的任务"})


@api_bp.route("/tasks/<int:pk>/prioritize", methods=["POST"])
def prioritize_task(pk: int):
    """置顶指定任务（立即开始下载 = 插队，不抢占当前任务）

    仅 `pending` 且非 Apple 任务可置顶；重复置顶幂等（不改变已置顶组的顺序）。
    """
    tm = _get_task_manager()
    ok, msg = tm.prioritize_task(pk)
    return jsonify({"code": 0 if ok else 1, "msg": msg})


@api_bp.route("/tasks/<int:pk>/prioritize", methods=["DELETE"])
def unprioritize_task(pk: int):
    """取消置顶（任务回到队列尾部）"""
    tm = _get_task_manager()
    ok, msg = tm.unprioritize_task(pk)
    return jsonify({"code": 0 if ok else 1, "msg": msg})


@api_bp.route("/tasks/prioritize", methods=["POST"])
def prioritize_tasks():
    """批量置顶

    请求体：{"pks": [1,2,3]}
    复用既有批量 pk 归一（上限 500，超限截断并记警告，不整批拒绝）。
    """
    data = _json_body()
    pks, err, status = _normalize_pks(data.get("pks"))
    if pks is None:
        return jsonify({"code": 1, "msg": err}), status
    tm = _get_task_manager()
    res = tm.prioritize_tasks(pks)
    msg = f"已置顶 {res['ok']} 个任务"
    if res["skipped"]:
        msg += f"，跳过 {res['skipped']} 个"
    return jsonify({"code": 0, "msg": msg, "data": res})


# ======================================================================
# 统计数据
# ======================================================================
@api_bp.route("/stats")
def get_stats():
    """总览页统计数据"""
    today = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    total = models.count_songs()
    success = models.count_songs(status="success")
    failed = models.count_songs(status="failed")
    today_count = models.count_songs(status="success", since=today)
    active_playlists = models.count_playlists(only_enabled=True)
    total_playlists = models.count_playlists()

    # 当前队列数
    pending = models.count_tasks("pending")
    downloading = models.count_tasks("downloading")

    return jsonify({
        "code": 0,
        "data": {
            "total": total,
            "success": success,
            "failed": failed,
            "today": today_count,
            "active_playlists": active_playlists,
            "total_playlists": total_playlists,
            "pending": pending,
            "downloading": downloading,
        }
    })


# ======================================================================
# 设置
# ======================================================================
@api_bp.route("/settings")
def get_settings():
    """获取配置"""
    from models import DEFAULT_SETTINGS
    data = {}
    for key in DEFAULT_SETTINGS:
        data[key] = Setting.get(key, DEFAULT_SETTINGS[key])
    # 平台音质迁移：未单独设置 level_<platform> 时回填旧全局 level，
    # 避免用户在设置页点保存时把旧音质配置静默覆盖为默认值
    legacy_level = Setting.get("level", "exhigh") or "exhigh"
    if legacy_level not in _VALID_LEVELS:
        # 旧档位（如 higher 192k，新 UI 已不支持）迁移到最近的高档位，
        # 避免设置页 select 无此选项显示空白
        legacy_level = "exhigh"
    for p in PLATFORMS:
        if not data.get(f"level_{p}"):
            data[f"level_{p}"] = legacy_level
    # 下载目录实际生效值与回退标记（只读展示，不写库；不创建默认目录）
    out = _resolve_output_dir(create_default=False)
    data["output_dir_effective"] = str(out.path)
    data["output_dir_fallback"] = "true" if out.fallback else "false"
    return jsonify({"code": 0, "data": data})


# 数值型设置项的合法区间（web_port 是 host:port 字符串，刻意不在表内）
_NUMERIC_SETTINGS = {
    "ncm_api_port":             (1024, 65535),
    "qq_api_port":              (1024, 65535),
    "kugou_api_port":           (1024, 65535),
    "apple_api_port":           (1024, 65535),
    "max_retries":              (1, 10),
    "default_playlist_limit":   (1, 9999),
    "hourly_limit_per_account": (0, 10000),
    "sync_jitter":              (0, 3600),
    "apple_timeout_seconds":    (1, 60),
}

# 音质档位设置项（档位值沿用网易云语义）与合法值域
# 三平台共用值域：各平台下拉为其子集（QQ 独有 ogg640，网易云独有
# jyeffect/dolby/vivid/sky，酷狗沿用普通档）；未列出的档位会在保存时
# 被重置为空串，新增档位必须同步补进本表
_LEVEL_SETTINGS = {"level_netease", "level_qq", "level_kugou"}
_VALID_LEVELS = {
    "standard", "exhigh", "lossless", "hires",
    "jymaster", "ogg640", "jyeffect", "dolby", "vivid", "sky",
}

# 自定义 API 服务地址类设置项：下载/同步/账号测试会把全部账号 Cookie 作为
# 请求头发往该地址，保存时必须校验协议与主机名（防指向攻击者服务器窃取 Cookie）
_URL_SETTINGS = {"custom_api_url", "qq_api_base_url", "kugou_api_base_url"}


def _validate_api_url(key: str, value: str) -> str:
    """校验自定义 API URL：非空时必须 http/https 协议且带主机名

    Returns:
        错误提示；空串表示合法
    """
    if key not in _URL_SETTINGS or not value:
        return ""
    from urllib.parse import urlsplit
    try:
        parts = urlsplit(value)
    except ValueError:
        return f"{key} 不是合法的 URL"
    if parts.scheme not in ("http", "https"):
        return f"{key} 仅支持 http/https 协议"
    if not parts.netloc:
        return f"{key} 缺少主机名（形如 http://127.0.0.1:45602）"
    return ""


@api_bp.route("/settings/preview-output", methods=["POST"])
def preview_settings_output():
    """设置页落盘路径预览：直接复用后端路径/文件名渲染与清洗规则，保证预览与实际一致。"""
    data = _json_body()
    path_tpl = str(data.get("path_template") or "{artist}").strip() or "{artist}"
    fn_tpl = str(data.get("filename_template") or "").strip()
    out_dir = str(data.get("output_dir") or "downloads").strip() or "downloads"
    include_album = bool(data.get("filename_include_album", True))
    from core.path_template import render as _render_path, validate as _validate_path
    from core.filename_template import render as _render_fn, validate as _validate_fn
    from core.downloader import build_filename as _build_filename
    samples = [
        {"artist": "周杰伦", "artists": "周杰伦", "album": "叶惠美", "title": "晴天",
         "year": "2003", "platform": "qq", "quality": "lossless", "playlist": "我喜欢的音乐"},
        {"artist": "陈奕迅", "artists": "陈奕迅", "album": "", "title": "十年",
         "year": "2003", "platform": "netease", "quality": "lossless", "playlist": "我喜欢的音乐"},
    ]
    lines = []
    for ctx in samples:
        segs = _render_path(path_tpl, ctx)
        fname = _render_fn(fn_tpl, ctx, "flac")
        if not fname:
            fname = _build_filename(ctx["artists"], ctx["title"], "flac",
                                    ctx["album"] if include_album else "")
        # 分隔符与实际落盘一致：Windows 用 \，其他系统用 /
        sep = "\\" if os.sep == "\\" else "/"
        head = out_dir.replace("/", sep).replace("\\", sep).rstrip(sep)
        parts = [head] + [str(s) for s in segs] + [fname]
        lines.append(sep.join(p for p in parts if p) or fname)
    return jsonify({"code": 0, "data": {
        "lines": lines,
        "path_error": _validate_path(path_tpl),
        "filename_error": _validate_fn(fn_tpl),
    }})


@api_bp.route("/settings", methods=["PUT"])
def save_settings():
    """保存配置（仅管理员：设置全局生效，任何登录用户修改都会影响所有人）

    请求体：key-value 字典，仅更新提交的字段。
    web_port 修改后需重启服务才生效。
    ncm_api_port 修改需在API服务停止状态下进行。
    """
    # msg 在函数入口初始化：收尾拼接（端口提示 / warns）在 for 循环之外，
    # 避免任何提前 return 或循环内引用导致 UnboundLocalError
    msg = "设置已保存"
    err = _require_admin()
    if err:
        return err
    from models import DEFAULT_SETTINGS
    data = _json_body()
    if not isinstance(data, dict):          # 保留原防御（_json_body 已保证 dict，此检查恒真，0 成本）
        return jsonify({"code": 1, "msg": "请求体必须是 JSON 对象"}), 400
    allowed = set(DEFAULT_SETTINGS.keys())

    # 自定义 API URL 校验：非法直接拒绝保存（白名单 keys 之外的 URL 类字段不受影响）
    for key in _URL_SETTINGS:
        if key in data:
            url_err = _validate_api_url(key, str(data[key] or "").strip())
            if url_err:
                return jsonify({"code": 1, "msg": url_err}), 400

    # 端口变化时校验：API服务运行中禁止修改端口（仅当请求体携带该字段时校验，
    # 避免裸 API 部分更新被误拦）
    if "ncm_api_port" in data and str(data["ncm_api_port"]) != Setting.get("ncm_api_port", ""):
        if bridge.get_bridge()._is_alive():
            return jsonify({"code": 1,
                            "msg": "API服务运行中，请先停止服务再修改端口"}), 400
    if "qq_api_port" in data and str(data["qq_api_port"]) != Setting.get("qq_api_port", ""):
        if qq_bridge.get_bridge()._is_alive():
            return jsonify({"code": 1,
                            "msg": "QQ音乐API服务运行中，请先停止服务再修改端口"}), 400
    if "kugou_api_port" in data and str(data["kugou_api_port"]) != Setting.get("kugou_api_port", ""):
        if kugou_bridge.get_bridge()._is_alive():
            return jsonify({"code": 1,
                            "msg": "酷狗音乐API服务运行中，请先停止服务再修改端口"}), 400
    if "apple_api_port" in data and str(data["apple_api_port"]) != Setting.get("apple_api_port", ""):
        if apple_bridge.get_bridge()._is_alive():
            return jsonify({"code": 1,
                            "msg": "Apple Music 服务运行中，请先停止服务再修改端口"}), 400

    # 下载目录校验：仅当提交值与当前值不同时检查新目录可读写（默认目录不变；
    # 未修改时跳过，避免存量不可写目录阻断其它设置项的保存）。必须在任何
    # Setting.set 之前执行，校验失败时不落库任何字段。
    if "output_dir" in data:
        cur_out = Setting.get("output_dir", DEFAULT_SETTINGS["output_dir"])
        new_out = str(data.get("output_dir") or "").strip()
        if new_out != str(cur_out or "").strip():
            out_err = _check_output_dir_writable(new_out)
            if out_err:
                return jsonify({"code": 1, "msg": out_err}), 400

    # 分类路径模板校验：非法直接 400 拒绝且不落库任何字段（不静默重置）；
    # 必须在任何 Setting.set 之前执行
    if "path_template" in data:
        from core.path_template import validate as _validate_path_template
        tpl_val = str(data.get("path_template") or "").strip()
        tpl_err = _validate_path_template(tpl_val)
        if tpl_err:
            return jsonify({"code": 1, "msg": tpl_err}), 400

    # 同名文件处理策略：只接受 smart / overwrite / stop
    if "existing_file_policy" in data:
        _pol = str(data.get("existing_file_policy") or "").strip().lower()
        if _pol not in ("smart", "overwrite", "stop"):
            return jsonify({"code": 1, "msg": "同名文件处理策略不合法（仅支持 smart / overwrite / stop）"}), 400

    # 旧开关与新策略冲突校验：existing_file_policy 为唯一权威，overwrite_existing
    # 仅在策略未设置时作迁移期回退。请求触及两者之一且组合矛盾时拒绝保存，
    # 避免 stop / smart 被旧开关静默旁路成"直接覆盖"。必须在任何 Setting.set 之前。
    if "overwrite_existing" in data or "existing_file_policy" in data:
        _ow = str(data.get("overwrite_existing",
                           Setting.get("overwrite_existing", "false")) or "").strip().lower()
        _pol_eff = str(data.get("existing_file_policy",
                                Setting.get("existing_file_policy", "")) or "").strip().lower()
        if _ow == "true" and _pol_eff and _pol_eff != "overwrite":
            return jsonify({"code": 1, "msg": "「同名文件已存在时覆盖重新下载（旧开关）」与"
                            "同名文件处理策略冲突：请取消旧开关，或把策略改为「一律覆盖重下」"}), 400

    # 文件名模板校验：与路径模板同理，非法直接 400 拒绝且不落库任何字段
    if "filename_template" in data:
        from core.filename_template import validate as _validate_filename_template
        fn_val = str(data.get("filename_template") or "").strip()
        fn_err = _validate_filename_template(fn_val)
        if fn_err:
            return jsonify({"code": 1, "msg": fn_err}), 400

    port_changed = False
    warns = []
    for key, value in data.items():
        if key not in allowed:
            continue
        if key in _NUMERIC_SETTINGS:
            lo, hi = _NUMERIC_SETTINGS[key]
            try:
                n = int(str(value).strip())
            except (TypeError, ValueError):
                n = int(DEFAULT_SETTINGS[key])
                warns.append(f"{key} 已回退为默认值 {n}")
            if n < lo:
                n = lo
                warns.append(f"{key} 已钳制到下限 {lo}")
            elif n > hi:
                n = hi
                warns.append(f"{key} 已钳制到上限 {hi}")
            value = str(n)
        elif key in _LEVEL_SETTINGS and str(value) not in _VALID_LEVELS:
            # 非法档位重置为空（读取时回退旧全局 level）
            value = ""
            warns.append(f"{key} 档位值非法已重置")
        elif key == "apple_lossless_format":
            lv = str(value or "").strip().lower()
            if lv not in ("alac", "flac"):
                lv = "alac"
                warns.append("apple_lossless_format 非法已重置为 alac")
            value = lv
        elif key == "apple_quality_priority":
            parts = [x.strip() for x in str(value or "").split(",") if x.strip()]
            value = ",".join(parts) if parts else "alac,aac"
        elif key == "apple_storefront":
            sf = str(value or "").strip().lower()
            if sf and not re.fullmatch(r"[a-z]{2}", sf):
                sf = ""
                warns.append("apple_storefront 应为两位区域码，已重置为空")
            value = sf
        elif key == "path_template":
            value = str(value or "").strip()
        elif key == "apple_cache_dir":
            # 缓存目录固定为 <有效下载目录>/.apple-cache，独立配置已废弃：
            # 兼容旧前端/脚本提交（不 400），一律强制置空
            if str(value or "").strip():
                logger.info("apple_cache_dir 已废弃，忽略提交值并置空: %s", value)
            value = ""
        elif key == "filename_template":
            value = str(value or "").strip()
        if key == "web_port" and str(value) != Setting.get("web_port", ""):
            port_changed = True
        Setting.set(key, str(value))

    # 刷新调度
    tm = _get_task_manager()
    tm.refresh_schedule()
    if port_changed:
        msg += "（Web监听地址修改需重启服务生效）"
    if warns:
        msg += "；" + "；".join(warns)
    return jsonify({"code": 0, "msg": msg})


# ======================================================================
# 弹窗公告（0.9.1）
# ======================================================================
@api_bp.route("/announcement")
def get_announcement():
    """获取应展示的公告（最新一期）；不展示时 data 为 null

    展示节奏由服务端 session 控制（每次登录一次）：返回公告时写
    session["ann_shown_date"]，同一 session 内再次请求即返回 null。

    ?force=1（总览页【查看最新公告】）绕过「已读」与「本次登录已展示」
    标记，且**不写** session 标记——按钮查看不影响「每次登录只弹一次」。
    """
    user = current_user()
    if not user:
        return jsonify({"code": 401, "msg": "未登录或登录已过期"}), 401
    from announcement import get_service
    force = (request.args.get("force") or "").strip().lower() in (
        "1", "true", "yes", "on",
    )
    dismissed = models.get_announcement_dismissed(user.id)
    data = get_service().get_payload(
        dismissed, current_app.config.get("APP_VERSION", ""), force=force
    )
    if data is None:
        # 空结果不写标记：避免「没展示却记成已展示」
        return jsonify({"code": 0, "data": None})
    if not force:
        if str(session.get("ann_shown_date") or "") == str(data["date"]):
            return jsonify({"code": 0, "data": None})   # 本次登录已展示过
        session["ann_shown_date"] = str(data["date"])
    return jsonify({"code": 0, "data": data})


@api_bp.route("/announcement/dismiss", methods=["POST"])
def dismiss_announcement():
    """记录「不再提示」

    日期一律取服务端当前公告的 date，不接受前端传参——否则前端可提交
    未来日期（如 9999-12-31）永久屏蔽所有后续公告。
    """
    user = current_user()
    if not user:
        return jsonify({"code": 401, "msg": "未登录或登录已过期"}), 401
    from announcement import get_service
    ann = get_service().get_current()
    if not ann or not ann.get("date"):
        return jsonify({"code": 0, "msg": "当前没有可屏蔽的公告"})
    if not models.set_announcement_dismissed(user.id, ann["date"]):
        return jsonify({"code": 1, "msg": "记录失败，请稍后重试"}), 500
    return jsonify({"code": 0, "msg": "已设置为不再提示"})


@api_bp.route("/announcement/status")
def announcement_status():
    """公告抓取状态（仅管理员；只读内存，不触发网络请求）"""
    err = _require_admin()
    if err:
        return err
    from announcement import get_service
    return jsonify({"code": 0, "data": get_service().status()})


@api_bp.route("/announcement/refresh", methods=["POST"])
def refresh_announcement():
    """弹窗【获取最新公告】：重新抓取一次（所有登录用户；服务端全局 60s 节流）

    节流：announcement.manual_refresh() 锁内先占位再抓取，冷却期内返回
    HTTP 429 + retry_after（不发起上游请求、也不阻塞等待）。
    成功后返回最新公告快照（force 语义：已读/已展示标记不拦截），并把
    session["ann_shown_date"] 更新为该日期——弹窗已展示这一期，关闭后
    切页不会再自动重弹；失败时 announcement 为 null（保留旧缓存）。
    """
    user = current_user()
    if not user:
        return jsonify({"code": 401, "msg": "未登录或登录已过期"}), 401
    from announcement import get_service, MANUAL_REFRESH_INTERVAL_SECONDS
    svc = get_service()
    status, retry_after = svc.manual_refresh()
    if status == "throttled":
        return jsonify({
            "code": 1,
            "msg": f"操作过于频繁，请 {retry_after} 秒后再试",
            "retry_after": retry_after,
        }), 429
    ok = status == "ok"
    payload = None
    if ok:
        dismissed = models.get_announcement_dismissed(user.id)
        payload = svc.get_payload(
            dismissed, current_app.config.get("APP_VERSION", ""), force=True
        )
        if payload:
            session["ann_shown_date"] = str(payload["date"])
    return jsonify({
        "code": 0,
        "msg": "刷新成功" if ok else "刷新失败，详见日志",
        "data": {
            "ok": ok,
            "retry_after": MANUAL_REFRESH_INTERVAL_SECONDS,
            "announcement": payload,
            "status": svc.status(),
        },
    })


# ======================================================================
# 内置 API 服务（NeteaseCloudMusicApi-enhanced）控制
# ======================================================================
# ======================================================================
# Apple Music（AMDL）状态与登录代理（仅管理员；凭据不落库、不写日志）
# ======================================================================
@api_bp.route("/apple/status")
def apple_status():
    """Apple Music 服务状态：健康/版本/默认 storefront/账号就绪/区域（所有登录用户只读）"""
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    return jsonify({"code": 0, "data": am.status()})


@api_bp.route("/apple/start", methods=["POST"])
def apple_start():
    """启动内置 Apple Music（AMDL）服务（仅管理员；幂等）"""
    err = _require_admin()
    if err:
        return err
    try:
        url = apple_bridge.get_bridge().start()
        return jsonify({"code": 0, "msg": "Apple Music 服务已启动", "data": {"base_url": url}})
    except RuntimeError as e:
        return jsonify({"code": 1, "msg": str(e)}), 500


@api_bp.route("/apple/stop", methods=["POST"])
def apple_stop():
    """停止内置 Apple Music（AMDL）服务（仅管理员；幂等）"""
    err = _require_admin()
    if err:
        return err
    apple_bridge.get_bridge().stop()
    return jsonify({"code": 0, "msg": "Apple Music 服务已停止"})


@api_bp.route("/apple/login", methods=["POST"])
def apple_login():
    """Apple ID 登录代理（密码只转发给本机 AMDL，不落库、不写日志）"""
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    username = str(data.get("username") or "").strip()
    password = data.get("password")
    if not username or not isinstance(password, str) or not password:
        return jsonify({"code": 1, "msg": "请输入 Apple ID 与密码"})
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    try:
        res = am.login(username, password)
    except AmdlError as e:
        logger.warning("Apple 登录被拒: code=%s status=%s msg=%s",
                       e.code, e.status, _apple_log_safe(e.message))
        return jsonify(_apple_err_payload(am, e))
    except Exception as e:
        logger.warning("Apple 登录代理未完成: %s", type(e).__name__)
        return jsonify({"code": 1, "msg": f"登录请求未完成: {e}"})
    finally:
        password = None
    msg = "需要两步验证" if res.get("status") == "needs_2fa" else "已登录"
    return jsonify({"code": 0, "data": res, "msg": msg})


@api_bp.route("/apple/2fa", methods=["POST"])
def apple_twofa():
    """提交 Apple 两步验证码（验证码不落库、不写日志）"""
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    login_id = str(data.get("login_id") or "").strip()
    code = str(data.get("two_step_code") or data.get("code") or "").strip()
    if not login_id or not re.fullmatch(r"\d{6}", code):
        return jsonify({"code": 1, "msg": "请输入 6 位数字验证码"})
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    try:
        res = am.twofa(login_id, code)
    except AmdlError as e:
        logger.warning("Apple 两步验证被拒: code=%s status=%s msg=%s",
                       e.code, e.status, _apple_log_safe(e.message))
        return jsonify(_apple_err_payload(am, e, twofa=True))
    except Exception as e:
        logger.warning("Apple 两步验证未完成: %s", type(e).__name__)
        return jsonify({"code": 1, "msg": f"验证请求未完成: {e}"})
    return jsonify({"code": 0, "data": res, "msg": "已完成验证"})


@api_bp.route("/apple/logout", methods=["POST"])
def apple_logout():
    """Apple 账号本地登出（username 或 account_id 恰选一个）"""
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    username = str(data.get("username") or "").strip()
    account_id = data.get("account_id")
    has_aid = account_id is not None and str(account_id).strip() != ""
    if bool(username) == bool(has_aid):
        return jsonify({"code": 1, "msg": "username 与 account_id 须恰选一个"})
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    payload = {"username": username} if username else {"account_id": account_id}
    try:
        res = am.logout(payload)
    except AmdlError as e:
        return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
    except Exception as e:
        logger.warning("Apple 登出未完成: %s", type(e).__name__)
        return jsonify({"code": 1, "msg": f"登出请求未完成: {e}"})
    return jsonify({"code": 0, "data": res, "msg": "已登出"})


@api_bp.route("/apple/accounts")
def apple_accounts():
    """获取 AMDL 账号列表（所有登录用户只读；不返回任何 token 明文）"""
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    st = am.status()
    bridge_st = st.get("bridge") if isinstance(st.get("bridge"), dict) else {}
    healthy = bool(st.get("healthy"))
    return jsonify({"code": 0, "data": {
        "accounts": st.get("accounts") or [],
        "regions": st.get("regions") or [],
        "logged_in": bool(st.get("logged_in")),
        "running": bool(bridge_st.get("running")),
        "healthy": healthy,
        "error": st.get("error") or "",
        "message": "" if healthy else "Apple 服务未就绪，显示本地缓存",
    }})


@api_bp.route("/apple/accounts/sync", methods=["POST"])
def apple_sync_accounts():
    """AMDL ↔ 本地 accounts 表对账（仅管理员；AMDL 不可达降级返回本地缓存）"""
    err = _require_admin()
    if err:
        return err
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    try:
        res = am.sync_accounts()
    except AmdlError as e:
        return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
    if res.get("ok"):
        msg = f"已同步: 新增 {res.get('inserted', 0)}，更新 {res.get('updated', 0)}"
        missing = res.get("missing") or []
        if missing:
            msg += f"，AMDL 侧已不存在 {len(missing)} 个"
    else:
        msg = res.get("message") or "Apple 服务未就绪，显示本地缓存"
    return jsonify({"code": 0, "msg": msg, "data": res})


@api_bp.route("/apple/accounts/<external_id>", methods=["PATCH"])
def apple_update_account(external_id):
    """修改 Apple 账号 enabled / position（仅管理员；AMDL 成功才落本地）"""
    err = _require_admin()
    if err:
        return err
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    data = _json_body()
    fields: dict = {}
    if "enabled" in data:
        fields["enabled"] = bool(data.get("enabled"))
    if "position" in data:
        fields["position"] = data.get("position")
    if not fields:
        return jsonify({"code": 1, "msg": "请提供 enabled 或 position"})
    try:
        acc_data = am.update_account(external_id, fields)
    except (ValueError, KeyError) as e:
        return jsonify({"code": 1, "msg": str(e).strip("'")})
    except AmdlError as e:
        return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
    return jsonify({"code": 0, "msg": "已更新", "data": acc_data})


@api_bp.route("/apple/accounts/<external_id>", methods=["DELETE"])
def apple_delete_account(external_id):
    """删除 Apple 账号（仅管理员；AMDL DELETE 成功后再删本地）"""
    err = _require_admin()
    if err:
        return err
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    try:
        res = am.remove_account(external_id)
    except (ValueError, KeyError) as e:
        return jsonify({"code": 1, "msg": str(e).strip("'")})
    except AmdlError as e:
        return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
    return jsonify({"code": 0, "msg": "已删除", "data": res})


@api_bp.route("/apple/accounts/<external_id>/logout", methods=["POST"])
def apple_logout_account(external_id):
    """仅登出 Apple 账号（仅管理员；本地行保留，标记需重新登录）"""
    err = _require_admin()
    if err:
        return err
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    try:
        res = am.logout_account(external_id)
    except (ValueError, KeyError) as e:
        return jsonify({"code": 1, "msg": str(e).strip("'")})
    except AmdlError as e:
        return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
    return jsonify({"code": 0, "msg": "已登出（本地记录保留，需重新登录）", "data": res})


@api_bp.route("/ncm/status")
def ncm_status():
    """获取内置 API 服务状态"""
    return jsonify({"code": 0, "data": bridge.get_bridge().status()})


@api_bp.route("/ncm/start", methods=["POST"])
def ncm_start():
    """启动内置 API 服务（幂等）"""
    try:
        url = bridge.get_bridge().start()
        return jsonify({"code": 0, "msg": "网易云API服务已启动", "data": {"base_url": url}})
    except RuntimeError as e:
        return jsonify({"code": 1, "msg": str(e)}), 500


@api_bp.route("/ncm/stop", methods=["POST"])
def ncm_stop():
    """停止内置 API 服务（幂等）"""
    bridge.get_bridge().stop()
    return jsonify({"code": 0, "msg": "网易云API服务已停止"})


# ======================================================================
# 内置 API 服务（qqmusic-api）控制
# ======================================================================
@api_bp.route("/qq/status")
def qq_status():
    """获取内置 QQ音乐API 服务状态"""
    return jsonify({"code": 0, "data": qq_bridge.get_bridge().status()})


@api_bp.route("/qq/start", methods=["POST"])
def qq_start():
    """启动内置 QQ音乐API 服务（幂等）"""
    try:
        url = qq_bridge.get_bridge().start()
        return jsonify({"code": 0, "msg": "QQ音乐API服务已启动", "data": {"base_url": url}})
    except RuntimeError as e:
        return jsonify({"code": 1, "msg": str(e)}), 500


@api_bp.route("/qq/stop", methods=["POST"])
def qq_stop():
    """停止内置 QQ音乐API 服务（幂等）"""
    qq_bridge.get_bridge().stop()
    return jsonify({"code": 0, "msg": "QQ音乐API服务已停止"})


# ======================================================================
# 内置 API 服务（kugou-api）控制
# ======================================================================
@api_bp.route("/kugou/status")
def kugou_status():
    """获取内置 酷狗音乐API 服务状态"""
    return jsonify({"code": 0, "data": kugou_bridge.get_bridge().status()})


@api_bp.route("/kugou/start", methods=["POST"])
def kugou_start():
    """启动内置 酷狗音乐API 服务（幂等）"""
    try:
        url = kugou_bridge.get_bridge().start()
        return jsonify({"code": 0, "msg": "酷狗音乐API服务已启动", "data": {"base_url": url}})
    except RuntimeError as e:
        return jsonify({"code": 1, "msg": str(e)}), 500


@api_bp.route("/kugou/stop", methods=["POST"])
def kugou_stop():
    """停止内置 酷狗音乐API 服务（幂等）"""
    kugou_bridge.get_bridge().stop()
    return jsonify({"code": 0, "msg": "酷狗音乐API服务已停止"})


@api_bp.route("/kugou/qr/create", methods=["POST"])
def kugou_qr_create():
    """生成酷狗扫码登录二维码"""
    try:
        client = _create_client(platform="kugou")
        r = client.create_qr_login()
        if not r.get("ok"):
            return jsonify({"code": 1, "msg": r.get("msg", "二维码生成失败")})
        return jsonify({"code": 0, "data": {"key": r.get("key", ""),
                                            "qr_img": r.get("qr_img", "")}})
    except Exception as e:
        logger.exception("酷狗扫码登录二维码生成失败: %s", e)
        return jsonify({"code": 1, "msg": f"二维码生成失败: {e}"})


@api_bp.route("/kugou/qr/check", methods=["POST"])
def kugou_qr_check():
    """轮询酷狗扫码登录状态

    返回 status：0=二维码过期 1=等待扫码 2=已扫码待确认 4=成功（含 cookie）
    """
    data = _json_body()
    key = (data.get("key") or "").strip()
    if not key:
        return jsonify({"code": 1, "msg": "缺少二维码 key"})
    try:
        client = _create_client(platform="kugou")
        r = client.check_qr_login(key)
        if not r.get("ok"):
            return jsonify({"code": 1, "msg": r.get("msg", "状态查询失败")})
        out = {"status": r.get("status", 0)}
        if r.get("cookie"):
            out["cookie"] = r["cookie"]
        return jsonify({"code": 0, "data": out})
    except Exception as e:
        logger.exception("酷狗扫码状态查询失败: %s", e)
        return jsonify({"code": 1, "msg": f"状态查询失败: {e}"})


@api_bp.route("/qq/qr/create", methods=["POST"])
def qq_qr_create():
    """生成QQ音乐扫码登录二维码（QQ/微信二选一）

    请求体：{"login_type": "qq" | "wx"}（缺省 qq）
    """
    data = _json_body()
    login_type = (data.get("login_type") or "qq").strip().lower()
    if login_type not in ("qq", "wx"):
        return jsonify({"code": 1, "msg": "login_type 仅支持 qq / wx"})
    try:
        client = _create_client(platform="qq")
        r = client.create_qr_login(login_type)
        if not r.get("ok"):
            return jsonify({"code": 1, "msg": r.get("msg", "二维码生成失败")})
        return jsonify({"code": 0,
                        "data": {"identifier": r.get("identifier", ""),
                                 "login_type": r.get("login_type", login_type),
                                 "qr_img": r.get("qr_img", "")}})
    except Exception as e:
        logger.exception("QQ音乐扫码登录二维码生成失败: %s", e)
        return jsonify({"code": 1, "msg": f"二维码生成失败: {e}"})


@api_bp.route("/qq/qr/check", methods=["POST"])
def qq_qr_check():
    """轮询QQ音乐扫码登录状态

    请求体：{"login_type": "qq" | "wx", "identifier": "..."}
    返回 status（酷狗语义，与 /kugou/qr/check 对齐）：
    0=二维码过期 1=等待扫码 2=已扫码待确认 3=用户拒绝授权 4=成功（含 cookie）
    """
    data = _json_body()
    identifier = (data.get("identifier") or "").strip()
    if not identifier:
        return jsonify({"code": 1, "msg": "缺少二维码 identifier"})
    login_type = (data.get("login_type") or "qq").strip().lower()
    if login_type not in ("qq", "wx"):
        return jsonify({"code": 1, "msg": "login_type 仅支持 qq / wx"})
    try:
        client = _create_client(platform="qq")
        r = client.check_qr_login(login_type, identifier)
        if not r.get("ok"):
            return jsonify({"code": 1, "msg": r.get("msg", "状态查询失败")})
        out = {"status": r.get("status", 0)}
        if r.get("cookie"):
            out["cookie"] = r["cookie"]
        return jsonify({"code": 0, "data": out})
    except Exception as e:
        logger.exception("QQ音乐扫码状态查询失败: %s", e)
        return jsonify({"code": 1, "msg": f"状态查询失败: {e}"})


@api_bp.route("/ncm/qr/create", methods=["POST"])
def ncm_qr_create():
    """生成网易云扫码登录二维码"""
    try:
        client = _create_client(platform="netease")
        r = client.create_qr_login()
        if not r.get("ok"):
            return jsonify({"code": 1, "msg": r.get("msg", "二维码生成失败")})
        return jsonify({"code": 0, "data": {"key": r.get("key", ""),
                                            "qr_img": r.get("qr_img", "")}})
    except Exception as e:
        logger.exception("网易云扫码登录二维码生成失败: %s", e)
        return jsonify({"code": 1, "msg": f"二维码生成失败: {e}"})


@api_bp.route("/ncm/qr/check", methods=["POST"])
def ncm_qr_check():
    """轮询网易云扫码登录状态

    请求体：{"key": "..."}
    返回 status（酷狗语义，与 /kugou/qr/check 对齐）：
    0=二维码过期 1=等待扫码 2=已扫码待确认 4=成功（含 cookie）
    （网易云上游无"用户拒绝授权"态，status 3 不会出现）
    """
    data = _json_body()
    key = (data.get("key") or "").strip()
    if not key:
        return jsonify({"code": 1, "msg": "缺少二维码 key"})
    try:
        client = _create_client(platform="netease")
        r = client.check_qr_login(key)
        if not r.get("ok"):
            return jsonify({"code": 1, "msg": r.get("msg", "状态查询失败")})
        out = {"status": r.get("status", 0)}
        if r.get("cookie"):
            out["cookie"] = r["cookie"]
        return jsonify({"code": 0, "data": out})
    except Exception as e:
        logger.exception("网易云扫码状态查询失败: %s", e)
        return jsonify({"code": 1, "msg": f"状态查询失败: {e}"})


# ======================================================================
# 账号管理（多账号）
# ======================================================================
@api_bp.route("/accounts")
def get_accounts():
    """获取所有账号列表（按平台+sort_order排序，含本月下载量）

    可选参数：platform=netease/qq/kugou，仅返回指定平台账号。
    """
    platform = request.args.get("platform", "").strip()
    if platform and platform in ACCOUNT_PLATFORMS:
        accounts = list_accounts(platform=platform)
    else:
        accounts = list_accounts(order_by_platform=True)
    data = []
    for acc in accounts:
        d = acc.to_dict(monthly_downloaded=_monthly_downloaded(acc.id))
        data.append(d)
    return jsonify({"code": 0, "data": data})


# 收藏歌单上游单次拉取量 / 总量上限 / 上游请求次数上限（均超出即截断并告警）
_USER_PLAYLIST_PAGE = 100
_USER_PLAYLIST_MAX = 1000
# 迭代上限：上游若忽略 offset 一直返回同一批，按 id 去重后 items 不再增长，
# 仅有 while len(items) < MAX 的条件会永不退出（请求线程挂死），必须独立封顶
_USER_PLAYLIST_MAX_PAGES = 10


@api_bp.route("/accounts/<int:aid>/playlists")
def get_account_playlists(aid: int):
    """获取指定账号的全部歌单（自建 + 收藏），本地分页

    参数：page（默认 1，1..10000）、per_page（默认 100，1..100）
    返回：{"code":0, "data": {"items":[{id,name,track_count,creator,subscribed,privacy,
            cover_img_url,play_count,description}], "total","page","per_page","pages","truncated"}}
    """
    acc = get_account(aid)
    if not acc:
        return jsonify({"code": 1, "msg": "账号不存在"})
    platform = acc.platform or "netease"
    # 0.11.0（R3-2/R3-7）：解除「仅网易云」硬拦截，改为按平台分发。
    # Apple 走媒体库分支（无 Cookie，令牌由桥接侧登录流程提供）
    if platform == APPLE_PLATFORM:
        return _apple_account_playlists(acc)
    if platform not in PLATFORMS:
        return jsonify({"code": 1, "msg": f"不支持的平台: {platform}"})
    if not (acc.cookie or "").strip():
        return jsonify({"code": 1, "msg": "该账号未配置 Cookie，请先登录"})

    try:
        client = _create_client(cookie=acc.cookie, platform=platform)
        if platform == "netease":
            fetched = _fetch_netease_user_playlists(client, acc)
        else:
            # QQ / 酷狗（R3-3/R3-4）：provider 各自消化平台差异，接口契约不变
            fetched = _fetch_provider_user_playlists(client, platform, acc)
        if fetched.get("error"):
            return jsonify({"code": 1, "msg": fetched["error"]})
        return _paginate_user_playlists(fetched, acc)
    except Exception as e:
        logger.exception("获取账号歌单失败: %s", e)
        return jsonify({"code": 1, "msg": str(e)})


def _paginate_user_playlists(fetched: dict, acc) -> "Response":
    """统一分页与返回契约（R3-1）：四平台共用，平台差异在 provider 层消化"""
    items = fetched.get("items") or []
    truncated = bool(fetched.get("truncated"))
    if truncated:
        logger.warning("账号 %s 歌单数达到上限（%d 个 / %d 次上游请求），结果已截断",
                       acc.name, _USER_PLAYLIST_MAX, _USER_PLAYLIST_MAX_PAGES)
    page = _safe_int(request.args.get("page", 1), 1, lo=1, hi=10000)
    per_page = _safe_int(request.args.get("per_page", 100), 100, lo=1, hi=100)
    total = len(items)
    pages = (total + per_page - 1) // per_page if total else 0
    page_items = items[(page - 1) * per_page: page * per_page]
    payload = {
        "items": page_items,
        "total": total,
        "page": page,
        "per_page": per_page,
        "pages": pages,
        "truncated": truncated,
    }
    # 平台附加提示（如 QQ 缺加密 uin）不破坏契约，挂在 data.notice 下
    if fetched.get("notice"):
        payload["notice"] = fetched["notice"]
    return jsonify({"code": 0, "data": payload})


# Apple 媒体库同步轮询：间隔（秒）与总等待上限
_APPLE_LIB_SYNC_POLL = 2.0
_APPLE_LIB_SYNC_WAIT_MAX = 30.0


def _apple_account_playlists(acc):
    """Apple 账号的媒体库歌单列表（0.11.0 需求 3 / R3-5、R3-6、R3-7）

    与三平台的关键差异：
    - **数据来源是桥接侧缓存**：先触发一次同步（若尚未同步或为空），
      再轮询同步状态，完成后读列表；
    - **令牌依赖**：媒体库能力依赖媒体用户令牌，由桥接侧登录流程提供；
      不可用时降级为「该账号媒体库不可用」并给出提示，**不得静默返回空列表**；
    - 条目额外输出 ``catalog_ref`` / ``playlist_kind`` / ``downloadable``，
      供入库时保存 catalog 侧标识（R3-6）。
    """
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    account_id = str(getattr(acc, "external_id", "") or "").strip()
    try:
        client = am.client()
    except Exception as e:
        logger.exception("获取 Apple 客户端失败: %s", e)
        return jsonify({"code": 1, "msg": f"Apple 服务不可用: {e}"})

    try:
        status = _apple_library_account_status(client, account_id)
        if status.get("error"):
            return jsonify({"code": 1, "msg": status["error"]})

        # ① 需要时触发一次同步（缓存为空 = 首次使用）
        if status.get("need_sync"):
            sync_res = client.sync_apple_library(mode="full", account=account_id or None)
            if sync_res.get("conflict"):
                logger.info("Apple 媒体库同步进行中（sync_id=%s），直接读缓存",
                            sync_res.get("sync_id"))
            elif not sync_res:
                return jsonify({"code": 1,
                                "msg": "Apple 媒体库同步未能启动，请稍后重试"})
            # ② 轮询同步状态（上游无 SSE，官方建议每 2s 轮询）
            status = _apple_library_wait_sync(client, account_id)

        items = _apple_library_playlist_items(client)
        if items.get("error"):
            return jsonify({"code": 1, "msg": items["error"]})
        fetched = {"items": items["items"], "truncated": items.get("truncated", False)}
        if items.get("notice"):
            fetched["notice"] = items["notice"]
        return _paginate_user_playlists(fetched, acc)
    except AmdlError as e:
        return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
    except Exception as e:
        logger.exception("获取 Apple 媒体库歌单失败: %s", e)
        return jsonify({"code": 1, "msg": f"获取媒体库歌单失败: {e}"})


def _apple_library_account_status(client, account_id: str) -> dict:
    """读取媒体库账号状态，返回 {need_sync, error}

    ``available=false`` 时按 ``reason`` 给出可区分提示（不返回空列表冒充成功）：
    - ``disabled``：账号的 apple_library 开关未开
    - ``no_token`` / ``token_refused``：媒体用户令牌不可用
    """
    try:
        raw = client.apple_library_status() or {}
    except AmdlError:
        raise
    accounts = raw.get("accounts")
    if not isinstance(accounts, list) or not accounts:
        return {"need_sync": True, "error": ""}
    entry = None
    if account_id:
        for a in accounts:
            if isinstance(a, dict) and str(a.get("account_id") or "") == account_id:
                entry = a
                break
    if entry is None:
        # 未指定或未命中：取默认账号（上游 accounts 首位即默认账号）
        entry = next((a for a in accounts if isinstance(a, dict)), None)
    if entry is None:
        return {"need_sync": True, "error": ""}
    if not entry.get("available", True):
        reason = str(entry.get("reason") or "")
        if reason == "disabled":
            return {"need_sync": False,
                    "error": "该 Apple 账号的媒体库功能未启用，请先在 AMDL 侧开启 apple_library"}
        if reason in ("no_token", "token_refused"):
            return {"need_sync": False,
                    "error": "该账号媒体库不可用：媒体用户令牌无效或未获取，请重新登录 Apple ID"}
        return {"need_sync": False, "error": f"该账号媒体库不可用（{reason or '未知原因'}）"}
    counts = entry.get("counts") or {}
    total_pl = 0
    if isinstance(counts, dict):
        try:
            total_pl = int(counts.get("playlists") or 0)
        except (TypeError, ValueError):
            total_pl = 0
    # 缓存为空（playlists 计数为 0）→ 触发一次同步
    return {"need_sync": total_pl == 0, "error": ""}


def _apple_library_wait_sync(client, account_id: str) -> dict:
    """轮询同步状态直到非 running 或超时；返回最终状态 dict"""
    deadline = time.monotonic() + _APPLE_LIB_SYNC_WAIT_MAX
    while time.monotonic() < deadline:
        raw = client.apple_library_status() or {}
        accounts = raw.get("accounts")
        entry = None
        if isinstance(accounts, list):
            if account_id:
                for a in accounts:
                    if isinstance(a, dict) and str(a.get("account_id") or "") == account_id:
                        entry = a
                        break
            if entry is None:
                entry = next((a for a in accounts if isinstance(a, dict)), None)
        state = str((entry or {}).get("state") or "")
        if state != "running":
            return {"state": state}
        time.sleep(_APPLE_LIB_SYNC_POLL)
    logger.warning("Apple 媒体库同步等待超时（%.0fs），按当前缓存返回", _APPLE_LIB_SYNC_WAIT_MAX)
    return {"state": "timeout"}


def _apple_library_playlist_items(client) -> dict:
    """读取媒体库歌单列表（全量分页），归一为统一契约字段

    条目额外输出（R3-6 必存字段，供入库保存）：
    ``external_id``（p. ID）、``catalog_ref``（catalog ID 或下载 URL）、
    ``playlist_kind``、``downloadable``。
    """
    items: list[dict] = []
    seen: set[str] = set()
    offset = 0
    limit = 200
    truncated = False
    synced_any = False
    for _ in range(_USER_PLAYLIST_MAX_PAGES):
        if len(items) >= _USER_PLAYLIST_MAX:
            truncated = True
            break
        page = client.list_apple_library("playlists", limit=limit, offset=offset,
                                         sort="added") or {}
        if page.get("synced_at"):
            synced_any = True
        batch = page.get("items")
        batch = batch if isinstance(batch, list) else []
        for raw in batch:
            norm = _norm_apple_library_playlist(raw)
            if norm is None:
                continue
            key = str(norm["id"])
            if key in seen:
                continue
            seen.add(key)
            items.append(norm)
        total = _safe_int(page.get("total"), 0, lo=0)
        if not batch or len(items) >= total or total == 0:
            break
        offset += limit
    else:
        truncated = True

    notice = ""
    if not items and not synced_any:
        # 区分「尚未同步」与「同步后为空」（方案 4.3）
        notice = "媒体库尚未完成首次同步，请稍后重试"
    return {"items": items, "truncated": truncated, "notice": notice}


def _norm_apple_library_playlist(raw) -> dict | None:
    """归一化媒体库歌单条目（AppleLibraryItem → 统一契约 + R3-6 必存字段）"""
    if not isinstance(raw, dict):
        return None
    pid = str(raw.get("id") or "").strip()
    if not pid:
        logger.warning("Apple 媒体库歌单条目缺少 id，已跳过: %r", raw.get("name"))
        return None
    kind = playlist_kind_of(raw)
    catalog_ref = catalog_ref_of(raw)
    return {
        "id": pid,
        "external_id": pid,               # 「已添加」判定键（playlists.external_id）
        "catalog_ref": catalog_ref,       # 下载链路实际使用（playlists.catalog_ref）
        "playlist_kind": kind,
        "downloadable": bool(catalog_ref) and kind not in NO_CATALOG_KINDS,
        "name": str(raw.get("name") or ""),
        "track_count": _safe_int(raw.get("track_count"), 0, lo=0),
        # 媒体库歌单无「收藏/自建」二分，统一按自建展示；收藏语义由 playlist_kind 表达
        "subscribed": False,
        "privacy": 0,
        "creator": "",
        "cover_img_url": str(raw.get("artwork_url") or ""),
        "play_count": 0,
        "description": str(raw.get("description") or ""),
    }


def _fetch_netease_user_playlists(client, acc) -> dict:
    """网易云：保持现状（上游全量拉取 + 本地分页 + 按 id 去重 + 截断告警）"""
    # uid 不落库：每次用该账号 Cookie 现取 /user/account 的 account.id
    info = client.get_account_info()
    if (info or {}).get("code") != 200:
        return {"error": "账号登录态校验失败，请检查 Cookie 或重新扫码"}
    # /user/account 未登录时也可能返回 code=200（account/profile 为空），须单独判定
    if not (info.get("profile") or {}):
        logger.warning("网易云 Cookie 未生效(profile 为空): %s", acc.name)
        return {"error": "账号登录已失效，请重新扫码登录后重试"}
    account_obj = info.get("account") or {}
    uid = str(account_obj.get("id") or "").strip()
    if not uid:
        return {"error": "未能获取账号 uid，请重新登录后重试"}

    items: list[dict] = []
    offset = 0
    seen_ids: set[str] = set()
    hit_limit = False
    for _ in range(_USER_PLAYLIST_MAX_PAGES):
        if len(items) >= _USER_PLAYLIST_MAX:
            hit_limit = True
            break
        res = client.get_user_playlists(uid, limit=_USER_PLAYLIST_PAGE,
                                        offset=offset)
        batch = res.get("items") or []
        # 按 id 去重：上游若忽略 offset 会重复返回同一批
        for it in batch:
            key = str(it.get("id"))
            if key in seen_ids:
                continue
            seen_ids.add(key)
            items.append(it)
        if not batch or not res.get("has_more"):
            break
        offset += _USER_PLAYLIST_PAGE
    else:
        # 循环正常跑完 _USER_PLAYLIST_MAX_PAGES 次仍 has_more：上游给出更多
        # 但本次不再继续拉，按截断处理
        hit_limit = True
    return {"items": items,
            "truncated": hit_limit or len(items) >= _USER_PLAYLIST_MAX}


def _fetch_provider_user_playlists(client, platform: str, acc) -> dict:
    """QQ / 酷狗：按页迭代拉取，id 去重 + 迭代次数封顶（R3-3/R3-4）"""
    items: list[dict] = []
    seen_ids: set[str] = set()
    hit_limit = False
    notice = ""
    page = 1
    for _ in range(_USER_PLAYLIST_MAX_PAGES):
        if len(items) >= _USER_PLAYLIST_MAX:
            hit_limit = True
            break
        # 参数名按平台（QQ 为 num，酷狗为 pagesize）：平台差异不外泄到契约
        if platform == "kugou":
            res = client.get_user_playlists(page=page, pagesize=_USER_PLAYLIST_PAGE)
        else:
            res = client.get_user_playlists(page=page, num=_USER_PLAYLIST_PAGE)
        if not isinstance(res, dict):
            res = {}
        # 平台可区分提示（如 QQ 缺加密 uin）：首次非空即记录
        if not notice and res.get("msg"):
            notice = str(res["msg"])
        batch = res.get("items") or []
        for it in batch:
            key = str(it.get("id"))
            if key in seen_ids:
                continue
            seen_ids.add(key)
            items.append(it)
        if not batch or not res.get("has_more"):
            break
        page += 1
    else:
        hit_limit = True
    # 账号未登录 / Cookie 失效：provider 返回空列表且带 msg 时视为失败
    # （不得用空列表冒充成功，R3-7）
    if not items and notice:
        return {"error": notice}
    return {"items": items,
            "truncated": hit_limit or len(items) >= _USER_PLAYLIST_MAX,
            "notice": notice}


def _validate_account_cookie(platform: str, cookie: str) -> str:
    """Cookie 核心字段强校验：网易云 MUSIC_U / QQ uin(或 musicid) / 酷狗 token

    添加与编辑账号共用同一校验，避免两套判定漂移。

    Returns:
        错误提示；空串表示通过
    """
    cookie = (cookie or "").strip()
    if platform == "netease":
        if "MUSIC_U" not in cookie:
            return "Cookie 必须包含 MUSIC_U"
    elif platform == "qq":
        # 兼容网页 Cookie（uin/qqmusic_key）与新版服务端字段（musicid/musickey）
        if "uin" not in cookie and "musicid" not in cookie:
            return "Cookie 必须包含 uin（或 musicid）"
    elif platform == "kugou":
        if "token" not in cookie:
            return "Cookie 必须包含 token（酷狗登录态核心字段）"
    return ""


@api_bp.route("/accounts", methods=["POST"])
def add_account():
    """添加账号

    请求体：{"platform", "name", "cookie", "quota_limit"}
    platform: netease(网易云,默认) / qq(QQ音乐) / kugou(酷狗音乐)
    网易云/QQ/酷狗添加后自动测试登录，回填昵称/会员信息；其他平台暂不自动登录。
    """
    data = _json_body()
    # 统一 (x or "") 归一：JSON 传 null 时 .get 的默认值不生效，直接 .strip() 会 500
    platform = (data.get("platform") or "netease").strip() or "netease"
    if platform == APPLE_PLATFORM:
        return jsonify({"code": 1, "msg": "Apple 账号请在账号管理页用 Apple ID 登录添加"})
    if platform not in PLATFORMS:
        return jsonify({"code": 1, "msg": f"不支持的平台: {platform}，可选: {PLATFORM_NAMES}"})
    name = (data.get("name") or "").strip()
    cookie = (data.get("cookie") or "").strip()
    quota_limit = _safe_int(data.get("quota_limit", 0), 0, lo=0, hi=1000000)

    if not name:
        return jsonify({"code": 1, "msg": "请填写账号别名"})

    # Cookie 核心字段强校验：网易云 MUSIC_U / QQ uin / 酷狗 token
    cookie_err = _validate_account_cookie(platform, cookie)
    if cookie_err:
        return jsonify({"code": 1, "msg": cookie_err})

    # 新账号的 sort_order = 当前平台内最大值 + 1
    max_order = models.max_account_sort_order(platform)
    acc = Account(
        platform=platform,
        name=name,
        cookie=cookie,
        quota_limit=quota_limit,
        sort_order=max_order + 1,
        enabled=True,
        last_check_at=datetime.now() if platform in ("netease", "qq", "kugou") else None,
    )
    # 网易云/QQ/酷狗自动刷新账号信息：返回字段字典，与 INSERT 合并落库
    # （直连后原地赋值不会落库，见 _refresh_account_info docstring）
    refresh_fields: dict = {}
    refresh_hint = ""
    if platform in ("netease", "qq", "kugou"):
        refresh_fields, refresh_hint = _refresh_account_info(acc, cookie=cookie)
        for k, v in refresh_fields.items():
            setattr(acc, k, v)
    acc.id = models.create_account(acc)
    platform_name = PLATFORM_NAMES.get(platform, platform)
    extra = f" ({acc.nickname})" if acc.nickname else ""
    logger.info("添加账号: [%s] %s (nickname=%s, vip=%s, sort_order=%d)", platform_name, name, acc.nickname, acc.vip_type, acc.sort_order)
    msg = f"已添加: [{platform_name}] {name}" + extra
    if refresh_hint:
        msg += f"；{refresh_hint}"
    return jsonify({
        "code": 0,
        "data": acc.to_dict(monthly_downloaded=0),
        "msg": msg,
    })


@api_bp.route("/accounts/<int:aid>", methods=["PUT"])
def update_account(aid: int):
    """更新账号信息

    请求体：{"name","cookie","quota_limit","enabled"} 中任意字段
    platform 在添加后不可修改；cookie 非空时先做与添加一致的核心字段校验，
    再刷新账号信息（网易云 / QQ / 酷狗）。
    """
    acc = get_account(aid)
    if not acc:
        return jsonify({"code": 1, "msg": "账号不存在"})

    data = _json_body()
    if acc.platform == APPLE_PLATFORM:
        return _update_apple_account(acc, data)
    changes: dict = {}
    if "name" in data:
        # 拒绝空/None：Account.name 是 NOT NULL，None 会抛 IntegrityError 500
        new_name = (data.get("name") or "").strip()
        if not new_name:
            return jsonify({"code": 1, "msg": "账号别名不能为空"})
        changes["name"] = new_name
    if "quota_limit" in data:
        changes["quota_limit"] = _safe_int(data["quota_limit"], acc.quota_limit, lo=0, hi=1000000)
    if "enabled" in data:
        changes["enabled"] = bool(data["enabled"])
    cookie_submitted = False
    refresh_fields: dict = {}
    refresh_hint = ""
    if "cookie" in data:
        new_cookie = (data.get("cookie") or "").strip()
        if new_cookie:
            cookie_err = _validate_account_cookie(acc.platform, new_cookie)
            if cookie_err:
                return jsonify({"code": 1, "msg": cookie_err})
            cookie_submitted = True
            changes["cookie"] = new_cookie
            # cookie 变更需重新校验登录态：刷新字段并入同一条 UPDATE
            refresh_fields, refresh_hint = _refresh_account_info(acc, cookie=new_cookie)
            changes.update(refresh_fields)

    if changes:
        with db_conn(write=True) as conn:
            models.update_account(conn, aid, **changes)
        for k, v in changes.items():
            setattr(acc, k, v)
    platform_name = PLATFORM_NAMES.get(acc.platform, acc.platform)
    extra = f" ({acc.nickname})" if acc.nickname else ""
    msg = f"已更新: [{platform_name}] {acc.name}" + extra
    if refresh_hint:
        # 如网易云「Cookie 未生效，请重新扫码获取」以 hint 文案覆盖通用提示
        msg = refresh_hint
    elif cookie_submitted and not refresh_fields:
        # 统一失败判定：本次提交了 cookie 且 refresh_fields 为空（覆盖 QQ/酷狗
        # ok=False 与网易云异常 ({}, "") 路径），明确提示不静默
        msg += "；Cookie 已更新，但账号信息刷新失败"
    return jsonify({
        "code": 0,
        "data": acc.to_dict(monthly_downloaded=_monthly_downloaded(acc.id)),
        "msg": msg,
    })


@api_bp.route("/accounts/<int:aid>", methods=["DELETE"])
def delete_account(aid: int):
    """删除账号（已下载记录的 account_id 置 NULL，不删歌曲）"""
    acc = get_account(aid)
    if not acc:
        return jsonify({"code": 1, "msg": "账号不存在"})
    if acc.platform == APPLE_PLATFORM:
        return _delete_apple_account(acc)
    name = acc.name
    # 解除歌曲和任务的关联（同一事务三条语句）。
    # 在途任务（pending/downloading/paused）刻意保留 account_id：worker 完成后
    # 会把 account_id 写回，此刻清空既丢失归属又会产生"已删除账号"的悬空引用；
    # 已完成/失败/跳过任务是终结态，解绑安全
    with db_conn(write=True) as conn:
        models.clear_account_refs(conn, aid)
        models.delete_account(conn, aid)
    logger.info("删除账号: %s (id=%s)", name, aid)
    return jsonify({"code": 0, "msg": f"已删除: {name}"})


@api_bp.route("/accounts/<int:aid>/move", methods=["POST"])
def move_account(aid: int):
    """调整账号使用顺序（与同平台相邻账号交换 sort_order）

    请求体：{"direction": "up"|"down"}
    """
    acc = get_account(aid)
    if not acc:
        return jsonify({"code": 1, "msg": "账号不存在"})
    if acc.platform == APPLE_PLATFORM:
        err = _require_admin()
        if err:
            return err
        return jsonify({"code": 1, "msg": "Apple 账号请使用「设为默认」调整顺序"})
    direction = _json_body().get("direction", "")
    if direction not in ("up", "down"):
        return jsonify({"code": 1, "msg": "direction 必须为 up 或 down"})

    # 按平台内 sort_order 升序拿到同平台账号
    all_acc = list_accounts(platform=acc.platform)
    idx = next((i for i, a in enumerate(all_acc) if a.id == aid), -1)
    if idx < 0:
        return jsonify({"code": 1, "msg": "账号不存在"})

    if direction == "up":
        if idx == 0:
            return jsonify({"code": 1, "msg": "已是该平台第一个账号"})
        target = all_acc[idx - 1]
    else:
        if idx == len(all_acc) - 1:
            return jsonify({"code": 1, "msg": "已是该平台最后一个账号"})
        target = all_acc[idx + 1]

    # 交换 sort_order：先取两值再写（同一事务两条 UPDATE）
    new_acc_order, new_target_order = target.sort_order, acc.sort_order
    with db_conn(write=True) as conn:
        models.update_account(conn, acc.id, sort_order=new_acc_order)
        models.update_account(conn, target.id, sort_order=new_target_order)
    logger.info("账号顺序调整: [%s] %s <-> %s", acc.platform, acc.name, target.name)
    return jsonify({"code": 0, "msg": "顺序已更新"})


@api_bp.route("/accounts/import", methods=["POST"])
def import_accounts():
    """导入账号信息（JSON 格式）

    请求体：{"accounts":[{"platform","name","cookie","nickname","vip_type","vip_expire_at",
                         "quota_limit","sort_order","enabled"}, ...]}
    platform 缺省为 netease；旧版导出文件无 platform 字段时自动归为网易云。
    返回：{"code":0, "data":{"imported":N, "skipped":N, "total":N}, "msg":"..."}
    """
    data = _json_body()
    accounts = data.get("accounts") or []
    if not isinstance(accounts, list):
        return jsonify({"code": 1, "msg": "accounts 字段必须是数组"})

    imported = 0
    skipped = 0
    # 同一写事务内批量 INSERT：任一失败整体回滚（与原单次 commit 语义一致）
    with db_conn(write=True) as conn:
        for a in accounts:
            # 元素类型守卫：list 内混入 str/数字时 a.get(...) 抛 AttributeError → 500
            if not isinstance(a, dict):
                skipped += 1
                continue
            name = (a.get("name") or "").strip()
            cookie = (a.get("cookie") or "").strip()
            if not name or not cookie:
                skipped += 1
                continue
            platform = (a.get("platform") or "netease").strip() or "netease"
            if platform == APPLE_PLATFORM:
                # Apple 账号由 AMDL 持有，导出/导入均排除；不可回落 netease
                skipped += 1
                continue
            if platform not in PLATFORMS:
                platform = "netease"
            # 跳过同平台+同名已存在的账号（避免重复导入）
            dup = conn.execute(
                "SELECT 1 FROM accounts WHERE platform = ? AND name = ? LIMIT 1",
                (platform, name),
            ).fetchone()
            if dup:
                skipped += 1
                continue
            # enabled 归一：键存在值为 null 时 .get 默认值不生效（返回 None 写进
            # Boolean 列），显式把 None 视作默认 True
            enabled_raw = a.get("enabled")
            enabled = bool(True if enabled_raw is None else enabled_raw)
            acc = Account(
                platform=platform,
                name=name,
                cookie=cookie,
                nickname=(a.get("nickname") or ""),
                vip_type=_safe_int(a.get("vip_type", 0), 0, lo=0),
                quota_limit=_safe_int(a.get("quota_limit", 0), 0, lo=0, hi=1000000),
                sort_order=_safe_int(a.get("sort_order", 0), 0, lo=0),
                enabled=enabled,
            )
            # 解析会员到期时间
            expire_str = a.get("vip_expire_at")
            if expire_str:
                try:
                    acc.vip_expire_at = datetime.strptime(expire_str, "%Y-%m-%d %H:%M:%S")
                except (ValueError, TypeError):
                    pass
            acc.id = models.insert_account(conn, acc)
            imported += 1

    msg = f"共 {len(accounts)} 个：导入 {imported}，跳过(无 cookie/同名) {skipped}"
    logger.info("导入账号: %s", msg)
    return jsonify({
        "code": 0,
        "data": {"imported": imported, "skipped": skipped, "total": len(accounts)},
        "msg": msg,
    })


@api_bp.route("/accounts/export")
def export_accounts():
    """导出所有账号信息为 JSON 文件（含 cookie，敏感）——仅管理员"""
    err = _require_admin()
    if err:
        return err
    accounts = [a for a in list_accounts(order_by_platform=True)
                if a.platform != APPLE_PLATFORM]
    payload = {
        "exported_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "version": current_app.config.get("APP_VERSION", ""),
        "accounts": [
            {
                "platform": a.platform,
                "name": a.name,
                "cookie": a.cookie or "",
                "nickname": a.nickname or "",
                "vip_type": a.vip_type,
                "vip_expire_at": a.vip_expire_at.strftime("%Y-%m-%d %H:%M:%S") if a.vip_expire_at else None,
                "quota_limit": a.quota_limit,
                "sort_order": a.sort_order,
                "enabled": a.enabled,
            }
            for a in accounts
        ],
    }
    filename = f"accounts_export_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    body = _json.dumps(payload, ensure_ascii=False, indent=2)
    resp = Response(body, mimetype="application/json")
    resp.headers["Content-Disposition"] = f'attachment; filename="{filename}"'
    logger.info("导出账号信息: %d 个账号", len(accounts))
    return resp


@api_bp.route("/accounts/<int:aid>/test", methods=["POST"])
def test_account_login(aid: int):
    """测试指定账号的登录状态，并刷新会员信息

    netease / qq / kugou 平台支持登录测试；其他平台返回暂不支持。
    """
    acc = get_account(aid)
    if not acc:
        return jsonify({"code": 1, "msg": "账号不存在"})

    if acc.platform == APPLE_PLATFORM:
        am = _get_apple_manager()
        if am is None:
            return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
        try:
            res = am.account_subscription(acc.external_id or "")
        except (ValueError, KeyError) as e:
            return jsonify({"code": 1, "msg": str(e).strip("'")})
        except AmdlError as e:
            return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
        data = res.get("account") or acc.to_dict(monthly_downloaded=0)
        vip_text = res.get("vip_text") or data.get("vip_text") or ""
        return jsonify({"code": 0, "msg": f"订阅状态: {vip_text}", "data": data})

    if acc.platform == "qq":
        return _test_qq_account_login(acc)
    if acc.platform == "kugou":
        return _test_kugou_account_login(acc)

    if acc.platform != "netease":
        return jsonify({
            "code": 1,
            "msg": f"该平台（{PLATFORM_NAMES.get(acc.platform, acc.platform)}）暂不支持登录测试",
        })

    try:
        client = _create_client(cookie=acc.cookie)
        info = client.get_account_info()
        if info.get("code") != 200:
            return jsonify({"code": 1, "msg": f"Cookie 无效: {info.get('msg', '未知错误')}"})
        # 刷新昵称/会员类型/到期时间：返回字典统一落库并同步回实例
        refresh_fields, _hint = _refresh_account_info(acc)
        if refresh_fields:
            with db_conn(write=True) as conn:
                models.update_account(conn, acc.id, **refresh_fields)
            for k, v in refresh_fields.items():
                setattr(acc, k, v)
        vip_text = vip_text_for(acc.platform, acc.vip_type)
        return jsonify({
            "code": 0,
            "msg": f"登录成功: {acc.nickname or '未知'} ({vip_text})",
            "data": acc.to_dict(monthly_downloaded=_monthly_downloaded(acc.id)),
        })
    except Exception as e:
        return jsonify({"code": 1, "msg": f"连接网易云API服务失败: {e}"})


def _test_qq_account_login(acc: Account) -> Response:
    """QQ音乐账号登录测试（调 /user/get_vip_info 并刷新会员信息）"""
    try:
        client = _create_client(cookie=acc.cookie, platform="qq")
        info = client.get_user_info()
        if not info.get("ok"):
            return jsonify({"code": 1, "msg": f"Cookie 无效: {info.get('msg', '未知错误')}"})
        # 刷新昵称/绿钻等级/到期时间：返回字典统一落库并同步回实例
        refresh_fields, hint = _refresh_qq_account_info(acc)
        if refresh_fields:
            with db_conn(write=True) as conn:
                models.update_account(conn, acc.id, **refresh_fields)
            for k, v in refresh_fields.items():
                setattr(acc, k, v)
        vip_text = vip_text_for(acc.platform, acc.vip_type)
        nickname = acc.nickname or "未知"
        msg = f"登录成功: {nickname} ({vip_text})"
        if hint:
            msg += f"；{hint}"
        return jsonify({
            "code": 0,
            "msg": msg,
            "data": acc.to_dict(monthly_downloaded=_monthly_downloaded(acc.id)),
        })
    except Exception as e:
        return jsonify({"code": 1, "msg": f"连接QQ音乐API服务失败: {e}"})


def _test_kugou_account_login(acc: Account) -> Response:
    """酷狗音乐账号登录测试（调 /user/detail 并刷新会员信息）"""
    try:
        client = _create_client(cookie=acc.cookie, platform="kugou")
        info = client.get_user_info()
        if not info.get("ok"):
            return jsonify({"code": 1, "msg": f"Cookie 无效: {info.get('msg', '未知错误')}"})
        refresh_fields, hint = _refresh_kugou_account_info(acc)
        if refresh_fields:
            with db_conn(write=True) as conn:
                models.update_account(conn, acc.id, **refresh_fields)
            for k, v in refresh_fields.items():
                setattr(acc, k, v)
        vip_text = vip_text_for(acc.platform, acc.vip_type)
        nickname = acc.nickname or "未知"
        msg = f"登录成功: {nickname} ({vip_text})"
        # 实测 VIP 下载能力（高音质是否生效），帮用户确认登录凭证是否完整
        try:
            cap = client.test_download_capability()
            if cap.get("msg"):
                msg += f"；下载实测: {cap['msg']}"
        except Exception as e:
            logger.warning("酷狗下载能力实测失败 (%s): %s", acc.name, e)
        if hint:
            msg += f"；{hint}"
        return jsonify({
            "code": 0,
            "msg": msg,
            "data": acc.to_dict(monthly_downloaded=_monthly_downloaded(acc.id)),
        })
    except Exception as e:
        return jsonify({"code": 1, "msg": f"连接酷狗音乐API服务失败: {e}"})


@api_bp.route("/accounts/stats")
def accounts_stats():
    """所有账号的本月下载统计（总览页账号卡片用）"""
    accounts = list_accounts(only_enabled=True, order_by_platform=True)
    data = []
    for acc in accounts:
        # Apple 歌曲 account_id 恒为 NULL，不伪造归属：本月已下载返回 null（不适用）
        is_apple = acc.platform == APPLE_PLATFORM
        downloaded = None if is_apple else _monthly_downloaded(acc.id)
        data.append({
            "id": acc.id,
            "platform": acc.platform,
            "platform_name": PLATFORM_NAMES.get(acc.platform, acc.platform),
            "name": acc.name,
            "nickname": acc.nickname,
            "vip_type": acc.vip_type,
            "vip_text": vip_text_for(acc.platform, acc.vip_type),
            "vip_expire_at": acc.vip_expire_at.strftime("%Y-%m-%d %H:%M:%S") if acc.vip_expire_at else None,
            "monthly_downloaded": downloaded,
            "quota_limit": acc.quota_limit,
            "unlimited": acc.quota_limit == 0,
        })
    return jsonify({"code": 0, "data": data})


# ======================================================================
# Apple Music（AMDL）路由辅助
# ======================================================================
_APPLE_PLAYLIST_ID_RE = re.compile(r"pl\.[A-Za-z0-9._-]{1,200}")
# 媒体库歌单 ID（0.11.0 R3-6）：``p.`` 前缀，长度上限 **64**（上游
# /apple-library/playlists/{id}/tracks 对超长 ID 直接 400）。
# 刻意不复用上面 pl. 分支的 200——两者是不同的上游约束。
_APPLE_LIBRARY_ID_MAX = 64
_APPLE_SEARCH_TYPES = {
    "song": "songs", "artist": "songs", "album": "albums", "playlist": "playlists",
}


def _get_apple_manager():
    return current_app.config.get("APPLE_MANAGER")


def _apple_storefront():
    """apple_storefront 非空时显式传 storefront，否则不传（跟随 AMDL）。"""
    raw = str(Setting.get("apple_storefront", "") or "").strip().lower()
    return raw or None


_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


def _apple_log_safe(text: str, limit: int = 300) -> str:
    """日志用：邮箱掩码后截断（不记录用户名、密码、验证码）。"""
    return _EMAIL_RE.sub("***", str(text or ""))[:limit]


def _apple_err_msg(am, e: AmdlError, *, twofa: bool = False) -> str:
    try:
        if am is not None:
            if twofa:
                return am.error_message(e, twofa=True)
            return am.error_message(e)
    except Exception:
        pass
    return f"Apple 服务请求未完成: {e.message or e.code}"


def _apple_err_payload(am, e: AmdlError, *, twofa: bool = False) -> dict:
    """登录/2FA 失败响应：文案 + 原因码（供前端按原因决定是否复位表单）。"""
    reason = ""
    try:
        reason = am.error_reason(e, twofa=twofa) if am is not None else ""
    except Exception:
        reason = ""
    return {"code": 1, "msg": _apple_err_msg(am, e, twofa=twofa),
            "reason_code": str(reason or "")}


def _update_apple_account(acc, data: dict):
    """PUT /api/accounts/<aid> 的 Apple 分支：仅管理员；仅 enabled 可改。

    拒绝 cookie / quota_limit / name（Apple 无 Cookie、不参与额度、名称与 Apple ID 一致）。
    """
    err = _require_admin()
    if err:
        return err
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    if "cookie" in data:
        return jsonify({"code": 1, "msg": "Apple 账号不支持直接设置 Cookie，请重新登录 Apple ID"})
    if "quota_limit" in data:
        return jsonify({"code": 1, "msg": "Apple 账号不参与额度统计，不支持修改月度额度"})
    if "name" in data:
        return jsonify({"code": 1, "msg": "Apple 账号名称与 Apple ID 保持一致，不支持修改"})
    if "enabled" not in data:
        return jsonify({"code": 0, "data": acc.to_dict(monthly_downloaded=0)})
    try:
        out = am.update_account(acc.external_id or "",
                                {"enabled": bool(data.get("enabled"))})
    except (ValueError, KeyError) as e:
        return jsonify({"code": 1, "msg": str(e).strip("'")})
    except AmdlError as e:
        return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
    return jsonify({"code": 0,
                    "msg": "已启用" if data.get("enabled") else "已禁用",
                    "data": out})


def _delete_apple_account(acc):
    """DELETE /api/accounts/<aid> 的 Apple 分支：仅管理员；AMDL 成功后再删本地。"""
    err = _require_admin()
    if err:
        return err
    am = _get_apple_manager()
    if am is None:
        return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
    try:
        am.remove_account(acc.external_id or "")
    except (ValueError, KeyError) as e:
        return jsonify({"code": 1, "msg": str(e).strip("'")})
    except AmdlError as e:
        return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
    logger.info("删除账号: %s (id=%s, apple)", acc.name, acc.id)
    return jsonify({"code": 0, "msg": f"已删除: {acc.name}"})


def _apple_parse_playlist_id(source: str):
    """解析 Apple 歌单链接/ID，返回 (external_id, 错误提示)

    0.11.0（R3-6）扩展 ``p.`` 分支：媒体库歌单（用户自建）是 ``p.`` 前缀，
    与目录歌单 ``pl.`` 是**两套 ID 体系**，需独立解析分支与独立长度上限（64）。
    返回的 ID 前缀决定后续走哪套适配器（目录 → ApplePlaylistAdapter；
    媒体库 → AppleLibraryPlaylistAdapter）。
    """
    text = str(source or "").strip()
    if not text:
        return None, "请输入歌单 ID 或链接"

    # ① 媒体库歌单 p.（必须在 pl. 之前判，否则 pl. 会先命中）
    if text.startswith("p.") and not text.startswith("pl."):
        if not re.fullmatch(r"p\.[A-Za-z0-9._-]+", text):
            return None, "媒体库歌单 ID 格式不正确（应形如 p.xxxxx）"
        if len(text) > _APPLE_LIBRARY_ID_MAX:
            return None, (f"媒体库歌单 ID 过长（{len(text)} > {_APPLE_LIBRARY_ID_MAX}），"
                          "上游会拒绝该 ID")
        return text, ""

    # ② 目录歌单 pl.
    if re.fullmatch(r"pl\.[A-Za-z0-9._-]{1,200}", text):
        return text, ""
    m = _APPLE_PLAYLIST_ID_RE.search(text)
    if m:
        return m.group(0), ""
    if "music.apple.com" in text:
        return None, "暂仅支持目录歌单（含他人分享的 pl.u-）"
    return None, "无法解析 Apple Music 歌单 ID，请粘贴含 pl. 的目录歌单链接"


def _apple_next_meta(group, offset: int):
    """SearchGroup → (next_offset, has_more)；next_offset 为绝对 offset。"""
    if not isinstance(group, dict):
        return None, False
    raw = group.get("next_offset")
    try:
        next_offset = int(raw) if raw is not None else None
    except (TypeError, ValueError):
        next_offset = None
    has_more = next_offset is not None and next_offset > int(offset)
    return next_offset, has_more


def _mark_apple_downloaded(items: list) -> None:
    """给 Apple 搜索歌曲项标注 downloaded（songs 成功或存在在途任务）。"""
    ids = [str(t.get("id")) for t in items if t.get("id") is not None]
    if not ids:
        return
    ph = ", ".join("?" * len(ids))
    with db_conn() as conn:
        rows = conn.execute(
            f"SELECT id FROM songs WHERE id IN ({ph}) "
            "AND platform = 'apple' AND status = 'success'",
            ids,
        ).fetchall()
        marked = {r["id"] for r in rows}
        pending_rows = conn.execute(
            f"SELECT song_id FROM download_tasks WHERE song_id IN ({ph}) "
            f"AND platform = 'apple' AND status IN "
            f"({', '.join('?' * len(ACTIVE_TASK_STATUSES))})",
            ids + list(ACTIVE_TASK_STATUSES),
        ).fetchall()
        marked |= {r["song_id"] for r in pending_rows}
    for t in items:
        t["downloaded"] = str(t.get("id")) in marked


def _apple_search_payload(am, keyword: str, search_type: str, limit: int,
                          offset: int) -> dict:
    client = am.client()
    group_key = _APPLE_SEARCH_TYPES.get(search_type, "songs")
    data = client.search(keyword, types=group_key, storefront=_apple_storefront(),
                         limit=limit, offset=offset) or {}
    group = data.get(group_key) if isinstance(data, dict) else {}
    raw_items = group.get("items") if isinstance(group, dict) else []
    items = []
    for it in raw_items or []:
        if not isinstance(it, dict):
            continue
        tid = it.get("id")
        if tid is None or str(tid) == "":
            continue
        if group_key == "songs":
            items.append({
                "id": str(tid),
                "name": str(it.get("name") or ""),
                "artists": str(it.get("artist_name") or ""),
                "album": str(it.get("album_name") or ""),
                "fee": 0,
                "url": str(it.get("url") or ""),
                "has_more_placeholder": None,
            })
        else:
            items.append({
                "id": str(tid),
                "name": str(it.get("name") or ""),
                "artist": str(it.get("artist_name") or ""),
                "size": _safe_int(it.get("track_count"), 0, lo=0),
                "publish_time": str(it.get("release_date") or ""),
                "url": str(it.get("url") or ""),
            })
    for it in items:
        it.pop("has_more_placeholder", None)
    next_offset, has_more = _apple_next_meta(group, offset)
    page = offset // limit + 1 if limit > 0 else 1
    result = {
        "items": items,
        "total": len(items),
        "page": page,
        "pages": page + 1 if has_more else page,
        "type": search_type if search_type in ("album", "playlist") else "song",
        "has_more": has_more,
        "next_offset": next_offset,
        "storefront": str(data.get("storefront") or "") if isinstance(data, dict) else "",
    }
    if group_key == "songs":
        _mark_apple_downloaded(items)
    return result


def _apple_artwork_url(raw, size: int = 300) -> str:
    """artwork 模板 {w}x{h} → size；替换后仍含 {…} 则返回空串（前端走占位图标）。"""
    url = str(raw or "").strip()
    if not url:
        return ""
    url = url.replace("{w}", str(size)).replace("{h}", str(size))
    return "" if "{" in url else url


def _apple_hot_payload(am, keyword: str, limit: int, offset: int) -> dict:
    """Apple 热门歌单伪榜单：目录搜索 types=playlists → 卡片数组（保持上游顺序）。"""
    client = am.client()
    data = client.search(keyword, types="playlists", storefront=_apple_storefront(),
                         limit=limit, offset=offset) or {}
    group = data.get("playlists") if isinstance(data, dict) else {}
    raw_items = group.get("items") if isinstance(group, dict) else []
    if not isinstance(raw_items, (list, tuple)):
        raw_items = []
    items, seen = [], set()
    for it in raw_items:
        if not isinstance(it, dict):
            continue
        pid = str(it.get("id") or "").strip()
        name = str(it.get("name") or "").strip()
        if not pid or not _APPLE_PLAYLIST_ID_RE.fullmatch(pid) or not name:
            logger.warning("Apple 热门歌单条目无效，已跳过: id=%r name=%r", pid, name)
            continue
        if pid in seen:            # 同页去重，保留首次出现
            continue
        seen.add(pid)
        traits = []
        raw_traits = it.get("audio_traits")
        if isinstance(raw_traits, (list, tuple)):
            for t in raw_traits:
                s = str(t or "").strip()
                if s:
                    traits.append(s)
        items.append({
            "id": pid, "name": name,
            "cover_img_url": _apple_artwork_url(it.get("artwork_url")),
            "creator": str(it.get("artist_name") or "").strip(),
            "url": str(it.get("url") or "").strip(),
            "audio_traits": traits,
            "addable": True,
        })
    next_offset, has_more = _apple_next_meta(group, offset)
    page = offset // limit + 1 if limit > 0 else 1
    return {"items": items, "total": len(items), "page": page, "limit": limit,
            "pages": page + 1 if has_more else page,
            "has_more": has_more, "next_offset": next_offset,
            "keyword": keyword, "pseudo": True,
            "notice": "关键词聚合，非官方榜单；顺序为 Apple 相关性",
            "storefront": str(data.get("storefront") or "") if isinstance(data, dict) else ""}


def _apple_collection(am, cid: str, kind: str) -> tuple[dict | None, str]:
    """取 Apple 专辑/歌单详情，返回 (data, 错误文案)。"""
    client = am.client()
    sf = _apple_storefront()
    try:
        if kind == "playlist":
            return client.playlist(cid, storefront=sf) or {}, ""
        return client.album(cid, storefront=sf) or {}, ""
    except AmdlError as e:
        return None, _apple_err_msg(am, e)


def _apple_collection_items(detail: dict) -> list:
    tracks = detail.get("tracks") if isinstance(detail, dict) else []
    items = []
    for t in tracks or []:
        if not isinstance(t, dict):
            continue
        tid = t.get("id")
        if tid is None or str(tid) == "":
            logger.warning("Apple 曲目缺少 id，已跳过: name=%r", t.get("name"))
            continue
        items.append({
            "id": str(tid),
            "name": str(t.get("name") or ""),
            "artists": str(t.get("artist_name") or ""),
            "fee": 0,
            "url": str(t.get("url") or ""),
            "disc_number": _safe_int(t.get("disc_number"), 0, lo=0),
            "track_number": _safe_int(t.get("track_number"), 0, lo=0),
            "duration_ms": _safe_int(t.get("duration_ms"), 0, lo=0),
        })
    return items


# ======================================================================
# 发现接口（排行榜 / 热门歌单 / 分类）
# ======================================================================
# 分类兜底清单：上游分类接口异常时返回，保证前端下拉永远可用
_DISCOVER_CATEGORY_FALLBACK = [
    "全部", "华语", "流行", "摇滚", "民谣", "电子", "说唱", "轻音乐", "爵士", "乡村", "古典",
]
# order 白名单（D7=A：非法值显式 400，不静默吞成 hot）
_DISCOVER_ORDER_WHITELIST = ("hot", "new")
# cat 长度上限：分类名来自上游且回写上游 query，超长一律截断（防注入/异常长度）
_DISCOVER_CAT_MAX_LEN = 32
# Apple 热门歌单伪榜单预设关键词（首项为默认关键词；前端 APPLE_HOT_DEFAULT 必须与此处首项一致）
_APPLE_HOT_KEYWORDS = [
    "热门歌单", "热门", "流行", "热歌", "华语流行", "欧美流行", "日本流行", "韩国流行",
    "独立", "摇滚", "民谣", "电子", "说唱", "爵士", "古典", "轻音乐",
]
# AMDL 目录搜索每页上限（上游 searchMaxLimit=50）
_APPLE_HOT_LIMIT_MAX = 50


@api_bp.route("/discover/toplists")
def discover_toplists():
    """获取官方排行榜列表

    参数：platform（netease 默认 / qq / kugou，非白名单回落 netease）
    返回：{"code":0,"data":[{id,name,description,update_frequency,
                            cover_img_url,track_count,addable?}]}
    """
    platform, err = _platform_or_error(PLATFORMS)
    if err:
        return err
    try:
        client = _get_client(platform)
        lists = client.get_toplists()
        return jsonify({"code": 0, "data": lists})
    except Exception as e:
        logger.exception("获取排行榜失败: %s", e)
        return jsonify({"code": 1, "msg": str(e)})


@api_bp.route("/discover/playlists")
def discover_playlists():
    """获取热门/分类歌单（支持分页）

    参数：
        platform: netease 默认 / qq / kugou / apple
        cat: 分类名（默认「全部」，去空白且截断至 32 字符；Apple 为预设关键词白名单，
            缺省/空串回落「热门歌单」，非法值 400）
        limit: 每页数量（默认 20，夹取 1..100；Apple 1..50）
        order: hot（默认）/ new，其他值 400（Apple 无语义，仅保留校验）
        page: 页码（默认 1，夹取 1..10000；Apple 仅用于缺省 offset 推算）
        offset: 仅 Apple；≥0，优先于 page
    返回：
        {"code":0,"data":[...],"total":N,"page":P,"limit":L,"pages":ceil(N/L)}
        Apple 额外返回 has_more / next_offset / keyword / pseudo / notice / storefront
    """
    platform, err = _platform_or_error(SEARCH_PLATFORMS)
    if err:
        return err
    if platform == APPLE_PLATFORM:
        cat = (request.args.get("cat") or "").strip()
        cat = cat[:_DISCOVER_CAT_MAX_LEN] or _APPLE_HOT_KEYWORDS[0]
        if cat not in _APPLE_HOT_KEYWORDS:
            return jsonify({"code": 1, "msg": "不支持的关键词"}), 400
        limit = _safe_int(request.args.get("limit", 20), 20, lo=1,
                          hi=_APPLE_HOT_LIMIT_MAX)
        page = _safe_int(request.args.get("page", 1), 1, lo=1, hi=10000)
        order = (request.args.get("order") or "hot").strip().lower()
        if order not in _DISCOVER_ORDER_WHITELIST:
            return jsonify({"code": 1, "msg": "order 仅支持 hot / new"}), 400
        offset = _safe_int(request.args.get("offset"), (page - 1) * limit, lo=0)
        am = _get_apple_manager()
        if am is None:
            return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
        try:
            payload = _apple_hot_payload(am, cat, limit, offset)
        except AmdlError as e:
            return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
        except Exception as e:
            logger.exception("获取 Apple 热门歌单失败: %s", e)
            return jsonify({"code": 1, "msg": str(e)})
        data = payload.pop("items")
        return jsonify({"code": 0, "data": data, **payload})
    cat = (request.args.get("cat") or "全部").strip() or "全部"
    cat = cat[:_DISCOVER_CAT_MAX_LEN]
    limit = _safe_int(request.args.get("limit", 20), 20, lo=1, hi=100)
    page = _safe_int(request.args.get("page", 1), 1, lo=1, hi=10000)
    order = (request.args.get("order") or "hot").strip().lower()
    if order not in _DISCOVER_ORDER_WHITELIST:
        return jsonify({
            "code": 1,
            "msg": "order 仅支持 hot / new",
        }), 400
    offset = (page - 1) * limit
    try:
        client = _get_client(platform)
        playlists, total = client.get_hot_playlists(
            cat=cat, limit=limit, order=order, offset=offset)
        pages = (total + limit - 1) // limit if limit > 0 else 0
        return jsonify({
            "code": 0,
            "data": playlists,
            "total": total,
            "page": page,
            "limit": limit,
            "pages": pages,
        })
    except Exception as e:
        logger.exception("获取热门歌单失败: %s", e)
        return jsonify({"code": 1, "msg": str(e)})


@api_bp.route("/discover/categories")
def discover_categories():
    """获取歌单分类名列表（「全部」恒在首位；Apple 返回预设关键词词表，无「全部」）

    参数：platform（netease 默认 / qq / kugou / apple）
    返回：{"code":0,"data":["全部","华语",...]}
    上游异常时回退固定 11 项，保证下拉可用。
    """
    platform, err = _platform_or_error(SEARCH_PLATFORMS)
    if err:
        return err
    if platform == APPLE_PLATFORM:
        # 必须在通用「全部」置首归一之前 return；静态返回，不调用 AMDL
        return jsonify({"code": 0, "data": list(_APPLE_HOT_KEYWORDS)})
    try:
        client = _get_client(platform)
        cats = client.get_playlist_categories()
        # 去重保序 + 「全部」置首：netease 上游不含「全部」，qq/kugou 自带，
        # 统一在路由层归一，前端无需按平台分支
        names: list[str] = []
        seen: set[str] = set()
        for c in cats or []:
            if not isinstance(c, dict):
                continue
            name = str(c.get("name") or "").strip()
            if not name or name in seen:
                continue
            seen.add(name)
            names.append(name)
        if "全部" in seen:
            names.remove("全部")
        names.insert(0, "全部")
        return jsonify({"code": 0, "data": names})
    except Exception as e:
        logger.exception("获取歌单分类失败: %s", e)
        return jsonify({"code": 0, "data": list(_DISCOVER_CATEGORY_FALLBACK)})


# ======================================================================
# 歌曲搜索（三平台共用；平台由请求体 platform 指定）
# ======================================================================
@api_bp.route("/discover/search", methods=["POST"])
def discover_search():
    """搜索歌曲或专辑（展示用，不下载，不应用排除过滤）

    请求体：{"keyword":"周杰伦", "type":"song|artist|album", "limit":50, "offset":0,
              "platform":"netease|qq|kugou"}
        - type=song/artist: 搜索单曲（type=1）
        - type=album: 搜索专辑（type=10）
        - platform 缺省/非法值回落 netease（_req_platform 白名单）

    返回歌曲模式：
        {"code":0, "data":{"items":[{"id","name","artists","album","fee","downloaded"}],
                            "total":N, "page":P, "pages":P, "type":"song"}}
    返回专辑模式：
        {"code":0, "data":{"items":[{"id","name","artist","size","publish_time"}],
                            "total":N, "page":P, "pages":P, "type":"album"}}
    """
    data = _json_body()
    keyword = (data.get("keyword") or "").strip()
    platform, err = _platform_or_error(SEARCH_PLATFORMS)
    if err:
        return err
    search_type = (data.get("type") or "song").strip()
    allowed_types = ("song", "artist", "album", "playlist") if platform == APPLE_PLATFORM else ("song", "artist", "album")
    if search_type not in allowed_types:
        search_type = "song"
    limit = _safe_int(data.get("limit", 50), 50, lo=1, hi=100)
    offset = _safe_int(data.get("offset", 0), 0, lo=0)
    page = offset // limit + 1 if limit > 0 else 1
    if not keyword:
        return jsonify({"code": 1, "msg": "请输入搜索关键词"})

    if platform == APPLE_PLATFORM:
        am = _get_apple_manager()
        if am is None:
            return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
        try:
            payload = _apple_search_payload(am, keyword, search_type, limit, offset)
            return jsonify({"code": 0, "data": payload})
        except AmdlError as e:
            return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
        except Exception as e:
            logger.exception("Apple 搜索失败: %s", e)
            return jsonify({"code": 1, "msg": f"搜索失败: {e}"})

    try:
        client = _get_client(platform)
        if search_type == "album":
            res = client.search_albums(keyword, limit=limit, offset=offset)
            items = res.get("items") or []
            total = res.get("total", 0)
            pages = (total + limit - 1) // limit if limit > 0 else 0
            return jsonify({
                "code": 0,
                "data": {
                    "items": items,
                    "total": total,
                    "page": page,
                    "pages": pages,
                    "type": "album",
                },
            })
        else:
            res = client.search_songs(keyword, limit=limit, offset=offset)
            items = res.get("items") or []
            total = res.get("total", 0)
            pages = (total + limit - 1) // limit if limit > 0 else 0
    except Exception as e:
        logger.exception("搜索失败: %s", e)
        return jsonify({"code": 1, "msg": str(e)})

    # 标记已下载/进行中（仅歌曲模式需要；song_id 统一 str + platform 维度查询）
    # 同一只读连接内两条 SELECT；IN 占位符按列表长度动态拼接
    downloaded_ids = set()
    if items:
        ids = [str(t["id"]) for t in items if t.get("id")]
        if ids:
            ph = ", ".join("?" * len(ids))
            with db_conn() as conn:
                rows = conn.execute(
                    f"SELECT id FROM songs WHERE id IN ({ph}) "
                    "AND platform = ? AND status = 'success'",
                    ids + [platform],
                ).fetchall()
                downloaded_ids = {r["id"] for r in rows}
                pending_rows = conn.execute(
                    f"SELECT song_id FROM download_tasks WHERE song_id IN ({ph}) "
                    f"AND platform = ? AND status IN "
                    f"({', '.join('?' * len(ACTIVE_TASK_STATUSES))})",
                    ids + [platform, *ACTIVE_TASK_STATUSES],
                ).fetchall()
                downloaded_ids |= {r["song_id"] for r in pending_rows}

    result_items = []
    for t in items:
        t2 = dict(t)
        # 统一 str 化后比较：网易云 search_songs 返回 int id，不 str 化会恒 False
        t2["downloaded"] = str(t.get("id")) in downloaded_ids
        result_items.append(t2)
    return jsonify({
        "code": 0,
        "data": {
            "items": result_items,
            "total": total,
            "page": page,
            "pages": pages,
            "type": "song",
        },
    })


@api_bp.route("/discover/search-download", methods=["POST"])
def discover_search_download():
    """搜索并批量下载当前页歌曲（应用搜索场景的排除过滤）

    请求体：{"keyword":"周杰伦", "limit":50, "offset":0}
    返回：{"code":0, "data":{"enqueued","excluded","skipped","total"}, "msg":"..."}
    """
    data = _json_body()
    keyword = (data.get("keyword") or "").strip()
    platform, err = _platform_or_error(SEARCH_PLATFORMS)
    if err:
        return err
    limit = _safe_int(data.get("limit", 50), 50, lo=1, hi=100)
    offset = _safe_int(data.get("offset", 0), 0, lo=0)
    if not keyword:
        return jsonify({"code": 1, "msg": "请输入搜索关键词"})

    tm = _get_task_manager()
    if platform == APPLE_PLATFORM:
        search_type = (data.get("type") or "song").strip()
        if search_type not in ("song", "artist"):
            return jsonify({"code": 1, "msg": "Apple Music 搜索批量下载仅支持歌曲"})
        am = _get_apple_manager()
        if am is None:
            return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
        try:
            payload = _apple_search_payload(am, keyword, "song", limit, offset)
        except AmdlError as e:
            return jsonify({"code": 1, "msg": _apple_err_msg(am, e)})
        except Exception as e:
            logger.exception("Apple 搜索下载失败: %s", e)
            return jsonify({"code": 1, "msg": f"搜索失败: {e}"})
        items = payload.get("items") or []
        total = len(items)
        enqueued = 0
        excluded = 0
        skipped = 0
        scope_on = tm._exclude_enabled("search")
        for it in items:
            _name = str(it.get("name") or "")
            _art = str(it.get("artists") or "")
            if scope_on and tm._should_exclude(_name, _art):
                excluded += 1
                continue
            url = str(it.get("url") or "").strip()
            if not url:
                skipped += 1
                continue
            ok, _reason = tm.enqueue_apple_task(
                str(it.get("id") or ""), _name, _art, url,
                storefront=_apple_storefront(), playlist_name=f"搜索: {keyword}",
                skip_existing=True, skip_failed=True)
            if ok:
                enqueued += 1
            else:
                skipped += 1
        result = {"enqueued": enqueued, "excluded": excluded,
                  "skipped": skipped, "total": total}
        msg = (f"共 {result['total']} 首：入队 {result['enqueued']}，排除 {result['excluded']}，"
               f"跳过(已下载/进行中/曾失败) {result['skipped']}")
        return jsonify({"code": 0, "data": result, "msg": msg})
    try:
        result = tm.search_and_download(keyword, limit=limit, offset=offset, platform=platform)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)})
    msg = (f"共 {result['total']} 首：入队 {result['enqueued']}，排除 {result['excluded']}，"
           f"跳过(已下载/进行中/曾失败) {result['skipped']}")
    return jsonify({"code": 0, "data": result, "msg": msg})


@api_bp.route("/discover/album-songs")
def discover_album_songs():
    """获取专辑内歌曲列表（展示用，不下载、不应用排除过滤）

    参数：album_id（必填，字符串透传）、platform（默认 netease，白名单回落）
    返回：{"code":0, "data": {"items": [{"id","name","artists","fee"}], "total": N}}
    """
    album_id = (request.args.get("album_id") or "").strip()
    if not album_id:
        return jsonify({"code": 1, "msg": "缺少 album_id"})
    platform, err = _platform_or_error(SEARCH_PLATFORMS)
    if err:
        return err
    if platform == APPLE_PLATFORM:
        kind = (request.args.get("kind") or "album").strip().lower()
        if kind not in ("album", "playlist"):
            kind = "album"
        am = _get_apple_manager()
        if am is None:
            return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
        detail, emsg = _apple_collection(am, album_id, kind)
        if emsg:
            return jsonify({"code": 1, "msg": emsg})
        items = _apple_collection_items(detail)
        return jsonify({"code": 0, "data": {
            "items": items, "total": len(items),
            "kind": kind,
            "url": str(detail.get("url") or ""),
            "name": str(detail.get("title") or ""),
            "artist": str(detail.get("artist_name") or ""),
            "storefront": str(detail.get("storefront") or ""),
            "track_count": _safe_int(detail.get("track_count"), len(items), lo=0),
        }})

    try:
        client = _get_client(platform)
        tracks = client.get_album_songs(album_id)
        # 上游数组逐个归一（不列表推导式，遵循项目约定）
        items = []
        for t in tracks or []:
            if not isinstance(t, dict):
                continue
            tid = t.get("id")
            if tid is None or str(tid) == "":
                logger.warning("专辑 %s 存在无 id 曲目，已跳过: name=%r",
                               album_id, t.get("name"))
                continue
            items.append({
                "id": str(tid),
                "name": t.get("name") or "",
                "artists": t.get("artists") or "",
                "fee": _safe_int(t.get("fee"), 0, lo=0, hi=100),
            })
        return jsonify({"code": 0, "data": {"items": items, "total": len(items)}})
    except Exception as e:
        logger.exception("获取专辑曲目失败: %s", e)
        return jsonify({"code": 1, "msg": str(e)})


@api_bp.route("/discover/album-download", methods=["POST"])
def discover_album_download():
    """下载专辑内全部歌曲（应用搜索场景的排除过滤）

    请求体：{"album_id":"123" 或 "0041WVfh2vtlJE", "album_name":"范特西", "platform":...}
    album_id 字符串透传：netease 为数字 ID，QQ 为 albummid（非数字字符串）
    返回：{"code":0, "data":{"enqueued","excluded","skipped","total"}, "msg":"..."}
    """
    data = _json_body()
    album_id = (data.get("album_id") or "").strip() or None
    album_name = (data.get("album_name") or "").strip()
    if not album_id:
        return jsonify({"code": 1, "msg": "缺少 album_id"})
    platform, err = _platform_or_error(SEARCH_PLATFORMS)
    if err:
        return err
    tm = _get_task_manager()
    if platform == APPLE_PLATFORM:
        kind = (data.get("kind") or "album").strip().lower()
        if kind not in ("album", "playlist"):
            kind = "album"
        am = _get_apple_manager()
        if am is None:
            return jsonify({"code": 1, "msg": "Apple Music 服务未初始化"})
        detail, emsg = _apple_collection(am, album_id, kind)
        if emsg:
            return jsonify({"code": 1, "msg": emsg})
        items = _apple_collection_items(detail)
        total = len(items)
        enqueued = 0
        excluded = 0
        skipped = 0
        title = str(detail.get("title") or album_name or album_id)
        scope_on = tm._exclude_enabled("search")
        prefix = "歌单" if kind == "playlist" else "专辑"
        pl_name = f"{prefix}: {title}"
        for it in items:
            _name = str(it.get("name") or "")
            _art = str(it.get("artists") or "")
            if scope_on and tm._should_exclude(_name, _art):
                excluded += 1
                logger.info("Apple 下载跳过(命中排除关键字): %s - %s", _art, _name)
                continue
            url = str(it.get("url") or "").strip()
            if not url:
                skipped += 1
                continue
            ok, _reason = tm.enqueue_apple_task(
                str(it.get("id") or ""), _name, _art, url,
                storefront=_apple_storefront(), resource_kind=kind,
                resource_id=album_id, playlist_name=pl_name,
                skip_existing=True, skip_failed=True)
            if ok:
                enqueued += 1
            else:
                skipped += 1
        result = {"enqueued": enqueued, "excluded": excluded,
                  "skipped": skipped, "total": total}
        msg = (f"{prefix}共 {result['total']} 首：入队 {result['enqueued']}，"
               f"排除 {result['excluded']}，跳过(已下载/进行中/曾失败) {result['skipped']}")
        return jsonify({"code": 0, "data": result, "msg": msg})
    try:
        result = tm.download_album(album_id, album_name, platform=platform)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)})
    msg = (f"专辑共 {result['total']} 首：入队 {result['enqueued']}，排除 {result['excluded']}，"
           f"跳过(已下载/进行中/曾失败) {result['skipped']}")
    return jsonify({"code": 0, "data": result, "msg": msg})


@api_bp.route("/discover/download-song", methods=["POST"])
def discover_download_song():
    """下载单首歌曲（用户主动选择，不应用排除过滤）

    请求体：{"song_id":"123" 或 "003rJSwm3TechU", "name":"...", "artists":"...", "fee":0, "platform":...}
    song_id 字符串透传：netease 为数字 ID，QQ 为 songmid（非数字字符串）
    """
    data = _json_body()
    song_id = data.get("song_id")
    song_id = str(song_id).strip() if song_id is not None else ""
    name = (data.get("name") or "").strip()
    artists = (data.get("artists") or "").strip()
    fee = _safe_int(data.get("fee", 0), 0, lo=0, hi=100)
    if not song_id:
        return jsonify({"code": 1, "msg": "缺少 song_id"})
    platform, err = _platform_or_error(SEARCH_PLATFORMS)
    if err:
        return err

    tm = _get_task_manager()
    if platform == APPLE_PLATFORM:
        url = str(data.get("url") or "").strip()
        if not url:
            return jsonify({"code": 1, "msg": "缺少 Apple 曲目链接（请从搜索结果点击下载）"})
        ok, reason = tm.enqueue_apple_task(
            song_id, name, artists, url, storefront=_apple_storefront(),
            playlist_name="搜索单曲", fee=fee, skip_existing=True)
        if ok:
            return jsonify({"code": 0, "msg": f"已加入下载队列: {name}"})
        if reason:
            return jsonify({"code": 1, "msg": reason})
        return jsonify({"code": 1, "msg": "该歌曲已下载或正在下载中"})
    ok = tm.download_single_song(song_id, name, artists, fee, platform=platform)
    if ok:
        return jsonify({"code": 0, "msg": f"已加入下载队列: {name}"})
    return jsonify({"code": 1, "msg": "该歌曲已下载或正在下载中"})


# ======================================================================
# 用户管理接口（仅管理员）
# ======================================================================
def _require_admin():
    """校验当前用户是否为管理员，失败返回 (response, status) 元组"""
    user = current_user()
    if not user or not user.is_admin:
        return jsonify({"code": 403, "msg": "仅管理员可访问"}), 403
    return None


@api_bp.route("/users/me/password", methods=["POST"])
def change_my_password():
    """当前用户自助修改密码

    请求体：{"old_password":"xxx", "new_password":"xxx"}
    首登强制改密场景由此接口解锁（_api_require_login 对本接口豁免拦截）；
    须验证旧密码，新密码 ≥6 位且不得与旧密码相同。成功后清除
    must_change_password 标记。
    """
    user = current_user()
    if not user:
        return jsonify({"code": 401, "msg": "未登录或登录已过期"}), 401
    data = _json_body()
    old_pwd = data.get("old_password") or ""
    new_pwd = data.get("new_password") or ""
    if not user.check_password(old_pwd):
        return jsonify({"code": 1, "msg": "旧密码错误"})
    if len(new_pwd) < 6:
        return jsonify({"code": 1, "msg": "密码长度至少 6 位"})
    if new_pwd == old_pwd:
        return jsonify({"code": 1, "msg": "新密码不能与旧密码相同"})
    user.set_password(new_pwd)
    user.must_change_password = False
    # 密码哈希与强制改密标记同一条 UPDATE
    with db_conn(write=True) as conn:
        models.update_user(conn, user.id,
                           password_hash=user.password_hash,
                           must_change_password=False)
    # 身份已验证即清登录限速计数（与 views.change_password 行为对齐）
    _clear_login_failures(_login_key(user.username))
    logger.info("用户 %s 修改了自己的密码", user.username)
    return jsonify({"code": 0, "msg": "密码已修改"})


@api_bp.route("/users")
def list_users():
    """获取用户列表（仅管理员）"""
    err = _require_admin()
    if err:
        return err
    users = models.list_users()
    return jsonify({"code": 0, "data": [u.to_dict() for u in users]})


@api_bp.route("/users", methods=["POST"])
def add_user():
    """创建用户（仅管理员）

    请求体：{"username":"xxx", "password":"xxx", "is_admin":false}
    """
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    is_admin = bool(data.get("is_admin", False))
    if not username or not password:
        return jsonify({"code": 1, "msg": "用户名和密码不能为空"})
    if len(password) < 6:
        return jsonify({"code": 1, "msg": "密码长度至少 6 位"})
    if get_user_by_username(username):
        return jsonify({"code": 1, "msg": f"用户名 '{username}' 已存在"})

    user = User(username=username, is_admin=is_admin, enabled=True)
    user.set_password(password)
    try:
        user.id = models.create_user(user)
    except sqlite3.IntegrityError:
        # 并发竞态：查重与 INSERT 之间被他人抢占（唯一约束兜底）
        return jsonify({"code": 1, "msg": f"用户名 '{username}' 已被占用，请重试"})
    logger.info("创建用户: %s (管理员=%s)", username, is_admin)
    return jsonify({"code": 0, "msg": f"用户 '{username}' 已创建", "data": user.to_dict()})


@api_bp.route("/users/<int:uid>", methods=["PUT"])
def update_user(uid: int):
    """更新用户信息（仅管理员）

    请求体（任选字段）：
        {"username":"新用户名", "is_admin":bool, "enabled":bool, "password":"新密码"}
    注意：管理员可重置任意用户密码、可改任意用户（含自己）的用户名；
    当前用户不能取消自己的管理员身份。改名不中断会话（会话键为 uid），
    但网关模式下用户名是免密登录的匹配键，改名后该账号需手动登录。
    """
    err = _require_admin()
    if err:
        return err
    user = get_user(uid)
    if not user:
        return jsonify({"code": 1, "msg": "用户不存在"})

    data = _json_body()
    me = current_user()
    changes: dict = {}
    renamed_from: str | None = None

    # 修改用户名（管理员可改任意用户，含自己）
    # 唯一约束兜底：先查重再 UPDATE，避免并发改名撞名时抛 IntegrityError 500
    if "username" in data:
        new_name = str(data.get("username") or "").strip()
        if not new_name:
            return jsonify({"code": 1, "msg": "用户名不能为空"})
        # 前端 maxlength 仅体验层；SQLite 不校验 VARCHAR(50)，必须后端拦
        if len(new_name) > 50:
            return jsonify({"code": 1, "msg": "用户名长度不能超过 50 个字符"})
        if any(ord(c) < 0x20 or ord(c) == 0x7F for c in new_name):
            return jsonify({"code": 1, "msg": "用户名含非法字符"})
        if new_name != user.username:
            if get_user_by_username_excluding(new_name, user.id):
                return jsonify({"code": 1, "msg": f"用户名 '{new_name}' 已存在"})
            renamed_from = user.username
            changes["username"] = new_name

    # 修改密码（管理员重置任意用户密码；重置即视为脱离默认密码态）
    if "password" in data:
        new_pwd = data["password"] or ""
        if len(new_pwd) < 6:
            return jsonify({"code": 1, "msg": "密码长度至少 6 位"})
        user.set_password(new_pwd)
        changes["password_hash"] = user.password_hash
        changes["must_change_password"] = False

    # 修改管理员身份（不能取消自己的管理员身份）
    if "is_admin" in data:
        new_is_admin = bool(data["is_admin"])
        if me and me.id == user.id and not new_is_admin:
            return jsonify({"code": 1, "msg": "不能取消自己的管理员身份"})
        changes["is_admin"] = new_is_admin

    # 修改启用状态（不能禁用自己）
    if "enabled" in data:
        new_enabled = bool(data["enabled"])
        if me and me.id == user.id and not new_enabled:
            return jsonify({"code": 1, "msg": "不能禁用自己的账号"})
        changes["enabled"] = new_enabled

    if changes:
        try:
            with db_conn(write=True) as conn:
                models.update_user(conn, uid, **changes)
        except sqlite3.IntegrityError:
            # 并发竞态：查重与 UPDATE 之间被他人抢占（唯一约束兜底）
            return jsonify({"code": 1, "msg":
                            f"用户名 '{changes.get('username')}' 已被占用，请重试"})
        for k, v in changes.items():
            setattr(user, k, v)
        if renamed_from:
            # 旧用户名下的登录失败计数已无意义（10 分钟窗口外本会自失效）
            _clear_login_failures(_login_key(renamed_from))
            logger.info("用户改名: %s -> %s (操作人: %s)",
                        renamed_from, user.username, me.username if me else "unknown")

    logger.info("更新用户: %s", user.username)
    payload = user.to_dict()
    # is_self：前端据此决定是否整页刷新（顶部用户名由 base.html 服务端渲染，
    # 改自己的名字后必须刷新才能看到新值）
    payload["is_self"] = bool(me and me.id == user.id)
    return jsonify({"code": 0, "msg": "用户信息已更新", "data": payload})


@api_bp.route("/users/<int:uid>", methods=["DELETE"])
def delete_user(uid: int):
    """删除用户（仅管理员）

    限制：不能删除自己；不能删除最后一个管理员
    """
    err = _require_admin()
    if err:
        return err
    user = get_user(uid)
    if not user:
        return jsonify({"code": 1, "msg": "用户不存在"})

    me = current_user()
    if me and me.id == user.id:
        return jsonify({"code": 1, "msg": "不能删除自己"})

    # 不能删除最后一个管理员
    if user.is_admin:
        admin_count = models.count_enabled_admins()
        if admin_count <= 1:
            return jsonify({"code": 1, "msg": "不能删除最后一个管理员"})

    with db_conn(write=True) as conn:
        models.delete_user(conn, uid)
    logger.info("删除用户: %s", user.username)
    return jsonify({"code": 0, "msg": f"用户 '{user.username}' 已删除"})


@api_bp.route("/users/<int:uid>/bind-fnos", methods=["POST"])
def bind_user_fnos(uid: int):
    """把宿主账号绑定到飞牛用户 UID（仅管理员、仅网关模式）

    请求体（可选）：{"fnos_uid":"1000"}
    - 缺省取当前请求头 X-Trim-Userid（管理员在飞牛里打开本页即可一键绑定）；
    - 显式传 fnos_uid 供"用户名与飞牛账号不同"或批量维护时手工绑定。

    安全：TCP 模式下 X-Trim-* 头可被任意客户端伪造，故整体拒绝（403）——
    否则等于把"冒领免密身份"的入口开放给公网。
    """
    err = _require_admin()
    if err:
        return err
    ident = _gateway_identity()
    if ident is None:
        return jsonify({"code": 403, "msg": "仅飞牛网关模式下可绑定飞牛账号"}), 403
    user = get_user(uid)
    if not user:
        return jsonify({"code": 1, "msg": "用户不存在"})

    data = _json_body()
    fnos_uid = _clean_fnos_uid(data.get("fnos_uid")) or _clean_fnos_uid(ident["uid"])
    if not fnos_uid:
        return jsonify({"code": 1, "msg": "未取得飞牛 UID，请手工填写"})

    occupied = get_user_by_fnos_uid_excluding(fnos_uid, user.id)
    if occupied:
        return jsonify({"code": 1,
                        "msg": f"飞牛账号 UID {fnos_uid} 已绑定到用户 '{occupied.username}'"})

    try:
        with db_conn(write=True) as conn:
            models.update_user(conn, uid, fnos_uid=fnos_uid)
    except sqlite3.IntegrityError:
        return jsonify({"code": 1, "msg": "绑定关系已被占用，请刷新后重试"})
    user.fnos_uid = fnos_uid

    me = current_user()
    logger.info("绑定飞牛账号: 用户 %s <- UID %s (操作人: %s)",
                user.username, fnos_uid, me.username if me else "unknown")
    return jsonify({"code": 0, "msg": f"已绑定到飞牛 UID {fnos_uid}", "data": user.to_dict()})


@api_bp.route("/users/<int:uid>/bind-fnos", methods=["DELETE"])
def unbind_user_fnos(uid: int):
    """解除宿主账号与飞牛 UID 的绑定（仅管理员、仅网关模式）

    解绑后该账号回退到"按用户名匹配"的存量逻辑；用户名与飞牛账号不一致时
    需手动输入密码登录。
    """
    err = _require_admin()
    if err:
        return err
    if _gateway_identity() is None:
        return jsonify({"code": 403, "msg": "仅飞牛网关模式下可解除飞牛账号绑定"}), 403
    user = get_user(uid)
    if not user:
        return jsonify({"code": 1, "msg": "用户不存在"})
    if not user.fnos_uid:
        return jsonify({"code": 0, "msg": "该用户未绑定飞牛账号", "data": user.to_dict()})

    old_uid = user.fnos_uid
    with db_conn(write=True) as conn:
        models.update_user(conn, uid, fnos_uid=None)
    user.fnos_uid = None
    me = current_user()
    logger.info("解除飞牛绑定: 用户 %s 原 UID %s (操作人: %s)",
                user.username, old_uid, me.username if me else "unknown")
    return jsonify({"code": 0, "msg": "已解除飞牛账号绑定", "data": user.to_dict()})


# ======================================================================
# 导入歌单（清单文件 / 跨平台歌单链接 → 匹配确认 → 入队）
# ======================================================================
_IMPORT_PLATFORMS = ("netease", "qq", "kugou")


def _get_import_manager():
    return current_app.config.get("IMPORT_MANAGER")


@api_bp.route("/import/templates/<fmt>")
def download_import_template(fmt: str):
    """下载清单模板（csv / m3u8 / txt）；CSV 带 BOM 方便 Excel 直接打开。"""
    from urllib.parse import quote
    from core.import_list import TEMPLATES
    key = str(fmt or "").lower()
    item = TEMPLATES.get(key)
    if not item:
        return jsonify({"code": 1, "msg": "不支持的模板格式（可选 csv / m3u8 / txt）"}), 404
    filename, content, mime = item
    data = ("\ufeff" + content) if key == "csv" else content
    resp = Response(data.encode("utf-8"), content_type=mime)
    resp.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(filename)}"
    return resp


@api_bp.route("/import/batches", methods=["POST"])
def create_import_batch():
    """创建导入批次：支持文件上传（multipart）、粘贴文本（JSON）与歌单链接（JSON）。

    multipart 字段：file、platform、name
    JSON：{source_type: text|link, platform, content|link, format?, name?}
    """
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    from core import import_list
    from import_manager import MAX_IMPORT_BYTES, MAX_IMPORT_ROWS

    upload = request.files.get("file")
    if upload is not None:
        raw = upload.read(MAX_IMPORT_BYTES + 1)
        if len(raw) > MAX_IMPORT_BYTES:
            limit_mb = MAX_IMPORT_BYTES // (1024 * 1024)
            return jsonify({"code": 1, "msg": f"清单文件过大（上限 {limit_mb} MB）"}), 400
        filename = upload.filename or ""
        rows = import_list.parse_file(filename, raw)
        platform = (request.form.get("platform") or "qq").strip().lower()
        base_name = filename.rsplit(".", 1)[0] if "." in filename else filename
        name = (request.form.get("name") or "").strip() or base_name or "清单导入"
        source_type, source_ref = "file", filename
    else:
        data = _json_body()
        platform = (data.get("platform") or "qq").strip().lower()
        source_type = (data.get("source_type") or "text").strip().lower()
        if source_type == "link":
            link = (data.get("link") or "").strip()
            if not link:
                return jsonify({"code": 1, "msg": "请输入歌单链接"})
            if len(link) > 2000:
                return jsonify({"code": 1, "msg": "歌单链接过长"}), 400
            try:
                info = im.fetch_link_playlist(link)
            except ValueError as e:
                return jsonify({"code": 1, "msg": str(e)})
            except Exception as e:
                logger.exception("导入歌单链接解析失败: %s", e)
                return jsonify({"code": 1, "msg": f"获取歌单曲目失败: {e}"})
            if info["source_platform"] == platform:
                pname = PLATFORM_NAMES.get(platform, platform)
                return jsonify({
                    "code": 0,
                    "data": {"same_platform": True, "source_platform": info["source_platform"],
                             "name": info["name"], "link": link},
                    "msg": f"来源与下载平台同为「{pname}」，建议直接用「添加歌单」页签同步，无需逐首匹配",
                })
            rows = info["rows"]
            name = (data.get("name") or "").strip() or info["name"]
            source_ref = link
        else:
            text = data.get("content") or ""
            if not isinstance(text, str):
                text = str(text)
            if len(text.encode("utf-8")) > MAX_IMPORT_BYTES:
                limit_mb = MAX_IMPORT_BYTES // (1024 * 1024)
                return jsonify({"code": 1, "msg": f"粘贴内容过长（上限 {limit_mb} MB）"}), 400
            fmt = (data.get("format") or "auto").strip().lower()
            rows = import_list.parse_text(text, fmt)
            name = (data.get("name") or "").strip() or "粘贴清单导入"
            source_type, source_ref = "text", ""

    if platform not in _IMPORT_PLATFORMS:
        return jsonify({"code": 1, "msg": "请选择下载平台（网易云 / QQ音乐 / 酷狗音乐）"}), 400
    if not rows:
        return jsonify({"code": 1, "msg": "未解析到有效歌曲：请检查格式（CSV 需有「歌名」列，M3U8 需有 #EXTINF 行）"})
    if len(rows) > MAX_IMPORT_ROWS:
        return jsonify({"code": 1,
                        "msg": f"清单条数超出上限（{len(rows)} 首，最多 {MAX_IMPORT_ROWS} 首），请拆分后分批导入"}), 400
    try:
        batch_id = im.create_batch(str(name)[:100], source_type, source_ref, platform, rows)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)})
    return jsonify({
        "code": 0,
        "data": {"batch_id": batch_id, "total": len(rows)},
        "msg": f"已导入 {len(rows)} 首，开始匹配（慢速串行，可离开页面）",
    })


@api_bp.route("/import/batches")
def list_import_batches():
    import import_store
    batches = import_store.list_batches()
    return jsonify({"code": 0, "data": batches})


@api_bp.route("/import/batches/<int:batch_id>")
def get_import_batch(batch_id: int):
    import import_store
    batch = import_store.get_batch(batch_id)
    if not batch:
        return jsonify({"code": 1, "msg": "批次不存在"}), 404
    items = import_store.list_items(batch_id)
    return jsonify({"code": 0, "data": {
        "batch": batch,
        "items": items,
        "platform_name": PLATFORM_NAMES.get(batch.get("platform"), batch.get("platform")),
    }})


@api_bp.route("/import/batches/<int:batch_id>/items")
def list_import_batch_items(batch_id: int):
    """服务端筛选 / 搜索 / 排序 / 分页（每页 50），返回当前页与各标签计数。"""
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    view = (request.args.get("view") or request.args.get("status") or "all").strip().lower()
    q = request.args.get("q") or ""
    sort = request.args.get("sort") or "seq"
    order = request.args.get("order") or ""
    page = _safe_int(request.args.get("page"), 1, lo=1)
    page_size = _safe_int(request.args.get("page_size"), 50, lo=1, hi=200)
    try:
        data = im.list_items_view(batch_id, view=view, q=q, sort=sort,
                                  order=order, page=page, page_size=page_size)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)}), 404
    data["platform_name"] = PLATFORM_NAMES.get(data["batch"].get("platform"),
                                                data["batch"].get("platform"))
    return jsonify({"code": 0, "data": data})


@api_bp.route("/import/batches/<int:batch_id>/item-ids")
def list_import_batch_item_ids(batch_id: int):
    """当前筛选 / 搜索命中的全部条目编号（用于跨页选择当前筛选全部）。"""
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    view = (request.args.get("view") or "all").strip().lower()
    q = request.args.get("q") or ""
    try:
        ids = im.list_item_ids(batch_id, view=view, q=q)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)}), 404
    return jsonify({"code": 0, "data": {"ids": ids, "total": len(ids)}})


@api_bp.route("/import/batches/<int:batch_id>/progress")
def import_batch_progress(batch_id: int):
    """轻量轮询：批次状态、计数与预计剩余时间（不返回条目）。"""
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    try:
        return jsonify({"code": 0, "data": im.progress(batch_id)})
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)}), 404


@api_bp.route("/import/items/batch", methods=["POST"])
def batch_import_items():
    """批量确认 / 跳过 / 恢复 / 确认预检：逐条校验，返回成功数与跳过原因。"""
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    data = _json_body()
    action = str(data.get("action") or "").strip().lower()
    if action not in ("plan", "confirm", "skip", "restore"):
        return jsonify({"code": 1, "msg": "不支持的批量操作（可选 confirm / skip / restore）"}), 400
    batch_id = _safe_int(data.get("batch_id"), 0, lo=0)
    raw_ids = data.get("item_ids")
    if not batch_id or not isinstance(raw_ids, list) or not raw_ids:
        return jsonify({"code": 1, "msg": "缺少批次或条目编号"}), 400
    if len(raw_ids) > 5000:
        return jsonify({"code": 1, "msg": "一次最多处理 5000 条"}), 400
    try:
        item_ids = [int(x) for x in raw_ids]
    except (TypeError, ValueError):
        return jsonify({"code": 1, "msg": "条目编号格式错误"}), 400
    min_score = data.get("min_score")
    if min_score is not None:
        try:
            min_score = int(min_score)
        except (TypeError, ValueError):
            return jsonify({"code": 1, "msg": "min_score 必须为整数"}), 400
    try:
        result = im.batch_items(batch_id, item_ids, action, min_score=min_score)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)}), 404
    if action == "plan":
        return jsonify({"code": 0, "data": result})
    done, skipped = result["done"], result["skipped"]
    msg = f"已处理 {done} 首"
    if skipped:
        msg += f"，跳过 {len(skipped)} 首"
    return jsonify({"code": 0, "data": result, "msg": msg})


@api_bp.route("/import/items/<int:item_id>/confirm", methods=["POST"])
def confirm_import_item(item_id: int):
    """确认单条待确认条目：采纳已选候选（或首位候选）。"""
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    try:
        item = im.confirm_item(item_id)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)})
    return jsonify({"code": 0, "msg": "已确认", "data": item})


@api_bp.route("/import/items/<int:item_id>/restore", methods=["POST"])
def restore_import_item(item_id: int):
    """恢复已跳过条目到跳过前状态。"""
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    try:
        item = im.restore_item(item_id)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)})
    return jsonify({"code": 0, "msg": "已恢复", "data": item})


@api_bp.route("/import/batches/<int:batch_id>/pause", methods=["POST"])
def pause_import_batch(batch_id: int):
    import import_store
    im = _get_import_manager()
    if not import_store.get_batch(batch_id):
        return jsonify({"code": 1, "msg": "批次不存在"}), 404
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    im.pause_batch(batch_id)
    return jsonify({"code": 0, "msg": "已暂停匹配，已匹配结果已保留"})


@api_bp.route("/import/batches/<int:batch_id>/resume", methods=["POST"])
def resume_import_batch(batch_id: int):
    import import_store
    im = _get_import_manager()
    if not import_store.get_batch(batch_id):
        return jsonify({"code": 1, "msg": "批次不存在"}), 404
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    im.resume_batch(batch_id)
    return jsonify({"code": 0, "msg": "已继续匹配（从断点续跑）"})


@api_bp.route("/import/items/<int:item_id>/select", methods=["POST"])
def select_import_item(item_id: int):
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    data = _json_body()
    try:
        if data.get("skip"):
            item = im.select_item(item_id, skip=True)
        else:
            if "index" not in data:
                return jsonify({"code": 1, "msg": "缺少候选序号"})
            item = im.select_item(item_id, index=_safe_int(data.get("index"), -1))
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)})
    return jsonify({"code": 0, "msg": "已更新", "data": item})


@api_bp.route("/import/items/<int:item_id>/research", methods=["POST"])
def research_import_item(item_id: int):
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    data = _json_body()
    platform = (data.get("platform") or "").strip().lower()
    try:
        item = im.research_item(item_id, platform)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)})
    except Exception as e:
        logger.exception("换平台重搜失败: %s", e)
        return jsonify({"code": 1, "msg": f"搜索失败: {e}"})
    return jsonify({"code": 0, "msg": "已重新搜索", "data": item})


def _parse_item_ids(data):
    """校验入队/预检请求里的 item_ids：省略为全部；给了必须是整数数组。

    返回 (ids, error_response)。数组元素逐个转 int，非整数返回 400（此前直接
    传到下层 int() 抛 ValueError 被当成 404「批次不存在」）；空数组拒绝，避免
    被误当成「处理全部」而把整批入队。
    """
    raw = data.get("item_ids")
    if raw is None:
        return None, None
    if not isinstance(raw, list):
        return None, (jsonify({"code": 1, "msg": "item_ids 必须为数组"}), 400)
    if not raw:
        return None, (jsonify({"code": 1, "msg": "item_ids 不能为空数组；不传表示处理全部已确认条目"}), 400)
    if len(raw) > 5000:
        return None, (jsonify({"code": 1, "msg": "一次最多处理 5000 条"}), 400)
    ids = []
    for x in raw:
        if isinstance(x, bool) or not isinstance(x, (int, str)):
            return None, (jsonify({"code": 1, "msg": "条目编号格式错误"}), 400)
        try:
            ids.append(int(x))
        except (TypeError, ValueError):
            return None, (jsonify({"code": 1, "msg": "条目编号格式错误"}), 400)
    return ids, None


@api_bp.route("/import/batches/<int:batch_id>/enqueue/preview", methods=["POST"])
def preview_import_enqueue(batch_id: int):
    """入队预检（只读）：分可直接入队 / 库中已有 / 待确认升级 / 进行中 / 未确认。"""
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    item_ids, err = _parse_item_ids(_json_body())
    if err:
        return err
    try:
        result = im.enqueue_preview(batch_id, item_ids=item_ids)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)}), 404
    return jsonify({"code": 0, "data": result})


@api_bp.route("/import/batches/<int:batch_id>/enqueue", methods=["POST"])
def enqueue_import_batch(batch_id: int):
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    data = _json_body()
    item_ids, err = _parse_item_ids(data)
    if err:
        return err
    upgrade = str(data.get("upgrade") or "later").lower()
    delete_old = data.get("delete_old")
    try:
        result = im.enqueue_batch(batch_id, item_ids=item_ids,
                                  upgrade=upgrade, delete_old=delete_old)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)})
    msg = f"已加入下载队列 {result['enqueued']} 首，跳过 {result['skipped']} 首（已下载 / 进行中 / 保留已有）"
    if result.get("upgrade_pending"):
        msg += f"，待确认升级 {result['upgrade_pending']} 首"
    return jsonify({"code": 0, "data": result, "msg": msg})


@api_bp.route("/import/batches/<int:batch_id>", methods=["DELETE"])
def delete_import_batch(batch_id: int):
    """删除导入批次（仅管理员）；?delete_files=1 时同时删除该批次已下载的歌曲文件与记录。"""
    err = _require_admin()
    if err:
        return err
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    delete_files = request.args.get("delete_files") in ("1", "true", "True")
    try:
        result = im.delete_batch(batch_id, delete_files=delete_files)
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)}), 404
    msg = "批次已删除"
    if delete_files:
        msg += f"，同时删除 {result['files_deleted']} 个已下载文件"
        if result.get("files_kept"):
            msg += (f"（{result['files_kept']} 个未删除：不在下载目录、文件已移动，"
                    "或仍被其他批次/下载记录引用）")
    return jsonify({"code": 0, "data": result, "msg": msg})


@api_bp.route("/import/batches/<int:batch_id>/summary")
def import_batch_summary(batch_id: int):
    im = _get_import_manager()
    if im is None:
        return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
    try:
        return jsonify({"code": 0, "data": im.batch_summary(batch_id)})
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)}), 404


@api_bp.route("/import/batches/<int:batch_id>/export")
def export_import_batch(batch_id: int):
    """导出 CSV：kind=unmatched（未找到/待确认）或 kind=summary（批次下载结果汇总）。"""
    import csv as _csv
    import io
    import import_store
    batch = import_store.get_batch(batch_id)
    if not batch:
        return jsonify({"code": 1, "msg": "批次不存在"}), 404
    kind = (request.args.get("kind") or "unmatched").strip().lower()
    buf = io.StringIO()
    writer = _csv.writer(buf)
    if kind == "downloaded":
        im = _get_import_manager()
        if im is None:
            return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
        summary = im.batch_summary(batch_id)
        writer.writerow(["歌名", "歌手", "平台", "音质", "保存路径"])
        items_all = {int(it["id"]): it for it in import_store.list_items(batch_id)}
        for it in summary["items"]:
            if it["status"] not in ("lossless", "lossy"):
                continue
            src = items_all.get(int(it["item_id"])) or {}
            sel = src.get("selected") or {}
            writer.writerow([it["title"], it["artist"],
                             PLATFORM_NAMES.get(sel.get("platform") or "", sel.get("platform") or ""),
                             it["quality"] or "",
                             it.get("file_path") or ""])
        fname = f"导入批次{batch_id}-已下载清单.csv"
    elif kind == "summary":
        im = _get_import_manager()
        if im is None:
            return jsonify({"code": 1, "msg": "导入服务未初始化"}), 500
        summary = im.batch_summary(batch_id)
        writer.writerow(["歌名", "歌手", "匹配状态", "下载结果", "实际音质", "说明"])
        label = {"lossless": "无损", "lossy": "未拿到无损", "failed": "下载失败",
                 "pending": "下载中/排队", "skipped": "已跳过", "not_enqueued": "未加入下载",
                 "record_missing": "已下载但记录缺失"}
        for it in summary["items"]:
            writer.writerow([it["title"], it["artist"], it["match_status"],
                             label.get(it["status"], it["status"]), it["quality"], it["error"]])
        fname = f"导入批次{batch_id}-结果汇总.csv"
    else:
        writer.writerow(["歌名", "歌手", "专辑", "状态", "匹配度", "匹配到的歌曲", "说明"])
        status_label = {"not_found": "未找到", "needs_confirm": "待确认", "skipped": "已跳过"}
        for it in import_store.list_items(batch_id):
            if it["status"] not in ("not_found", "needs_confirm", "skipped"):
                continue
            sel = it.get("selected") or {}
            writer.writerow([it["title"], it["artist"], it["album"], status_label.get(it["status"], it["status"]),
                             it["score"], sel.get("name", ""), it["reason"]])
        fname = f"导入批次{batch_id}-未匹配清单.csv"
    resp = Response("\ufeff" + buf.getvalue(), content_type="text/csv; charset=utf-8")
    from urllib.parse import quote
    resp.headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(fname)}"
    return resp


# ======================================================================
# 历史文件整理（改名 / 转移目录，先预览后执行）
# ======================================================================
@api_bp.route("/history/organize/preview", methods=["POST"])
def history_organize_preview():
    """生成整理预览（只读，不写磁盘、不改库）；仅管理员可用。"""
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    rename = bool(data.get("rename", True))
    move = bool(data.get("move", True))
    if not rename and not move:
        return jsonify({"code": 1, "msg": "请至少勾选「按文件名模板重命名」或「按目录结构移动」之一"})
    try:
        import history_organize as ho
        plan = ho.preview(rename=rename, move=move)
    except Exception as e:
        logger.exception("生成历史整理预览失败: %s", e)
        return jsonify({"code": 1, "msg": f"生成预览失败: {e}"})
    return jsonify({"code": 0, "data": plan})


@api_bp.route("/history/organize/apply", methods=["POST"])
def history_organize_apply():
    """执行整理：按预览的 key 列表逐条再校验后改名/移动；仅管理员可用。"""
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    rename = bool(data.get("rename", True))
    move = bool(data.get("move", True))
    keys = data.get("keys")
    if not isinstance(keys, list) or not keys:
        return jsonify({"code": 1, "msg": "未选择要整理的条目"}), 400
    if not rename and not move:
        return jsonify({"code": 1, "msg": "请至少勾选「按文件名模板重命名」或「按目录结构移动」之一"})
    try:
        import history_organize as ho
        result = ho.apply(rename=rename, move=move,
                          keys=[str(k) for k in keys],
                          include_unverified=bool(data.get("include_unverified")))
    except Exception as e:
        logger.exception("执行历史整理失败: %s", e)
        return jsonify({"code": 1, "msg": f"执行失败: {e}"})
    msg = f"已整理 {result['done']} 个文件"
    if result.get("failed"):
        msg += "，中途失败已停止（详见结果列表）"
    return jsonify({"code": 0, "data": result, "msg": msg})


# ======================================================================
# 音频库管理（扫描重复、隔离、合并、删除与回收站）
# ======================================================================


def _norm_key(path) -> str:
    """路径比较键（合并分组校验用）：绝对路径 + 平台大小写归一。"""
    try:
        return os.path.normcase(os.path.abspath(str(path)))
    except (OSError, ValueError):
        return str(path)
@api_bp.route("/library/scan", methods=["POST"])
def library_scan():
    """启动后台扫描下载目录（只读），立即返回任务状态；仅管理员可用。

    大库下全盘 os.walk + mutagen + SHA-1 是分钟级操作，同步执行会阻塞
    Flask 工作线程；结果经 /api/library/scan/status 轮询获取。
    """
    err = _require_admin()
    if err:
        return err
    try:
        import library as lib
        state = lib.start_scan()
    except Exception as e:
        logger.exception("音频库扫描启动失败: %s", e)
        return jsonify({"code": 1, "msg": f"扫描失败: {e}"})
    return jsonify({"code": 0, "data": state})


@api_bp.route("/library/scan/status", methods=["GET"])
def library_scan_status():
    """扫描进度与结果（status=done 时 data.result 为分组结果）；仅管理员可用。"""
    err = _require_admin()
    if err:
        return err
    try:
        import library as lib
        state = lib.scan_status()
    except Exception as e:
        logger.exception("读取扫描状态失败: %s", e)
        return jsonify({"code": 1, "msg": f"读取扫描状态失败: {e}"})
    return jsonify({"code": 0, "data": state})


@api_bp.route("/library/quarantine", methods=["POST"])
def library_quarantine():
    """把所选文件移入回收站（可恢复）；仅管理员可用。"""
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    paths = data.get("paths")
    if not isinstance(paths, list) or not paths:
        return jsonify({"code": 1, "msg": "未选择要隔离的文件"}), 400
    keeper = data.get("keeper") or None
    try:
        import library as lib
        result = lib.quarantine(paths, keeper=keeper)
    except Exception as e:
        logger.exception("隔离文件失败: %s", e)
        return jsonify({"code": 1, "msg": f"隔离失败: {e}"})
    msg = f"已移入回收站 {len(result['moved'])} 个文件"
    if result.get("failed"):
        msg += f"，{len(result['failed'])} 个未处理"
    return jsonify({"code": 0, "data": result, "msg": msg})


@api_bp.route("/library/merge", methods=["POST"])
def library_merge():
    """合并同曲多份：保留 keep 指向的文件，remove 中的文件移入回收站，
    原指向被移走文件的下载记录改指向保留文件；仅管理员可用。"""
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    keep = str(data.get("keep") or "").strip()
    remove = data.get("remove")
    if not keep or not isinstance(remove, list) or not remove:
        return jsonify({"code": 1, "msg": "缺少保留文件或待合并文件"}), 400
    try:
        import library as lib
        # 校验 keep 与 remove 属于同一分组（复用最近一次扫描结果，不重新扫盘）；
        # 无扫描结果时无法校验，放行由 quarantine 的路径守卫兜底
        _state = lib.scan_status() or {}
        _res = _state.get("result") or {}
        _key_of = {}
        for _kind in ("exact_groups", "version_groups"):
            for _g in _res.get(_kind) or []:
                for _f in _g.get("files") or []:
                    _key_of[_norm_key(_f.get("path"))] = _g.get("key")
        if _key_of:
            _k = _key_of.get(_norm_key(keep))
            _bad = [str(r) for r in remove if _key_of.get(_norm_key(r)) != _k]
            if _k is None or _bad:
                return jsonify({"code": 1, "msg": "保留文件与待合并文件不在同一分组，"
                                "请重新扫描后再合并"}), 400
        result = lib.quarantine(remove, keeper=keep)
    except Exception as e:
        logger.exception("合并文件失败: %s", e)
        return jsonify({"code": 1, "msg": f"合并失败: {e}"})
    msg = f"已保留 1 个文件，其余 {len(result['moved'])} 个移入回收站"
    if result.get("records_updated"):
        msg += f"，{result['records_updated']} 条下载记录已改指向保留文件"
    if result.get("failed"):
        msg += f"；{len(result['failed'])} 个未处理"
    return jsonify({"code": 0, "data": result, "msg": msg})


@api_bp.route("/library/delete", methods=["POST"])
def library_delete():
    """永久删除所选音频文件（不进回收站）；仅管理员可用。"""
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    paths = data.get("paths")
    if not isinstance(paths, list) or not paths:
        return jsonify({"code": 1, "msg": "未选择要删除的文件"}), 400
    try:
        import library as lib
        result = lib.delete_permanent(paths)
    except Exception as e:
        logger.exception("永久删除失败: %s", e)
        return jsonify({"code": 1, "msg": f"删除失败: {e}"})
    msg = f"已永久删除 {len(result['deleted'])} 个文件"
    if result.get("records_deleted"):
        msg += f"，同时清理 {result['records_deleted']} 条失效记录"
    if result.get("failed"):
        msg += f"，{len(result['failed'])} 个未处理"
    return jsonify({"code": 0, "data": result, "msg": msg})


@api_bp.route("/library/quality")
def library_quality():
    """全库音质体检（只读）：列出 songs 表中非无损/音质未知的成功记录；仅管理员可用。

    返回内容含下载目录绝对路径与全部文件名，非管理员不应读取。
    """
    err = _require_admin()
    if err:
        return err
    try:
        import library as lib
        return jsonify({"code": 0, "data": lib.quality_report()})
    except Exception as e:
        logger.exception("音质体检失败: %s", e)
        return jsonify({"code": 1, "msg": f"音质体检失败: {e}"})


@api_bp.route("/library/quality/upgrade", methods=["POST"])
def library_quality_upgrade():
    """把所选非无损记录按当前目标音质重新入队（升级替换）；仅管理员可用。"""
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    items = data.get("items")
    if not isinstance(items, list) or not items:
        return jsonify({"code": 1, "msg": "未选择要升级的歌曲"}), 400
    tm = _get_task_manager()
    try:
        import library as lib
        result = lib.upgrade_songs(items, tm, delete_old=data.get("delete_old"))
    except ValueError as e:
        return jsonify({"code": 1, "msg": str(e)}), 400
    except Exception as e:
        logger.exception("音质体检升级入队失败: %s", e)
        return jsonify({"code": 1, "msg": f"升级入队失败: {e}"})
    msg = f"已加入下载队列 {result['enqueued']} 首"
    if result.get("skipped"):
        msg += f"，跳过 {len(result['skipped'])} 首"
    return jsonify({"code": 0, "data": result, "msg": msg})


@api_bp.route("/library/trash")
def library_trash():
    """列出回收站中的文件；仅管理员可用（返回下载目录绝对路径与文件名）。"""
    err = _require_admin()
    if err:
        return err
    try:
        import library as lib
        return jsonify({"code": 0, "data": lib.list_trash()})
    except Exception as e:
        logger.exception("读取回收站失败: %s", e)
        return jsonify({"code": 1, "msg": f"读取回收站失败: {e}"})


@api_bp.route("/library/trash/restore", methods=["POST"])
def library_trash_restore():
    """把回收站中的文件移回原路径（原位置已有文件则不覆盖）；仅管理员可用。"""
    err = _require_admin()
    if err:
        return err
    data = _json_body()
    paths = data.get("paths")
    if not isinstance(paths, list) or not paths:
        return jsonify({"code": 1, "msg": "未选择要还原的文件"}), 400
    try:
        import library as lib
        result = lib.restore(paths)
    except Exception as e:
        logger.exception("还原文件失败: %s", e)
        return jsonify({"code": 1, "msg": f"还原失败: {e}"})
    msg = f"已还原 {len(result['restored'])} 个文件"
    if result.get("failed"):
        msg += f"，{len(result['failed'])} 个未还原"
    return jsonify({"code": 0, "data": result, "msg": msg})


@api_bp.route("/library/trash/empty", methods=["POST"])
def library_trash_empty():
    """清空回收站（永久删除其中的文件）；仅管理员可用。"""
    err = _require_admin()
    if err:
        return err
    try:
        import library as lib
        result = lib.empty_trash()
    except Exception as e:
        logger.exception("清空回收站失败: %s", e)
        return jsonify({"code": 1, "msg": f"清空失败: {e}"})
    return jsonify({"code": 0, "data": result,
                    "msg": f"回收站已清空，删除 {result['deleted']} 个文件"})
