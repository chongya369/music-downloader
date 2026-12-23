"""数据库访问层 - Python 标准库 sqlite3 直连

表结构（与历史版本逐列一致，旧库原地可用，无需数据迁移）：
- accounts：多平台账号管理（网易云/QQ音乐/酷狗音乐）
- playlists：关注的歌单/榜单
- songs：已下载歌曲记录（去重依据，复合主键 (id, platform)）
- download_tasks：下载任务（实时进度 + 失败列表）
- setting：配置项 key-value（表名为**单数**，历史遗留，不可写成 settings）
- users：Web 登录用户

设计要点（见《完整方案-数据库直连SQLite去SQLAlchemy重构-2026-11-30.md》）：
1. 连接层极薄：只做连接建立、PRAGMA、事务边界、异常回滚、关闭；不做对象映射。
2. 每次操作新建连接并显式关闭（check_same_thread 默认 True，天然线程安全）。
3. 路径混合解析：app 内取 current_app.config["DB_PATH"]（多 app 各连各库，隔离保留）；
   app 外回落进程级 _DB_PATH（worker 线程 / 命令行脚本）。
4. 写函数统一支持 conn=None：传入则复用外层事务（不 commit、不 close），
   否则自开 db_conn(write=True)。**禁止在 db_conn(write=True) 块内调用不传 conn 的
   写函数**——第二个连接的 BEGIN IMMEDIATE 会被自己第一个连接的写锁阻塞（同线程自锁）。
5. datetime 一律按 "%Y-%m-%d %H:%M:%S.%f" 字符串存取（与 SQLAlchemy 存量格式一致，
   额度统计 downloaded_at >= 月初 依赖字符串比较）；布尔按 0/1 存取。
6. 自增主键（accounts.id / download_tasks.pk / users.id）的 INSERT 一律返回 lastrowid。
"""

from datetime import datetime
import logging
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

from flask import current_app, has_app_context
from werkzeug.security import generate_password_hash, check_password_hash

# 与 app.py 的 "webapp" logger 同名共享 handler；被 reset_password.py 等单独
# import 时 root logger 未配置则走 lastResort(stderr)，不落盘但不报错
logger = logging.getLogger("webapp")

# 初始管理员默认口令（公开于源码/README）：admin 账号登录时若仍命中此值，
# 会被补置首登强制改密（routes/views.py login），避免公开默认口令长期存续
DEFAULT_ADMIN_PASSWORD = "admin123"

# 支持的音乐平台（账号/歌单类型/音质键为三平台；收藏歌单 0.11.0 起含 Apple）
PLATFORMS = ["netease", "qq", "kugou"]
# Apple Music（AMDL 桥接）：账号落 accounts 表但仅用于只读展示/账号页管理，
# 不参与下载选号、额度与排序；音质使用独立设置键
APPLE_PLATFORM = "apple"
PLATFORM_NAMES = {
    "netease": "网易云",
    "qq": "QQ音乐",
    "kugou": "酷狗音乐",
    "apple": "Apple Music",
}
# 搜索可用平台（三平台 + Apple）
SEARCH_PLATFORMS = PLATFORMS + [APPLE_PLATFORM]
# 歌单关注可用平台（三平台 + Apple）
PLAYLIST_PLATFORMS = PLATFORMS + [APPLE_PLATFORM]
# 收藏歌单导入可用平台（0.11.0 R3-8）：三平台 + Apple Music。
# 该常量是收藏歌单弹窗平台下拉的真正来源（views.py 传给 fav_platforms），
# 视图层仅透传渲染，改错文件无效。
FAV_PLATFORMS = PLATFORMS + [APPLE_PLATFORM]
# 账号读写白名单（三平台 + Apple）；PLATFORMS 自身保持三平台不变
ACCOUNT_PLATFORMS = PLATFORMS + [APPLE_PLATFORM]
# Apple 歌单合成主键起点（正整数、小于 2^53，避开三平台现有数字 id 区间）
APPLE_PLAYLIST_ID_BASE = 8_000_000_000_000
# 导入批次虚拟歌单的合成主键起点（与真实平台歌单、Apple 合成主键均不重叠）
IMPORT_PLAYLIST_ID_BASE = 9_000_000_000_000


def vip_text_for(platform: str, vip_type: int) -> str:
    """会员类型文本（按平台区分）

    - netease: 0=非会员, 11=黑胶VIP, 12=SVIP
      （注意：SVIP 识别依赖 /vip/info 的 redplus 包，account.vipType 对
      SVIP 账号恒返 11，不可作为档位判据）
    - qq: 0=非会员, 1-8=绿钻VIP等级
    - kugou: 0=非会员, 1=VIP会员（client.get_user_info 按 is_vip 归一为 0/1）
    - 其他平台: 透传数字
    """
    if platform == "qq":
        return f"绿钻VIP Lv.{vip_type}" if vip_type > 0 else "非会员"
    if platform == "kugou":
        return "VIP会员" if vip_type > 0 else "非会员"
    if platform == "apple":
        return "订阅有效" if vip_type > 0 else "无有效订阅"
    return {0: "非会员", 11: "黑胶VIP", 12: "SVIP"}.get(vip_type, f"vipType={vip_type}")


# ======================================================================
# 连接层（极薄）
# ======================================================================

# 进程级兜底路径（app 上下文之外使用：worker 线程、reset_password.py 等）
_DB_PATH: Path | None = None


def set_db_path(path: str | Path, app=None) -> None:
    """登记数据库路径：app 非 None 时写入该 app 的 config（per-app 隔离），
    同时更新进程级兜底路径。"""
    global _DB_PATH
    _DB_PATH = Path(path).resolve()
    if app is not None:
        app.config["DB_PATH"] = _DB_PATH


def get_db_path() -> Path:
    """路径解析顺序：app 内取 current_app.config；app 外回落进程级兜底。"""
    if has_app_context():
        p = current_app.config.get("DB_PATH")
        if p is not None:
            return Path(p)
    if _DB_PATH is None:
        raise RuntimeError("数据库未初始化，请先调用 init_db()")
    return _DB_PATH


def _connect() -> sqlite3.Connection:
    """建立单次使用的连接（调用方负责 close，通常经 db_conn）"""
    # isolation_level=None：关闭 sqlite3 的隐式事务，事务边界由 db_conn 显式控制
    conn = sqlite3.connect(str(get_db_path()), timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    # busy_timeout 必须先于 journal_mode：首次 WAL 转换同样可能撞锁，
    # 顺序反了就没有等待窗口，会立即抛 database is locked
    conn.execute("PRAGMA busy_timeout=30000")   # 锁冲突等待
    conn.execute("PRAGMA journal_mode=WAL")      # 读写并发
    # 刻意不设 PRAGMA foreign_keys=ON：历史链路在 SQLite 上从不强制外键，
    # 开启会改变删歌单/删账号的既有行为（隐性回归）
    return conn


@contextmanager
def db_conn(write: bool = False):
    """只读/读写连接上下文：异常回滚，成功提交（write=True），必定关闭

    写事务用 BEGIN IMMEDIATE 立即取写锁，避免 DEFERRED 读后升级写造成死锁。
    块内禁止再手写 BEGIN（否则 sqlite3 抛 cannot start a transaction within
    a transaction）；需要一致读快照时只允许在 write=False 的块内手写
    BEGIN DEFERRED。
    """
    conn = _connect()
    try:
        if write:
            conn.execute("BEGIN IMMEDIATE")
        yield conn
        if write:
            conn.execute("COMMIT")
    except BaseException:
        if write:
            try:
                conn.execute("ROLLBACK")
            except sqlite3.Error:
                pass                            # 回滚失败不掩盖原始异常
        raise
    finally:
        conn.close()                            # 关闭是硬约束


# ======================================================================
# 类型转换工具
# ======================================================================

_DT_FMT = "%Y-%m-%d %H:%M:%S.%f"      # 与 SQLAlchemy 存量格式一致

# 存量数据可能出现的多种时间字符串形态（带/不带微秒、ISO 'T'、纯日期）
_DT_PARSE_FMTS = (
    _DT_FMT,
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
)


def _dt_to_str(v) -> str | None:
    """datetime -> 存量格式字符串；None/字符串原样透传"""
    if v is None:
        return None
    if isinstance(v, datetime):
        return v.strftime(_DT_FMT)
    return str(v)


def _str_to_dt(v) -> datetime | None:
    """存量时间字符串 -> datetime；datetime 原样返回；空/非法返回 None"""
    if v is None or isinstance(v, datetime):
        return v
    if isinstance(v, (int, float)):
        try:
            return datetime.fromtimestamp(v)
        except (OSError, OverflowError, ValueError):
            return None
    s = str(v).strip()
    if not s:
        return None
    for fmt in _DT_PARSE_FMTS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    logger.debug("无法解析的时间值，按 NULL 处理: %r", v)
    return None


def _b(v) -> bool:
    """0/1 -> bool，None -> False（按列默认值处理）"""
    return bool(v)


def _to_int(v, default: int = 0) -> int:
    """安全转 int：None/非法返回 default"""
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _sql_value(v):
    """写入参数归一：datetime 转字符串，其余原样（bool 由 sqlite3 存为 0/1）"""
    if isinstance(v, datetime):
        return v.strftime(_DT_FMT)
    return v


# ======================================================================
# 模型类：普通数据类（不做对象映射）
# ======================================================================

class _Model:
    """数据类基类：字段清单 + 默认值 + 行映射

    字段顺序与建表 DDL 的列顺序一致，便于 SELECT * 直接映射。
    _DT_FIELDS / _BOOL_FIELDS / _INT_FIELDS 声明读回时的类型归一列。
    """

    _FIELDS: tuple[tuple[str, Any], ...] = ()
    _DT_FIELDS: tuple[str, ...] = ()
    _BOOL_FIELDS: tuple[str, ...] = ()
    _INT_FIELDS: tuple[str, ...] = ()

    def __init__(self, **kwargs):
        for name, default in self._FIELDS:
            if name in kwargs:
                setattr(self, name, kwargs.pop(name))
            else:
                setattr(self, name, default() if callable(default) else default)
        if kwargs:
            raise TypeError(f"{type(self).__name__} 不支持的字段: {sorted(kwargs)}")


def _row_to(cls, row) -> Any:
    """sqlite3.Row -> 模型实例（时间/布尔/整数列归一）"""
    obj = cls.__new__(cls)
    for name, _ in cls._FIELDS:
        setattr(obj, name, row[name])
    for name in cls._DT_FIELDS:
        setattr(obj, name, _str_to_dt(getattr(obj, name)))
    for name in cls._BOOL_FIELDS:
        setattr(obj, name, _b(getattr(obj, name)))
    for name in cls._INT_FIELDS:
        v = getattr(obj, name)
        if v is not None:
            setattr(obj, name, _to_int(v, 0))
    return obj


class Account(_Model):
    """多平台账号

    platform: netease(网易云) / qq(QQ音乐) / kugou(酷狗音乐)
    vip_type: 网易云 0=非会员/11=黑胶VIP/12=SVIP；QQ 0=非会员、>0=会员
              （会员时回填绿钻等级，等级过期后仍保留，不作资格依据）
    quota_limit: 总额度，0=不限制
    vip_expire_at: 会员到期时间（来自 API，可能为空）
    sort_order: 使用顺序（升序），账号选择器按此排序（按平台独立）
    """
    _FIELDS = (
        ("id", None),
        ("platform", "netease"),
        ("name", ""),                       # 别名（如"主账号"）
        ("cookie", ""),
        ("nickname", ""),                   # 平台昵称
        ("vip_type", 0),
        ("vip_expire_at", None),            # 会员到期时间
        ("quota_limit", 0),                 # 总额度，0=不限制
        ("sort_order", 0),                  # 使用顺序（升序，平台内独立）
        ("enabled", True),
        ("last_check_at", None),            # 上次登录校验时间
        ("created_at", datetime.now),
        ("external_id", None),              # AMDL account id（Apple 账号同步键）
        ("region", None),                   # Apple 账号区域（展示用）
    )
    _DT_FIELDS = ("vip_expire_at", "last_check_at", "created_at")
    _BOOL_FIELDS = ("enabled",)
    _INT_FIELDS = ("id", "vip_type", "quota_limit", "sort_order")

    def to_dict(self, monthly_downloaded: int | None = None) -> dict:
        return {
            "id": self.id,
            "platform": self.platform,
            "platform_name": PLATFORM_NAMES.get(self.platform, self.platform),
            "name": self.name,
            "nickname": self.nickname,
            "vip_type": self.vip_type,
            "vip_text": vip_text_for(self.platform, self.vip_type),
            "vip_expire_at": self.vip_expire_at.strftime("%Y-%m-%d %H:%M:%S") if self.vip_expire_at else None,
            "quota_limit": self.quota_limit,
            "sort_order": self.sort_order,
            "monthly_downloaded": monthly_downloaded if monthly_downloaded is not None else 0,
            "enabled": self.enabled,
            "last_check_at": self.last_check_at.strftime("%Y-%m-%d %H:%M:%S") if self.last_check_at else None,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else None,
            "external_id": self.external_id,
            "region": self.region,
        }


class Playlist(_Model):
    """关注的歌单/榜单

    type: official(官方榜单) / user(用户自定义歌单)
    enabled: 是否启用自动下载
    platform: 平台标识（netease / qq / kugou）
    account_id: 添加该歌单时所用账号（可空；空=同步时沿用默认账号）
    """
    _FIELDS = (
        ("id", None),                       # 平台歌单/榜单 ID
        ("platform", "netease"),
        ("name", ""),
        ("type", "official"),               # official / user
        ("enabled", True),
        ("limit_count", 100),
        ("last_synced_at", None),
        ("track_count", 0),
        ("created_at", datetime.now),
        ("account_id", None),               # 添加时所用账号（空=默认账号）
        ("external_id", None),              # 平台真实歌单 ID（Apple 为 pl.xxx / 媒体库 p.xxx）
        # Apple 媒体库歌单的 catalog 侧标识（0.11.0）：catalog ID 或下载 URL。
        # 下载链路实际使用该标识（上游注释：CatalogID/URL are the catalog id
        # and link a download takes）；external_id 已被 p. 前缀媒体库 ID 占用且
        # 是「已添加」唯一性判定键，故不能混存 catalog 标识，必须独立一列。
        ("catalog_ref", None),
    )
    _DT_FIELDS = ("last_synced_at", "created_at")
    _BOOL_FIELDS = ("enabled",)
    _INT_FIELDS = ("id", "limit_count", "track_count", "account_id")

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "platform": self.platform,
            "platform_name": PLATFORM_NAMES.get(self.platform, self.platform),
            "name": self.name,
            "type": self.type,
            "enabled": self.enabled,
            "limit_count": self.limit_count,
            "last_synced_at": self.last_synced_at.strftime("%Y-%m-%d %H:%M:%S") if self.last_synced_at else None,
            "track_count": self.track_count,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else None,
            "account_id": self.account_id,
            "external_id": self.external_id,
            "catalog_ref": self.catalog_ref,
        }


class Song(_Model):
    """已下载歌曲记录（去重依据 + 下载历史）

    status: success / failed / skipped
    platform: 平台标识（netease / qq / kugou）
    id: 平台歌曲 ID（netease 为数字 ID 字符串，QQ 为 songmid 字符串）
    主键为 (id, platform) 复合主键：netease 数字 ID 与 QQ songmid 理论上可撞号，
    单列主键下会互相覆盖（旧库由 _migrate_song_pk_to_composite 重建迁移）
    """
    _FIELDS = (
        ("id", None),                       # 平台歌曲 ID（统一 str）
        ("platform", "netease"),
        ("name", ""),
        ("artists", ""),
        ("album", ""),
        ("duration_ms", 0),
        ("quality", ""),
        ("file_path", ""),
        ("file_size", 0),
        ("playlist_id", None),
        ("downloaded_at", datetime.now),
        ("status", "success"),              # success / failed / skipped
        ("error_msg", ""),
        # failed 歌曲的来源歌单名（用于失败列表展示，避免 playlist_id 为空时丢失信息）
        ("source_name", ""),
        # 记录用哪个账号下载的（用于本月下载额度统计）
        ("account_id", None),
    )
    _DT_FIELDS = ("downloaded_at",)
    _BOOL_FIELDS = ()
    _INT_FIELDS = ("duration_ms", "file_size", "playlist_id", "account_id")


class DownloadTask(_Model):
    """下载任务（实时进度跟踪）

    status: pending / downloading / paused / done / failed / skipped
        pending       已入队待处理
        downloading   正在处理
        paused        被用户暂停（可通过「继续」恢复；.part 断点保留）
        done / failed / skipped  终态
    fee: 网易云歌曲费用类型 0=免费 1=VIP 4=购买专辑 8=低音质免费
    platform: 平台标识（netease / qq / kugou）
    """
    _FIELDS = (
        ("pk", None),
        ("platform", "netease"),
        ("song_id", None),                  # 平台歌曲 ID（统一 str）
        ("song_name", ""),
        ("artists", ""),
        ("playlist_id", None),
        ("playlist_name", ""),
        ("status", "pending"),              # pending/downloading/paused/done/failed/skipped
        ("progress", 0),                    # 0-100
        ("error_msg", ""),
        ("account_id", None),               # 本次下载用的账号
        ("fee", 0),                         # 歌曲费用类型，用于 VIP/非VIP 账号选择
        # 持久化两级优先级（0.11.0）：0=普通 / 1=优先（置顶插队）。
        # 随任务行落库，跨进程重启保留；刻意不做多级数值，避免前端与排序
        # 语义复杂化。必须在 _INT_FIELDS 内声明，否则以字符串读回，排序失效。
        ("priority", 0),
        # 升级重下（已有 320K、本次要无损）成功后要删除的旧文件信息：
        # replace_old_path 非空表示本次任务为替换旧文件的升级任务；旧文件
        # 校验通过后才删，校验不过只提示不删（见 task_manager 收尾逻辑）
        ("replace_old_path", ""),
        ("replace_old_size", 0),
        # 升级替换成功后是否删除旧文件（0=保留旧文件，仅强制不降档重下）
        ("replace_delete_old", 1),
        ("created_at", datetime.now),
        ("updated_at", datetime.now),
    )
    _DT_FIELDS = ("created_at", "updated_at")
    _BOOL_FIELDS = ()
    _INT_FIELDS = ("pk", "playlist_id", "progress", "account_id", "fee", "priority",
                   "replace_old_size", "replace_delete_old")

    def to_dict(self) -> dict:
        return {
            "pk": self.pk,
            "platform": self.platform,
            "platform_name": PLATFORM_NAMES.get(self.platform, self.platform),
            "song_id": self.song_id,
            "song_name": self.song_name,
            "artists": self.artists,
            "playlist_id": self.playlist_id,
            "playlist_name": self.playlist_name,
            "status": self.status,
            "progress": self.progress,
            "error_msg": self.error_msg,
            "account_id": self.account_id,
            "fee": self.fee,
            "priority": self.priority,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else None,
        }


# ======================================================================
# 下载任务状态集合
# ----------------------------------------------------------------------
# 历史上这两个集合的字面量散落在 task_manager / routes 的 8 处查询里，
# 新增状态（paused）时极易漏改，故统一收敛到此处单独定义：
#   - 漏改去重查询 → 同一首歌被重复入队下载
#   - 漏改 get_active_tasks → 任务从界面消失，用户无法继续/删除
# 新增在途状态时只改这里即可。
# ======================================================================

# 在途任务状态总集（含 paused）：去重查询、任务列表展示用。
# 语义：三者都表示"这首歌已被安排下载"，同一 (song_id, platform) 不应重复入队。
ACTIVE_TASK_STATUSES = ("pending", "downloading", "paused")

# 需要 worker 推进的状态（不含 paused）：启动恢复重建队列、判断"是否有活跃任务"用。
# paused 是用户显式状态，重启后刻意不重新入队，等用户点「继续」。
RUNNABLE_TASK_STATUSES = ("pending", "downloading")


class Setting:
    """配置项 key-value 存储（表名为单数 setting，历史遗留）

    get/set/get_all 签名与历史版本一致（调用点最多，改签名会放大改动面）；
    app 上下文内外均可调用，写函数支持 conn 复用（见模块 docstring 第 4 条）。
    """

    @staticmethod
    def get(key: str, default: str = "", conn: sqlite3.Connection | None = None) -> str:
        sql = 'SELECT value FROM setting WHERE "key" = ?'
        if conn is not None:
            row = conn.execute(sql, (key,)).fetchone()
        else:
            with db_conn() as c:
                row = c.execute(sql, (key,)).fetchone()
        return row["value"] if row is not None else default

    @staticmethod
    def set(key: str, value: str, conn: sqlite3.Connection | None = None) -> None:
        if conn is not None:
            _upsert_setting(conn, key, value)
            return
        with db_conn(write=True) as c:
            _upsert_setting(c, key, value)

    @staticmethod
    def get_all(conn: sqlite3.Connection | None = None) -> dict:
        sql = 'SELECT "key", value FROM setting'
        if conn is not None:
            rows = conn.execute(sql).fetchall()
        else:
            with db_conn() as c:
                rows = c.execute(sql).fetchall()
        return {r["key"]: r["value"] for r in rows}


def _upsert_setting(conn: sqlite3.Connection, key: str, value) -> None:
    conn.execute(
        'INSERT INTO setting ("key", value) VALUES (?, ?) '
        'ON CONFLICT("key") DO UPDATE SET value = excluded.value',
        (key, value),
    )


class User(_Model):
    """系统用户（Web 登录用）

    初始账号：admin / admin123
    is_admin: True=管理员（可管理用户），False=普通用户（仅可改自己密码）
    """
    _FIELDS = (
        ("id", None),
        ("username", ""),
        ("password_hash", ""),
        ("is_admin", True),
        ("enabled", True),
        ("created_at", datetime.now),
        ("last_login_at", None),
        # 首登强制改密：仅 init_db 新建初始 admin 时置 True；改密/管理员重置
        # 后置 False。存量账号（旧库升级）默认 False，不会被强制。
        ("must_change_password", False),
        # 飞牛统一网关身份绑定（仅网关模式有效）：fnOS 用户 UID 稳定不变，
        # 作为免密登录的首选匹配键，避免宿主用户名/飞牛用户名任一侧改名导致
        # SSO 断链。NULL = 未绑定（此时回退按用户名匹配，命中后自动回写本列）。
        ("fnos_uid", None),
    )
    _DT_FIELDS = ("created_at", "last_login_at")
    _BOOL_FIELDS = ("is_admin", "enabled", "must_change_password")
    _INT_FIELDS = ("id",)

    def set_password(self, raw: str) -> None:
        self.password_hash = generate_password_hash(raw)

    def check_password(self, raw: str) -> bool:
        return check_password_hash(self.password_hash, raw)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "username": self.username,
            "is_admin": self.is_admin,
            "enabled": self.enabled,
            "must_change_password": bool(self.must_change_password),
            "fnos_uid": self.fnos_uid or "",
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S") if self.created_at else None,
            "last_login_at": self.last_login_at.strftime("%Y-%m-%d %H:%M:%S") if self.last_login_at else None,
        }


# 默认配置项
DEFAULT_SETTINGS = {
    # 网易云API服务相关
    "ncm_api_auto_start": "true",
    "ncm_api_port": "45601",
    # 自定义API服务URL（勾选 use_custom_api_url 时生效）
    "use_custom_api_url": "false",
    "custom_api_url": "",
    # QQ音乐API服务相关（内置 qqmusic-api 二进制）
    "qq_api_auto_start": "true",
    "qq_api_port": "45602",
    # QQ音乐自定义API服务URL（勾选 use_custom_qq_api_url 时生效）
    "use_custom_qq_api_url": "false",
    "qq_api_base_url": "http://127.0.0.1:45602",
    # 酷狗音乐API服务相关（内置 kugou-api 二进制）
    "kugou_api_auto_start": "true",
    "kugou_api_port": "45603",
    # 酷狗音乐自定义API服务URL（勾选 use_custom_kugou_api_url 时生效）
    "use_custom_kugou_api_url": "false",
    "kugou_api_base_url": "http://127.0.0.1:45603",
    # Web 服务监听地址（host:port，* 表示监听所有网卡）
    "web_port": "*:45600",
    "output_dir": "downloads",
    # 下载分类路径模板：用 / 分隔多级目录，支持 {artist}/{artists}/{album}/
    # {title}/{year}/{platform}/{quality}/{playlist}；默认 {artist} 与现状等价
    "path_template": "{artist}",
    # 下载文件名模板：空串=沿用旧规则（歌手 - 歌名 [专辑].ext）；非空时按模板
    # 生成，可用 {artist}/{artists}/{title}/{album}/{year}/{platform}，
    # filename_include_album 不再生效
    "filename_template": "",
    # 文件名包含专辑名（歌手 - 歌名 [专辑].ext）：同歌手同名不同版本可共存
    "filename_include_album": "true",
    # 同名文件已存在时覆盖重新下载（旧开关：true 等价于 existing_file_policy=overwrite）
    "overwrite_existing": "false",
    # 目标路径已有同名文件时的处理策略：
    #   smart     = 同一首歌跳过下载并登记为已下载（音质更低则覆盖重下），
    #               不同歌曲或无法确认归属则停下提示
    #   overwrite = 一律覆盖重下
    #   stop      = 一律停下提示，等待人工处理
    "existing_file_policy": "smart",
    # 升级重下（已有 320K、本次要无损）成功后删除旧文件（校验路径与大小通过才删）
    "delete_old_on_upgrade": "true",
    # 音质档位按平台独立设置（空串=未单独设置，读取时回退旧全局 level 兼容迁移）
    # 档位值沿用网易云语义：standard/exhigh/lossless/hires 为三平台公共档；
    # QQ 独有 jymaster(臻品母带)/ogg640；网易云独有 jymaster/jyeffect/dolby/
    # vivid/sky（后四档不进降级链）；合法值域见 routes/api.py 的 _VALID_LEVELS
    "level_netease": "",
    "level_qq": "",
    "level_kugou": "",
    # 目标音质档取不到流时自动向低音质档回退
    "enable_quality_fallback": "true",
    "write_metadata": "true",
    "write_lyric": "true",
    "auto_sync_enabled": "true",
    # 同步时间点：多个 "HH:MM" 用逗号分隔
    "sync_times": "03:00,09:00,21:00",
    # 同步抖动延迟（秒，0-3600），触发后随机延迟 0~N 秒再执行
    "sync_jitter": "600",
    "max_retries": "3",
    # 添加歌单时的默认下载数量
    "default_playlist_limit": "50",
    # 多账号下载模式：fallback(接力) / round_robin(轮询)
    "download_mode": "fallback",
    # 优先使用非VIP账号下载（仅 VIP 歌曲才用 VIP 账号）
    "prefer_non_vip": "false",
    # 单账号每自然小时下载成功上限（0=不限制）
    "hourly_limit_per_account": "50",
    # 排除歌曲关键字（英文逗号分隔，如 "live,伴奏,remix"）
    "exclude_keywords": "",
    # 排除过滤应用范围：逗号分隔，如 "playlist,search"（两者都应用）/ "playlist" / "search" / ""（都不应用）
    "exclude_scope": "playlist,search",
    # Apple Music（AMDL 桥接）
    "apple_api_auto_start": "true",
    "apple_api_port": "45604",
    "apple_storefront": "",
    "apple_lossless_format": "alac",
    "apple_quality_priority": "alac,aac",
    "apple_timeout_seconds": "20",
    # 已废弃、恒空：缓存目录固定为 <有效下载目录>/.apple-cache（保留键仅为兼容）
    "apple_cache_dir": "",
}


def get_custom_api_url() -> str:
    """读取自定义API服务URL（app 上下文内外均可调用）

    反环硬约束：此函数不得 import core.providers.*。
    """
    if Setting.get("use_custom_api_url", "false") != "true":
        return ""
    return Setting.get("custom_api_url", "").rstrip("/")


def get_qq_custom_api_url() -> str:
    """读取QQ音乐自定义API服务URL（app 上下文内外均可调用）

    未勾选 use_custom_qq_api_url 时返回空串（走内置 qqmusic-api bridge）。
    反环硬约束：此函数不得 import core.providers.*。
    """
    if Setting.get("use_custom_qq_api_url", "false") != "true":
        return ""
    return Setting.get("qq_api_base_url", "").rstrip("/")


def get_kugou_custom_api_url() -> str:
    """读取酷狗音乐自定义API服务URL（app 上下文内外均可调用）

    未勾选 use_custom_kugou_api_url 时返回空串（走内置 kugou-api bridge）。
    反环硬约束：此函数不得 import core.providers.*。
    """
    if Setting.get("use_custom_kugou_api_url", "false") != "true":
        return ""
    return Setting.get("kugou_api_base_url", "").rstrip("/")


def get_api_base_url(platform: str) -> str:
    """按平台读取 API 服务地址（app 上下文内外均可调用）

    返回空串表示走平台内置 bridge：
    - qq：use_custom_qq_api_url 勾选时返回 qq_api_base_url，否则空（内置服务）
    - kugou：use_custom_kugou_api_url 勾选时返回 kugou_api_base_url，否则空（内置服务）
    - 其他（netease 等）：沿用网易云自定义 API 逻辑（含 use_custom_api_url
      开关，为空时走内置 bridge）

    反环硬约束：此函数不得 import core.providers.*。
    """
    if platform == "qq":
        return get_qq_custom_api_url()
    if platform == "kugou":
        return get_kugou_custom_api_url()
    return get_custom_api_url()


# ======================================================================
# 通用 SQL 小工具
# ======================================================================

_ACCOUNT_COLS = ("id", "platform", "name", "cookie", "nickname", "vip_type",
                 "vip_expire_at", "quota_limit", "sort_order", "enabled",
                 "last_check_at", "created_at", "external_id", "region")
_PLAYLIST_COLS = ("id", "platform", "name", "type", "enabled", "limit_count",
                  "last_synced_at", "track_count", "created_at", "account_id",
                  "external_id", "catalog_ref")
_SONG_COLS = ("id", "platform", "name", "artists", "album", "duration_ms",
              "quality", "file_path", "file_size", "playlist_id",
              "downloaded_at", "status", "error_msg", "source_name", "account_id")
_TASK_COLS = ("pk", "platform", "song_id", "song_name", "artists", "playlist_id",
              "playlist_name", "status", "progress", "error_msg", "account_id",
              "fee", "priority", "replace_old_path", "replace_old_size",
              "replace_delete_old", "created_at", "updated_at")
_USER_COLS = ("id", "username", "password_hash", "is_admin", "enabled",
              "created_at", "last_login_at", "must_change_password", "fnos_uid")

_ACCOUNT_UPDATE_COLS = frozenset(_ACCOUNT_COLS) - {"id"}
_PLAYLIST_UPDATE_COLS = frozenset(_PLAYLIST_COLS) - {"id"}
_SONG_UPDATE_COLS = frozenset(_SONG_COLS) - {"id", "platform"}
_TASK_UPDATE_COLS = frozenset(_TASK_COLS) - {"pk"}
_USER_UPDATE_COLS = frozenset(_USER_COLS) - {"id"}


def _select_list(cols: Iterable[str]) -> str:
    return ", ".join(f'"{c}"' for c in cols)


def _build_update(table: str, allowed: frozenset, where: str,
                  fields: dict) -> tuple[str, list]:
    """拼装 UPDATE 语句（列名走白名单，杜绝外部字符串拼入 SQL）"""
    if not fields:
        raise ValueError("update 至少需要一个字段")
    sets = []
    params: list = []
    for k, v in fields.items():
        if k not in allowed:
            raise ValueError(f"{table} 不支持更新列: {k}")
        sets.append(f'"{k}" = ?')
        params.append(_sql_value(v))
    return f'UPDATE "{table}" SET {", ".join(sets)} WHERE {where}', params


def _in_clause(n: int) -> str:
    """生成 IN 占位符 (? , ?, ...)"""
    return ", ".join("?" * n) if n else "NULL"


# 单条 IN (...) 的绑定变量上限：旧版 SQLite 为 999，取 500 作为安全余量
# （歌单 limit_count 上限 9999，批量查询会自动拆成多批）
_IN_BATCH = 500

# find_task_song_ids_in 的「不限歌单」哨兵：与 playlist_id=None（搜索/专辑命名
# 空间，语义为 playlist_id IS NULL）区分，二者不可混用
_ANY_PLAYLIST = object()


# ======================================================================
# accounts
# ======================================================================

def get_account(aid: int) -> Account | None:
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_ACCOUNT_COLS)} FROM accounts WHERE id = ?', (aid,)
        ).fetchone()
    return _row_to(Account, row) if row else None


def list_accounts(platform: str | None = None, only_enabled: bool = False,
                  order_by_platform: bool = False,
                  conn: sqlite3.Connection | None = None) -> list[Account]:
    """账号列表：默认按 (sort_order, id) 升序；order_by_platform 时先按 platform"""
    where, params = [], []
    if platform:
        where.append("platform = ?")
        params.append(platform)
    if only_enabled:
        where.append("enabled = 1")
    sql = f'SELECT {_select_list(_ACCOUNT_COLS)} FROM accounts'
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += (" ORDER BY platform, sort_order, id" if order_by_platform
            else " ORDER BY sort_order, id")
    if conn is not None:
        rows = conn.execute(sql, params).fetchall()
    else:
        with db_conn() as c:
            rows = c.execute(sql, params).fetchall()
    return [_row_to(Account, r) for r in rows]


def get_first_enabled_account(platform: str) -> Account | None:
    """指定平台第一个启用账号（按 sort_order, id 升序）"""
    rows = list_accounts(platform=platform, only_enabled=True)
    return rows[0] if rows else None


def max_account_sort_order(platform: str) -> int:
    with db_conn() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(sort_order), 0) FROM accounts WHERE platform = ?",
            (platform,),
        ).fetchone()
    return _to_int(row[0], 0) if row else 0


def insert_account(conn: sqlite3.Connection, acc: Account) -> int:
    """INSERT 账号，返回自增 id（调用方必须回填 acc.id）"""
    cur = conn.execute(
        f'INSERT INTO accounts ({_select_list(_ACCOUNT_COLS[1:])}) '
        f'VALUES ({", ".join("?" * (len(_ACCOUNT_COLS) - 1))})',
        tuple(_sql_value(getattr(acc, c)) for c in _ACCOUNT_COLS[1:]),
    )
    return cur.lastrowid


def create_account(acc: Account) -> int:
    with db_conn(write=True) as conn:
        return insert_account(conn, acc)


def update_account(conn: sqlite3.Connection, aid: int, **fields) -> int:
    sql, params = _build_update("accounts", _ACCOUNT_UPDATE_COLS, "id = ?", fields)
    params.append(aid)
    return conn.execute(sql, params).rowcount


def delete_account(conn: sqlite3.Connection, aid: int) -> int:
    return conn.execute("DELETE FROM accounts WHERE id = ?", (aid,)).rowcount


# ======================================================================
# playlists
# ======================================================================

def get_playlist(pid: int) -> Playlist | None:
    """按纯主键取歌单（向后兼容：调用方未传 platform 时使用）"""
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_PLAYLIST_COLS)} FROM playlists WHERE id = ?', (pid,)
        ).fetchone()
    return _row_to(Playlist, row) if row else None


def get_playlist_by_platform(pid: int, platform: str) -> Playlist | None:
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_PLAYLIST_COLS)} FROM playlists '
            "WHERE id = ? AND platform = ?", (pid, platform),
        ).fetchone()
    return _row_to(Playlist, row) if row else None


def list_playlists(only_enabled: bool = False) -> list[Playlist]:
    """歌单列表：默认按 created_at 升序（enabled 过滤时同样按 created_at）

    only_enabled=True 用于自动同步：始终排除 type='import' 的导入批次虚拟歌单
    （它没有上游歌单 ID，误启用后每次同步都会对合成 ID 发起请求并报错）。
    """
    sql = f'SELECT {_select_list(_PLAYLIST_COLS)} FROM playlists'
    if only_enabled:
        sql += " WHERE enabled = 1 AND COALESCE(type, '') != 'import'"
    sql += " ORDER BY created_at"
    with db_conn() as conn:
        rows = conn.execute(sql).fetchall()
    return [_row_to(Playlist, r) for r in rows]


def insert_playlist(conn: sqlite3.Connection, pl: Playlist) -> None:
    """INSERT 歌单（主键由业务给出，无需 lastrowid）"""
    conn.execute(
        f'INSERT INTO playlists ({_select_list(_PLAYLIST_COLS)}) '
        f'VALUES ({", ".join("?" * len(_PLAYLIST_COLS))})',
        tuple(_sql_value(getattr(pl, c)) for c in _PLAYLIST_COLS),
    )


def create_playlist(pl: Playlist) -> None:
    with db_conn(write=True) as conn:
        insert_playlist(conn, pl)


def update_playlist(conn: sqlite3.Connection, pid: int, **fields) -> int:
    sql, params = _build_update("playlists", _PLAYLIST_UPDATE_COLS, "id = ?", fields)
    params.append(pid)
    return conn.execute(sql, params).rowcount


def get_playlist_by_external_id(platform: str, external_id: str) -> Playlist | None:
    """按平台 + 外部真实歌单 ID 取歌单（Apple 合成主键场景）"""
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_PLAYLIST_COLS)} FROM playlists '
            "WHERE platform = ? AND external_id = ?", (platform, external_id),
        ).fetchone()
    return _row_to(Playlist, row) if row else None


def allocate_apple_playlist_id(conn: sqlite3.Connection) -> int:
    """分配 Apple 歌单合成主键（>= APPLE_PLAYLIST_ID_BASE，避开既有行）"""
    row = conn.execute(
        "SELECT COALESCE(MAX(id), ?) FROM playlists WHERE id >= ?",
        (APPLE_PLAYLIST_ID_BASE - 1, APPLE_PLAYLIST_ID_BASE),
    ).fetchone()
    nid = _to_int(row[0], APPLE_PLAYLIST_ID_BASE - 1) + 1
    while conn.execute("SELECT 1 FROM playlists WHERE id = ?", (nid,)).fetchone():
        nid += 1
    return nid


def allocate_import_playlist_id(conn: sqlite3.Connection) -> int:
    """分配导入批次虚拟歌单的主键（>= IMPORT_PLAYLIST_ID_BASE，基线 + 冲突循环）

    与 allocate_apple_playlist_id 同款：在事务内取基线以上最大值 +1，再逐号
    探测冲突；不依赖「MAX(id)+1」抢占真实平台歌单号段，并发建批次也不会撞主键。
    """
    row = conn.execute(
        "SELECT COALESCE(MAX(id), ?) FROM playlists WHERE id >= ?",
        (IMPORT_PLAYLIST_ID_BASE - 1, IMPORT_PLAYLIST_ID_BASE),
    ).fetchone()
    nid = _to_int(row[0], IMPORT_PLAYLIST_ID_BASE - 1) + 1
    while conn.execute("SELECT 1 FROM playlists WHERE id = ?", (nid,)).fetchone():
        nid += 1
    return nid


def delete_playlist(conn: sqlite3.Connection, pid: int) -> int:
    return conn.execute("DELETE FROM playlists WHERE id = ?", (pid,)).rowcount


def count_playlists(only_enabled: bool = False) -> int:
    sql = "SELECT COUNT(*) FROM playlists"
    if only_enabled:
        sql += " WHERE enabled = 1 AND COALESCE(type, '') != 'import'"
    with db_conn() as conn:
        return _to_int(conn.execute(sql).fetchone()[0], 0)


# ======================================================================
# apple_jobs（Apple 下载桥旁表，不动 download_tasks 列）
# ======================================================================

_APPLE_JOB_COLS = ("task_pk", "song_id", "platform", "storefront", "url",
                   "resource_kind", "resource_id", "amdl_job_id", "pending_id",
                   "state", "last_error", "created_at", "updated_at")
_APPLE_JOB_UPDATE_COLS = frozenset(_APPLE_JOB_COLS) - {"task_pk"}
APPLE_JOB_ACTIVE_STATES = ("submitted", "pending", "running", "moving")
APPLE_JOB_FINAL_STATES = ("done", "failed", "cancelled")


def _apple_job_row(row) -> dict:
    return {c: row[c] for c in _APPLE_JOB_COLS}


def get_apple_job(task_pk: int) -> dict | None:
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_APPLE_JOB_COLS)} FROM apple_jobs WHERE task_pk = ?',
            (task_pk,),
        ).fetchone()
    return _apple_job_row(row) if row else None


def list_apple_jobs(states: Iterable[str] | None = None,
                    resource_kind: str | None = None,
                    resource_id: str | None = None,
                    platform: str | None = None) -> list[dict]:
    where, params = [], []
    if states:
        st = tuple(states)
        where.append(f"state IN ({_in_clause(len(st))})")
        params.extend(st)
    if resource_kind is not None:
        where.append("resource_kind = ?")
        params.append(resource_kind)
    if resource_id is not None:
        where.append("resource_id = ?")
        params.append(resource_id)
    if platform is not None:
        where.append("platform = ?")
        params.append(platform)
    sql = f'SELECT {_select_list(_APPLE_JOB_COLS)} FROM apple_jobs'
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at, task_pk"
    with db_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_apple_job_row(r) for r in rows]


def upsert_apple_job(conn: sqlite3.Connection, job: dict) -> None:
    """写入/更新 apple_jobs 行（缺省列按默认值，时间自动补齐）"""
    now = datetime.now()
    data = {c: job.get(c) for c in _APPLE_JOB_COLS}
    data["platform"] = data.get("platform") or APPLE_PLATFORM
    data["song_id"] = str(data.get("song_id") or "")
    data["url"] = str(data.get("url") or "")
    data["created_at"] = data.get("created_at") or now
    data["updated_at"] = data.get("updated_at") or now
    cols = list(_APPLE_JOB_COLS)
    updates = [c for c in cols if c not in ("task_pk", "created_at")]
    sql = (f'INSERT INTO apple_jobs ({_select_list(cols)}) '
           f'VALUES ({", ".join("?" * len(cols))}) '
           "ON CONFLICT(task_pk) DO UPDATE SET "
           + ", ".join(f'"{c}" = excluded."{c}"' for c in updates))
    conn.execute(sql, tuple(_sql_value(data.get(c)) for c in cols))


def create_apple_job(job: dict) -> None:
    with db_conn(write=True) as conn:
        upsert_apple_job(conn, job)


def update_apple_job(conn: sqlite3.Connection, task_pk: int, **fields) -> int:
    fields.setdefault("updated_at", datetime.now())
    sql, params = _build_update("apple_jobs", _APPLE_JOB_UPDATE_COLS,
                                "task_pk = ?", fields)
    params.append(task_pk)
    return conn.execute(sql, params).rowcount


def delete_apple_job(conn: sqlite3.Connection, task_pk: int) -> int:
    return conn.execute("DELETE FROM apple_jobs WHERE task_pk = ?",
                        (task_pk,)).rowcount


# ======================================================================
# songs
# ======================================================================

def get_song(sid: str, platform: str) -> Song | None:
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_SONG_COLS)} FROM songs WHERE id = ? AND platform = ?',
            (str(sid), platform),
        ).fetchone()
    return _row_to(Song, row) if row else None


def get_success_song(sid: str, platform: str) -> Song | None:
    """取已成功下载的记录（去重依据）"""
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_SONG_COLS)} FROM songs '
            "WHERE id = ? AND platform = ? AND status = 'success'",
            (str(sid), platform),
        ).fetchone()
    return _row_to(Song, row) if row else None


def _norm_path_key(path) -> str:
    """路径比较键：绝对路径 + 平台大小写归一 + 剥离 Windows 长路径前缀。"""
    text = str(path)
    if text.startswith("\\\\?\\"):
        text = text[4:]
    try:
        return os.path.normcase(os.path.abspath(text))
    except (OSError, ValueError):
        return os.path.normcase(text)


def get_song_by_path(file_path: str, *, deep: bool = False) -> Song | None:
    """按保存路径取成功记录（同名文件归属判定用）。

    路径比较做归一化，避免「同一文件不同写法」漏判引用：
    1. 精确匹配（快路径）；
    2. SQL 侧大小写 + 分隔符归一匹配（Windows 大小写、正反斜杠差异）；
    3. ``deep=True`` 时再退回 Python 侧全表归一化比较（覆盖 ``..`` 相对段、
       Windows 长路径前缀等 SQL 无法归一的情形）。

    **删除文件等破坏性操作必须传 deep=True**——否则可能漏判仍被其他记录
    引用的文件，把它物理删掉而让另一条 songs 记录永久悬空。
    """
    raw = str(file_path)
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_SONG_COLS)} FROM songs '
            "WHERE file_path = ? AND status = 'success' LIMIT 1",
            (raw,),
        ).fetchone()
        if row is None and os.name == "nt":
            # SQL 侧大小写 + 分隔符归一只在 Windows 做：POSIX 下大小写不同的路径
            # 是两个不同文件，按同一条匹配会造成误判（终检误报同名冲突）。
            # POSIX 走下面的 deep 全表归一化（abspath 折叠 ./.. 与多余分隔符）。
            row = conn.execute(
                f'SELECT {_select_list(_SONG_COLS)} FROM songs '
                "WHERE status = 'success' AND file_path IS NOT NULL AND file_path != '' "
                "AND LOWER(REPLACE(file_path, '/', '\\')) = LOWER(REPLACE(?, '/', '\\')) "
                "LIMIT 1",
                (raw,),
            ).fetchone()
        if row is None and deep:
            target = _norm_path_key(raw)
            for r in conn.execute(
                f'SELECT {_select_list(_SONG_COLS)} FROM songs '
                "WHERE status = 'success' AND file_path IS NOT NULL AND file_path != ''"
            ).fetchall():
                if _norm_path_key(r["file_path"]) == target:
                    row = r
                    break
    return _row_to(Song, row) if row else None


def _song_success_ids(conn: sqlite3.Connection, sids: list[str],
                      platform: str) -> set[str]:
    """find_success_song_ids_in 的取数实现（按 _IN_BATCH 分批）"""
    out: set[str] = set()
    for i in range(0, len(sids), _IN_BATCH):
        chunk = sids[i:i + _IN_BATCH]
        sql = ("SELECT id FROM songs "
               f"WHERE platform = ? AND status = 'success' AND id IN ({_in_clause(len(chunk))})")
        out.update(r["id"] for r in conn.execute(sql, [platform, *chunk]).fetchall())
    return out


def find_success_song_ids_in(sids: Iterable[str], platform: str,
                             conn: sqlite3.Connection | None = None) -> set[str]:
    """批量取「已成功下载」的歌曲 id 集合（get_success_song 的批量化等价物）

    歌单同步按首歌调用 get_success_song 会为每首新建一次连接（N+1），本函数
    用单连接 + IN 分批一次取回，语义与逐首查询完全一致（同样只看 songs 表
    status='success' 的记录）。空输入返回空集合，不建连。
    """
    ids = [str(s) for s in sids if s]
    if not ids:
        return set()
    if conn is not None:
        return _song_success_ids(conn, ids, platform)
    with db_conn() as c:
        return _song_success_ids(c, ids, platform)


def list_failed_songs(platform: str | None = None,
                      song_ids: Iterable[str] | None = None) -> list[Song]:
    """失败歌曲列表（重试入口）"""
    where = ["status = 'failed'"]
    params: list = []
    if platform:
        where.append("platform = ?")
        params.append(platform)
    if song_ids:
        ids = [str(s) for s in song_ids]
        where.append(f"id IN ({_in_clause(len(ids))})")
        params.extend(ids)
    sql = (f'SELECT {_select_list(_SONG_COLS)} FROM songs WHERE '
           + " AND ".join(where))
    with db_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [_row_to(Song, r) for r in rows]


def count_monthly_success(account_id: int, since: datetime) -> int:
    """账号自 since（月初 0 点）起的成功下载数（月额度统计）"""
    with db_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM songs WHERE account_id = ? AND status = 'success' "
            "AND downloaded_at >= ?",
            (account_id, _dt_to_str(since)),
        ).fetchone()
    return _to_int(row[0], 0) if row else 0


def count_hourly_success(account_id: int, since: datetime) -> int:
    """账号自 since（当前整点）起的成功下载数（小时限额统计）"""
    return count_monthly_success(account_id, since)


def count_songs(status: str | None = None, since: datetime | None = None) -> int:
    where, params = [], []
    if status:
        where.append("status = ?")
        params.append(status)
    if since is not None:
        where.append("downloaded_at >= ?")
        params.append(_dt_to_str(since))
    sql = "SELECT COUNT(*) FROM songs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    with db_conn() as conn:
        row = conn.execute(sql, params).fetchone()
    return _to_int(row[0], 0) if row else 0


def delete_failed_songs(conn: sqlite3.Connection) -> int:
    """删除全部失败歌曲记录（批量清除失败记录）"""
    return conn.execute("DELETE FROM songs WHERE status = 'failed'").rowcount


def delete_song(conn: sqlite3.Connection, sid: str, platform: str) -> int:
    return conn.execute("DELETE FROM songs WHERE id = ? AND platform = ?",
                        (str(sid), platform)).rowcount


def delete_failed_song(conn: sqlite3.Connection, sid: str, platform: str) -> int:
    """只删失败记录（成功落库前的清理，不碰 success 行）"""
    return conn.execute(
        "DELETE FROM songs WHERE id = ? AND platform = ? AND status = 'failed'",
        (str(sid), platform),
    ).rowcount


def upsert_song_success(conn: sqlite3.Connection, song: Song) -> None:
    """成功落库（§3.5 路径一）：INSERT 全 15 列 + 部分更新 upsert

    - VALUES 必须给全 15 列：downloaded_at=now、error_msg=''（对应 INSERT 路径的
      列默认值），否则新行会写入 NULL。
    - DO UPDATE SET 只含 12 列：**省略 downloaded_at 与 error_msg**。
      downloaded_at 若被改写为 now，重下已成功歌曲会把旧下载计入本月额度
      （count_monthly_success 按 downloaded_at >= 月初 计数），偏离原 merge() 行为；
      error_msg 省略才能保留原值（原 merge 未赋值该列）。
    """
    conn.execute(
        f'INSERT INTO songs ({_select_list(_SONG_COLS)}) '
        f'VALUES ({", ".join("?" * len(_SONG_COLS))}) '
        "ON CONFLICT(id, platform) DO UPDATE SET "
        "name = excluded.name, artists = excluded.artists, album = excluded.album, "
        "duration_ms = excluded.duration_ms, quality = excluded.quality, "
        "file_path = excluded.file_path, file_size = excluded.file_size, "
        "playlist_id = excluded.playlist_id, status = excluded.status, "
        "source_name = excluded.source_name, account_id = excluded.account_id",
        tuple(_sql_value(getattr(song, c)) for c in _SONG_COLS),
    )


def write_failed_song(conn: sqlite3.Connection, song: Song) -> bool:
    """失败标记（§3.5 路径二）：守门 + DELETE + INSERT

    与历史 merge() 语义一致：
    - 库中已有 success 行 ⇒ 整段跳过（不删不改，返回 False）
    - 否则先 DELETE 再 INSERT（等价于原 "delete() 后 merge() 落到已删行 ⇒ INSERT"）
    未赋值的列按原列默认值显式给出（album=''、duration_ms=0、quality=''、
    file_path=''、file_size=0、downloaded_at=now）。
    """
    row = conn.execute("SELECT status FROM songs WHERE id = ? AND platform = ?",
                       (str(song.id), song.platform)).fetchone()
    if row is not None and row["status"] == "success":
        return False
    conn.execute("DELETE FROM songs WHERE id = ? AND platform = ?",
                 (str(song.id), song.platform))
    conn.execute(
        f'INSERT INTO songs ({_select_list(_SONG_COLS)}) '
        f'VALUES ({", ".join("?" * len(_SONG_COLS))})',
        tuple(_sql_value(getattr(song, c)) for c in _SONG_COLS),
    )
    return True


# ======================================================================
# download_tasks
# ======================================================================

def get_task(pk: int) -> DownloadTask | None:
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_TASK_COLS)} FROM download_tasks WHERE pk = ?', (pk,)
        ).fetchone()
    return _row_to(DownloadTask, row) if row else None


def get_task_priorities(pks: Iterable[int]) -> dict[int, int]:
    """批量取 pk → priority（一次建连；启动恢复重建队列用，避免 N+1）"""
    ids = [int(p) for p in pks]
    if not ids:
        return {}
    out: dict[int, int] = {}
    with db_conn() as conn:
        for i in range(0, len(ids), 500):
            batch = ids[i:i + 500]
            rows = conn.execute(
                f"SELECT pk, priority FROM download_tasks WHERE pk IN ({_in_clause(len(batch))})",
                batch,
            ).fetchall()
            for r in rows:
                out[int(r["pk"])] = _to_int(r["priority"], 0)
    return out


def get_task_status(pk: int) -> str | None:
    with db_conn() as conn:
        row = conn.execute("SELECT status FROM download_tasks WHERE pk = ?", (pk,)).fetchone()
    return row["status"] if row else None


def list_tasks(statuses: Iterable[str] | None = None,
               order_by_created: bool = True,
               conn: sqlite3.Connection | None = None) -> list[DownloadTask]:
    where, params = [], []
    statuses = tuple(statuses) if statuses else ()
    if statuses:
        where.append(f"status IN ({_in_clause(len(statuses))})")
        params.extend(statuses)
    sql = f'SELECT {_select_list(_TASK_COLS)} FROM download_tasks'
    if where:
        sql += " WHERE " + " AND ".join(where)
    if order_by_created:
        sql += " ORDER BY created_at"
    if conn is not None:
        rows = conn.execute(sql, params).fetchall()
    else:
        with db_conn() as c:
            rows = c.execute(sql, params).fetchall()
    return [_row_to(DownloadTask, r) for r in rows]


def find_active_task(sid: str, platform: str,
                     conn: sqlite3.Connection | None = None) -> DownloadTask | None:
    """同一 (song_id, platform) 是否存在在途任务（去重核心）"""
    sql = (f'SELECT {_select_list(_TASK_COLS)} FROM download_tasks '
           f"WHERE song_id = ? AND platform = ? "
           f"AND status IN ({_in_clause(len(ACTIVE_TASK_STATUSES))}) LIMIT 1")
    params = [str(sid), platform, *ACTIVE_TASK_STATUSES]
    if conn is not None:
        row = conn.execute(sql, params).fetchone()
    else:
        with db_conn() as c:
            row = c.execute(sql, params).fetchone()
    return _row_to(DownloadTask, row) if row else None


def find_task(sid: str, platform: str, playlist_id: int | None = None,
              status: str | None = None, any_playlist: bool = False,
              conn: sqlite3.Connection | None = None) -> DownloadTask | None:
    """按 (song_id, platform) + 可选歌单/状态定位一条任务

    any_playlist=True 时忽略歌单维度；否则 playlist_id=None 表示"歌单为空"
    （搜索/专辑任务的命名空间，语义与历史 filter_by(playlist_id=None) 一致）。
    """
    where = ["song_id = ?", "platform = ?"]
    params: list = [str(sid), platform]
    if not any_playlist:
        if playlist_id is None:
            where.append("playlist_id IS NULL")
        else:
            where.append("playlist_id = ?")
            params.append(playlist_id)
    if status:
        where.append("status = ?")
        params.append(status)
    sql = (f'SELECT {_select_list(_TASK_COLS)} FROM download_tasks WHERE '
           + " AND ".join(where) + " LIMIT 1")
    if conn is not None:
        row = conn.execute(sql, params).fetchone()
    else:
        with db_conn() as c:
            row = c.execute(sql, params).fetchone()
    return _row_to(DownloadTask, row) if row else None


def find_task_song_ids_in(sids: Iterable[str], platform: str,
                          statuses: Iterable[str] | None = None,
                          playlist_id=_ANY_PLAYLIST,
                          conn: sqlite3.Connection | None = None) -> set[str]:
    """批量取命中条件的 song_id 集合（find_task / find_active_task 的批量化）

    Args:
        sids: 待查 song_id 清单（空输入返回空集合，不建连）
        platform: 平台标识
        statuses: 限定状态（None 表示任意状态）
        playlist_id: 默认哨兵 _ANY_PLAYLIST = 不限歌单；显式 None 表示
            playlist_id IS NULL（搜索/专辑命名空间）；整数表示指定歌单

    语义与逐首 find_task 一致，用单连接 + IN 分批一次取回，避免 N+1 建连。
    一首歌可在同一歌单有多条任务记录，故 SELECT DISTINCT。
    """
    ids = [str(s) for s in sids if s]
    if not ids:
        return set()
    st = tuple(statuses) if statuses else ()
    extra_where: list[str] = []
    extra_params: list = []
    if st:
        extra_where.append(f"status IN ({_in_clause(len(st))})")
        extra_params.extend(st)
    if playlist_id is not _ANY_PLAYLIST:
        if playlist_id is None:
            extra_where.append("playlist_id IS NULL")
        else:
            extra_where.append("playlist_id = ?")
            extra_params.append(playlist_id)

    def _collect(c: sqlite3.Connection) -> set[str]:
        out: set[str] = set()
        for i in range(0, len(ids), _IN_BATCH):
            chunk = ids[i:i + _IN_BATCH]
            where = ["platform = ?", f"song_id IN ({_in_clause(len(chunk))})"]
            where.extend(extra_where)
            sql = ("SELECT DISTINCT song_id FROM download_tasks WHERE "
                   + " AND ".join(where))
            out.update(r["song_id"] for r in
                       c.execute(sql, [platform, *chunk, *extra_params]).fetchall())
        return out

    if conn is not None:
        return _collect(conn)
    with db_conn() as c:
        return _collect(c)


def count_tasks(status: str | None = None) -> int:
    sql = "SELECT COUNT(*) FROM download_tasks"
    params: list = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    with db_conn() as conn:
        row = conn.execute(sql, params).fetchone()
    return _to_int(row[0], 0) if row else 0


def has_runnable_task() -> bool:
    """是否存在未暂停的在途任务（导航栏「下载中/空闲」指示器）

    .. deprecated::
       运行时权威入口为 get_active_task_summary（/api/tasks/status 的 has_active
       由同一快照的计数推导）；本函数现仅被
       .workbuddy/probes/probe_tasks_list_cost.py 作为性能对照基准调用，
       产品代码不再调用。刻意不委托给 get_active_task_summary——那会改变
       探针所测量的对象。
    """
    sql = (f"SELECT 1 FROM download_tasks WHERE status IN "
           f"({_in_clause(len(RUNNABLE_TASK_STATUSES))}) LIMIT 1")
    with db_conn() as conn:
        return conn.execute(sql, RUNNABLE_TASK_STATUSES).fetchone() is not None


def get_active_task_summary() -> tuple[dict, bool, dict | None]:
    """在途任务聚合（单连接单快照）：状态计数 + 是否可运行 + 当前下载中任务

    供轻量状态接口 /api/tasks/status 使用：响应体 O(1)，与在途任务数 N 无关。
    has_active 语义与 has_runnable_task 完全一致（存在 pending/downloading 即
    True），由同一快照的计数推导，省掉一次查询与一次建连。

    downloading 固定取 pk 最小的一行：单 worker 下通常 ≤1 行，异常数据（手工
    改库/历史残留）可能多行，用 ORDER BY pk LIMIT 1 明确「只报一个」的语义。
    """
    counts = {s: 0 for s in ACTIVE_TASK_STATUSES}
    downloading = None
    with db_conn() as conn:
        conn.execute("BEGIN DEFERRED")          # 计数与 downloading 行同一读快照
        try:
            rows = conn.execute(
                f"SELECT status, COUNT(*) AS n FROM download_tasks "
                f"WHERE status IN ({_in_clause(len(ACTIVE_TASK_STATUSES))}) "
                f"GROUP BY status",
                ACTIVE_TASK_STATUSES,
            ).fetchall()
            for r in rows:
                if r["status"] in counts:
                    counts[r["status"]] = _to_int(r["n"], 0)
            row = conn.execute(
                f'SELECT {_select_list(_TASK_COLS)} FROM download_tasks '
                f"WHERE status = 'downloading' ORDER BY pk LIMIT 1"
            ).fetchone()
            if row is not None:
                t = _row_to(DownloadTask, row)
                downloading = {
                    "pk": t.pk,
                    "progress": t.progress,
                    "song_name": t.song_name,
                    "artists": t.artists,
                }
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    # 与 has_runnable_task 等价：pending/downloading 任一非空即可运行
    has_active = (counts["pending"] + counts["downloading"]) > 0
    return counts, has_active, downloading


def insert_task(conn: sqlite3.Connection, task: DownloadTask) -> int:
    """INSERT 任务，返回自增 pk（入队必须用真实 pk，否则队列里是 None）

    created_at/updated_at 必须显式给出：原 ORM 的 default/onupdate 是 Python
    侧行为，从不进 DDL，缺失会写入 NULL 并冻结下载历史的排序键。
    """
    now = datetime.now()
    if task.created_at is None:
        task.created_at = now
    if task.updated_at is None:
        task.updated_at = now
    cols = [c for c in _TASK_COLS if c != "pk"]
    cur = conn.execute(
        f'INSERT INTO download_tasks ({_select_list(cols)}) '
        f'VALUES ({", ".join("?" * len(cols))})',
        tuple(_sql_value(getattr(task, c)) for c in cols),
    )
    return cur.lastrowid


def create_task(task: DownloadTask) -> int:
    with db_conn(write=True) as conn:
        return insert_task(conn, task)


def update_task(conn: sqlite3.Connection, pk: int, **fields) -> int:
    """更新任务行：**无条件补 updated_at**

    updated_at 的 onupdate 是原 ORM 的客户端行为（DDL 无 DEFAULT），直连后无人
    代填；漏填会让下载历史的排序键（ORDER BY updated_at DESC）与展示字段冻结
    在入库时刻。
    """
    fields.setdefault("updated_at", datetime.now())
    sql, params = _build_update("download_tasks", _TASK_UPDATE_COLS, "pk = ?", fields)
    params.append(pk)
    return conn.execute(sql, params).rowcount


def update_tasks_where(conn: sqlite3.Connection, pks: Iterable[int], **fields) -> int:
    """批量按 pk IN (...) 更新（自动补 updated_at）"""
    pks = [int(p) for p in pks]
    if not pks:
        return 0
    fields.setdefault("updated_at", datetime.now())
    sql, params = _build_update("download_tasks", _TASK_UPDATE_COLS, f"pk IN ({_in_clause(len(pks))})", fields)
    params.extend(pks)
    return conn.execute(sql, params).rowcount


def delete_task(conn: sqlite3.Connection, pk: int) -> int:
    # 同步清理 Apple 旁表，避免 SQLite 复用 rowid 时残留登记套到新任务
    if _table_exists(conn, "apple_jobs"):
        conn.execute("DELETE FROM apple_jobs WHERE task_pk = ?", (pk,))
    return conn.execute("DELETE FROM download_tasks WHERE pk = ?", (pk,)).rowcount


def delete_tasks_by_song(conn: sqlite3.Connection, sid: str, platform: str) -> int:
    if _table_exists(conn, "apple_jobs"):
        conn.execute(
            "DELETE FROM apple_jobs WHERE task_pk IN "
            "(SELECT pk FROM download_tasks WHERE song_id = ? AND platform = ?)",
            (str(sid), platform),
        )
    return conn.execute("DELETE FROM download_tasks WHERE song_id = ? AND platform = ?",
                        (str(sid), platform)).rowcount


def delete_failed_tasks(conn: sqlite3.Connection) -> int:
    if _table_exists(conn, "apple_jobs"):
        conn.execute(
            "DELETE FROM apple_jobs WHERE task_pk IN "
            "(SELECT pk FROM download_tasks WHERE status = 'failed')"
        )
    return conn.execute("DELETE FROM download_tasks WHERE status = 'failed'").rowcount


def delete_failed_skipped_tasks(conn: sqlite3.Connection, sid: str, platform: str,
                                playlist_id: int | None) -> int:
    """删除该 (歌曲, 平台, 歌单) 的旧失败/跳过记录（重试后只保留最新一条）"""
    sql = ("DELETE FROM download_tasks WHERE song_id = ? AND platform = ? "
           "AND status IN ('failed', 'skipped')")
    params: list = [str(sid), platform]
    if playlist_id is None:
        sql += " AND playlist_id IS NULL"
    else:
        sql += " AND playlist_id = ?"
        params.append(playlist_id)
    return conn.execute(sql, params).rowcount


def get_task_fee(sid: str, platform: str, playlist_id: int | None) -> int:
    """取旧失败/跳过任务的 fee（重试需保留 VIP 标记，丢 fee 会导致 VIP 歌选错账号）"""
    sql = ("SELECT fee FROM download_tasks WHERE song_id = ? AND platform = ? "
           "AND status IN ('failed', 'skipped')")
    params: list = [str(sid), platform]
    if playlist_id is None:
        sql += " AND playlist_id IS NULL"
    else:
        sql += " AND playlist_id = ?"
        params.append(playlist_id)
    with db_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    for r in rows:
        if r["fee"] is not None:
            return _to_int(r["fee"], 0)
    return 0


def claim_task(pk: int) -> tuple[int, str | None]:
    """原子认领（关键）：条件 UPDATE + rowcount

    返回 (rowcount, 认领失败时的当前状态)。认领失败说明状态在窗口内被第三方
    改掉（暂停全部/暂停/删除），调用方据此决定是否清理中止登记。
    """
    with db_conn(write=True) as conn:
        cur = conn.execute(
            "UPDATE download_tasks SET status = 'downloading', progress = 0, updated_at = ? "
            "WHERE pk = ? AND status = 'pending'",
            (_dt_to_str(datetime.now()), pk),
        )
        claimed = cur.rowcount
        left = None
        if not claimed:
            row = conn.execute("SELECT status FROM download_tasks WHERE pk = ?",
                               (pk,)).fetchone()
            left = row["status"] if row else None
    return claimed, left


def recover_runnable_tasks(exclude_platforms: Iterable[str] = ()) -> tuple[list[int], int]:
    """启动恢复：取需推进的任务 pk（按 created_at），并把 downloading 回退为 pending

    paused 刻意排除（用户显式状态，重启后等用户点「继续」）。
    exclude_platforms 中的平台不参与 worker 恢复（Apple 由 AppleManager 自行恢复）。
    返回 (按 created_at 升序的 pk 列表, 被回退为 pending 的数量)。
    """
    excl = tuple(str(x) for x in (exclude_platforms or ()) if x)
    with db_conn(write=True) as conn:
        sql = (f'SELECT {_select_list(_TASK_COLS)} FROM download_tasks '
               f"WHERE status IN ({_in_clause(len(RUNNABLE_TASK_STATUSES))}) ")
        params = list(RUNNABLE_TASK_STATUSES)
        if excl:
            sql += f"AND platform NOT IN ({_in_clause(len(excl))}) "
            params.extend(excl)
        # 排序（0.11.0 R2-3）：优先级降序 + created_at 升序 + pk 升序。
        # 启动恢复需按优先级重建队列，置顶任务在重启后仍先执行；
        # 末尾补 pk 作确定性 tie-breaker（批量入队时 created_at 可能相同）
        sql += "ORDER BY priority DESC, created_at, pk"
        rows = conn.execute(sql, params).fetchall()
        tasks = [_row_to(DownloadTask, r) for r in rows]
        reset_pks = [t.pk for t in tasks if t.status == "downloading"]
        if reset_pks:
            update_tasks_where(conn, reset_pks, status="pending", progress=0)
    return [t.pk for t in tasks], len(reset_pks)


def query_history_page(mapped_status: str | None, keyword: str,
                       page: int, per_page: int) -> tuple[int, list]:
    """下载历史分页（COUNT 与 SELECT 处于同一读快照）

    JOIN 条件必须双条件（song_id + platform）：两平台并存后防止跨平台 song_id
    撞号导致文件信息张冠李戴。page/per_page 由调用方 _safe_int(lo=1) 钳制。
    返回 (total, rows)；rows 含 t.* 与 s_album/s_duration_ms/s_quality/
    s_file_path/s_file_size。
    """
    where, params = [], []
    if mapped_status:
        where.append("t.status = ?")
        params.append(mapped_status)
    if keyword:
        like = f"%{keyword}%"
        where.append("(t.song_name LIKE ? OR t.artists LIKE ?)")
        params.extend([like, like])
    cond = (" WHERE " + " AND ".join(where)) if where else ""
    join = "LEFT JOIN songs s ON t.song_id = s.id AND t.platform = s.platform"
    with db_conn() as conn:
        conn.execute("BEGIN DEFERRED")          # 让 COUNT 与 SELECT 处于同一读快照
        try:
            total = _to_int(conn.execute(
                f"SELECT COUNT(*) FROM download_tasks t {join}" + cond, params
            ).fetchone()[0], 0)
            rows = conn.execute(
                "SELECT t.*, s.album AS s_album, s.duration_ms AS s_duration_ms, "
                "s.quality AS s_quality, s.file_path AS s_file_path, "
                "s.file_size AS s_file_size "
                f"FROM download_tasks t {join}" + cond +
                " ORDER BY t.updated_at DESC LIMIT ? OFFSET ?",
                params + [per_page, (page - 1) * per_page],
            ).fetchall()
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return total, rows


def query_active_tasks_page(page: int, per_page: int,
                            status: str | None = None) -> tuple[int, dict, list[dict]]:
    """在途任务分页（状态计数与 SELECT 处于同一读快照）

    返回值语义：
        total  —— **过滤后**的记录数（status 为空即全部在途数）
        counts —— **始终为全量在途状态计数**（GROUP BY status，不带 status 过滤），
                  供前端徽章与「暂停全部/继续全部」可用性判断，不随筛选变化
        rows   —— 当前页（已 to_dict，含 account_name，与
                  list_active_tasks_with_account 同形）

    排序：downloading 置顶，其余按 created_at；末尾一律补 pk 作确定性
    tie-breaker —— created_at 精度虽到微秒，仍可能相同（批量入队），缺 pk 时
    OFFSET 分页会跨页重复/漏项。page/per_page 由调用方钳制。

    ⚠️ 索引提示：本查询是 status IN (...) + ORDER BY 形态，复合索引
    (status, created_at) 对它**无效**（EXPLAIN 仍是 USE TEMP B-TREE FOR ORDER
    BY，实测见 .workbuddy/probes/probe_tasks_list_cost.py）。只有「按单一状态
    等值 + ORDER BY created_at」才吃得到该索引，故不要为这条 SQL 盲目加索引。
    """
    where = [f"t.status IN ({_in_clause(len(ACTIVE_TASK_STATUSES))})"]
    params: list = list(ACTIVE_TASK_STATUSES)
    if status:
        where.append("t.status = ?")
        params.append(status)
    cond = " WHERE " + " AND ".join(where)
    # 列清单先在 f-string 外算好：f-string 表达式内不可用反斜杠、也不可复用外层引号
    # （Python 3.11 语法限制；飞牛/CI 的 Debian 12 以 python3.11 打包，违反即静默丢失模块）。
    # 须生成 t."col"（带表前缀），不能用 _select_list（它会把整项引成 "t.col"）。
    _cols = ", ".join('t."' + c + '"' for c in _TASK_COLS)
    with db_conn() as conn:
        conn.execute("BEGIN DEFERRED")          # 让计数与 SELECT 处于同一读快照
        try:
            counts = {s: 0 for s in ACTIVE_TASK_STATUSES}
            for r in conn.execute(
                f"SELECT status, COUNT(*) AS n FROM download_tasks "
                f"WHERE status IN ({_in_clause(len(ACTIVE_TASK_STATUSES))}) "
                f"GROUP BY status",
                ACTIVE_TASK_STATUSES,
            ).fetchall():
                if r["status"] in counts:
                    counts[r["status"]] = _to_int(r["n"], 0)
            rows = conn.execute(
                f"SELECT {_cols}, a.name AS account_name FROM download_tasks t "
                f"LEFT JOIN accounts a ON t.account_id = a.id" + cond +
                # 排序（0.11.0 R2-3）：下载中仍置顶（保持既有语义），
                # 其后纳入优先级降序，再按 created_at + pk 保证确定性
                " ORDER BY CASE t.status WHEN 'downloading' THEN 0 ELSE 1 END,"
                " t.priority DESC, t.created_at, t.pk LIMIT ? OFFSET ?",
                params + [per_page, (page - 1) * per_page],
            ).fetchall()
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    # total 直接由 counts 推导，不再单发 COUNT(*)：
    #   - 无筛选：过滤条件与 counts 的 WHERE 完全相同 ⇒ total = 三项之和
    #   - 有筛选：counts[status] 就是该状态的精确行数（WHERE status IN (...) AND
    #     status = ? 与 WHERE status = ? 等价）
    # 省掉一次全量扫描（N=20,000 时约 2.7ms），且 total 与 counts 必然自洽。
    total = counts.get(status, 0) if status else sum(counts.values())
    out = []
    for r in rows:
        d = _row_to(DownloadTask, r).to_dict()
        d["account_name"] = r["account_name"]
        out.append(d)
    return total, counts, out


def list_active_tasks_with_account() -> list[dict]:
    """在途任务 + 账号名（一次 LEFT JOIN，替代原循环内 N+1 查询）

    .. deprecated::
       路由不再调用（/api/tasks 已改分页，见 query_active_tasks_page；
       轻量状态见 get_active_task_summary）。保留仅供测试/脚本使用。
    """
    # 列清单先在 f-string 外算好：f-string 表达式内不可用反斜杠、也不可复用外层引号
    # （Python 3.11 语法限制；飞牛/CI 的 Debian 12 以 python3.11 打包，违反即静默丢失模块）。
    # 注意须生成 t."col"（带表前缀），不能用 _select_list（它会把整项引成 "t.col"）。
    _cols = ", ".join('t."' + c + '"' for c in _TASK_COLS)
    sql = (f'SELECT {_cols}, '
           'a.name AS account_name FROM download_tasks t '
           'LEFT JOIN accounts a ON t.account_id = a.id '
           f"WHERE t.status IN ({_in_clause(len(ACTIVE_TASK_STATUSES))}) "
           "ORDER BY t.created_at")
    with db_conn() as conn:
        rows = conn.execute(sql, ACTIVE_TASK_STATUSES).fetchall()
    out = []
    for r in rows:
        task = _row_to(DownloadTask, r)
        d = task.to_dict()
        d["account_name"] = r["account_name"]
        out.append(d)
    return out


def clear_account_refs(conn: sqlite3.Connection, aid: int) -> None:
    """删除账号前解除关联：songs 全清，download_tasks 仅清终结态

    在途任务（pending/downloading/paused）刻意保留 account_id：worker 完成后
    会把 account_id 写回，此刻清空既丢失归属又会产生"已删除账号"的悬空引用。
    """
    conn.execute("UPDATE songs SET account_id = NULL WHERE account_id = ?", (aid,))
    # 歌单绑定的账号被删除后回退默认账号（0.9.0）：account_id 为空即默认账号
    conn.execute("UPDATE playlists SET account_id = NULL WHERE account_id = ?", (aid,))
    conn.execute(
        f"UPDATE download_tasks SET account_id = NULL, updated_at = ? "
        f"WHERE account_id = ? AND status NOT IN "
        f"({_in_clause(len(ACTIVE_TASK_STATUSES))})",
        [_dt_to_str(datetime.now()), aid, *ACTIVE_TASK_STATUSES],
    )


# ======================================================================
# users
# ======================================================================

def get_user(uid: int) -> User | None:
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_USER_COLS)} FROM users WHERE id = ?', (uid,)
        ).fetchone()
    return _row_to(User, row) if row else None


def get_user_by_username(username: str) -> User | None:
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_USER_COLS)} FROM users WHERE username = ?',
            (username,),
        ).fetchone()
    return _row_to(User, row) if row else None


def get_user_by_fnos_uid(fnos_uid: str) -> User | None:
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_USER_COLS)} FROM users WHERE fnos_uid = ?',
            (fnos_uid,),
        ).fetchone()
    return _row_to(User, row) if row else None


def get_user_by_username_excluding(username: str, exclude_id: int) -> User | None:
    """重名检查（排除自身）"""
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_USER_COLS)} FROM users '
            "WHERE username = ? AND id != ?", (username, exclude_id),
        ).fetchone()
    return _row_to(User, row) if row else None


def get_user_by_fnos_uid_excluding(fnos_uid: str, exclude_id: int) -> User | None:
    with db_conn() as conn:
        row = conn.execute(
            f'SELECT {_select_list(_USER_COLS)} FROM users '
            "WHERE fnos_uid = ? AND id != ?", (fnos_uid, exclude_id),
        ).fetchone()
    return _row_to(User, row) if row else None


def list_users() -> list[User]:
    with db_conn() as conn:
        rows = conn.execute(
            f'SELECT {_select_list(_USER_COLS)} FROM users ORDER BY id'
        ).fetchall()
    return [_row_to(User, r) for r in rows]


def count_enabled_admins() -> int:
    with db_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) FROM users WHERE is_admin = 1 AND enabled = 1"
        ).fetchone()
    return _to_int(row[0], 0) if row else 0


def has_any_user() -> bool:
    with db_conn() as conn:
        return conn.execute("SELECT 1 FROM users LIMIT 1").fetchone() is not None


def insert_user(conn: sqlite3.Connection, user: User) -> int:
    """INSERT 用户，返回自增 id（调用方必须回填 user.id）"""
    cols = [c for c in _USER_COLS if c != "id"]
    cur = conn.execute(
        f'INSERT INTO users ({_select_list(cols)}) '
        f'VALUES ({", ".join("?" * len(cols))})',
        tuple(_sql_value(getattr(user, c)) for c in cols),
    )
    return cur.lastrowid


def create_user(user: User) -> int:
    with db_conn(write=True) as conn:
        return insert_user(conn, user)


def update_user(conn: sqlite3.Connection, uid: int, **fields) -> int:
    sql, params = _build_update("users", _USER_UPDATE_COLS, "id = ?", fields)
    params.append(uid)
    return conn.execute(sql, params).rowcount


def delete_user(conn: sqlite3.Connection, uid: int) -> int:
    return conn.execute("DELETE FROM users WHERE id = ?", (uid,)).rowcount


def _is_iso_date(value: str) -> bool:
    """YYYY-MM-DD 且为真实日期"""
    parts = str(value or "").split("-")
    if len(parts) != 3 or [len(x) for x in parts] != [4, 2, 2]:
        return False
    if not all(x.isdigit() for x in parts):
        return False
    try:
        datetime(int(parts[0]), int(parts[1]), int(parts[2]))
    except ValueError:
        return False
    return True


def get_announcement_dismissed(uid: int) -> str:
    """读取用户「不再提示」的公告日期（ISO YYYY-MM-DD；未设置/旧库无列返回空串）"""
    with db_conn() as conn:
        if "announcement_dismissed_date" not in _column_names(conn, "users"):
            return ""
        row = conn.execute(
            "SELECT announcement_dismissed_date FROM users WHERE id = ?", (uid,)
        ).fetchone()
    return str(row["announcement_dismissed_date"] or "") if row else ""


def set_announcement_dismissed(uid: int, value: str) -> bool:
    """记录「不再提示」：仅接受 ISO YYYY-MM-DD，非法值忽略并返回 False"""
    text = str(value or "").strip()
    if not _is_iso_date(text):
        return False
    with db_conn(write=True) as conn:
        if "announcement_dismissed_date" not in _column_names(conn, "users"):
            return False
        conn.execute(
            "UPDATE users SET announcement_dismissed_date = ? WHERE id = ?",
            (text, uid),
        )
    return True


# ======================================================================
# 建表 DDL（与现库 sqlite_master 逐列一致）
# ----------------------------------------------------------------------
# 要点：
# 1. 建表顺序（硬约束）：playlists 必须先于 songs（songs 含指向 playlists 的外键）。
# 2. 自增列用 INTEGER NOT NULL + 表级 PRIMARY KEY（rowid 别名），**不加
#    AUTOINCREMENT**：与现库一致，保留 rowid 复用特性（_abort 登记清理逻辑依赖此语义）。
# 3. 无 DEFAULT 子句：原 ORM 的 default= 是 Python 侧行为，从不进 DDL；
#    INSERT 必须显式给全列值。
# 4. setting.key 加双引号，与现库一致。
# ======================================================================

_DDL_PLAYLISTS = """
CREATE TABLE IF NOT EXISTS playlists (
    id INTEGER NOT NULL,
    platform VARCHAR(20) NOT NULL,
    name VARCHAR(200) NOT NULL,
    type VARCHAR(20),
    enabled BOOLEAN,
    limit_count INTEGER,
    last_synced_at DATETIME,
    track_count INTEGER,
    created_at DATETIME,
    account_id INTEGER,
    external_id TEXT,
    catalog_ref TEXT,
    PRIMARY KEY (id)
)
"""

_DDL_ACCOUNTS = """
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER NOT NULL,
    platform VARCHAR(20) NOT NULL,
    name VARCHAR(100) NOT NULL,
    cookie TEXT,
    nickname VARCHAR(200),
    vip_type INTEGER,
    vip_expire_at DATETIME,
    quota_limit INTEGER,
    sort_order INTEGER,
    enabled BOOLEAN,
    last_check_at DATETIME,
    created_at DATETIME,
    external_id TEXT,
    region TEXT,
    PRIMARY KEY (id)
)
"""

_DDL_SONGS = """
CREATE TABLE IF NOT EXISTS songs (
    id VARCHAR(64) NOT NULL,
    platform VARCHAR(20) NOT NULL,
    name VARCHAR(300) NOT NULL,
    artists VARCHAR(300),
    album VARCHAR(300),
    duration_ms INTEGER,
    quality VARCHAR(20),
    file_path VARCHAR(500),
    file_size INTEGER,
    playlist_id INTEGER,
    downloaded_at DATETIME,
    status VARCHAR(20),
    error_msg VARCHAR(500),
    source_name VARCHAR(200),
    account_id INTEGER,
    PRIMARY KEY (id, platform),
    FOREIGN KEY(playlist_id) REFERENCES playlists (id)
)
"""

_DDL_DOWNLOAD_TASKS = """
CREATE TABLE IF NOT EXISTS download_tasks (
    pk INTEGER NOT NULL,
    platform VARCHAR(20) NOT NULL,
    song_id VARCHAR(64) NOT NULL,
    song_name VARCHAR(300),
    artists VARCHAR(300),
    playlist_id INTEGER,
    playlist_name VARCHAR(200),
    status VARCHAR(20),
    progress INTEGER,
    error_msg VARCHAR(500),
    account_id INTEGER,
    fee INTEGER,
    priority INTEGER DEFAULT 0,
    replace_old_path VARCHAR(500) DEFAULT '',
    replace_old_size INTEGER DEFAULT 0,
    replace_delete_old INTEGER DEFAULT 1,
    created_at DATETIME,
    updated_at DATETIME,
    PRIMARY KEY (pk)
)
"""

_DDL_APPLE_JOBS = """
CREATE TABLE IF NOT EXISTS apple_jobs (
    task_pk INTEGER NOT NULL,
    song_id VARCHAR(64) NOT NULL DEFAULT '',
    platform VARCHAR(20) NOT NULL DEFAULT 'apple',
    storefront VARCHAR(10),
    url TEXT NOT NULL DEFAULT '',
    resource_kind VARCHAR(20),
    resource_id VARCHAR(64),
    amdl_job_id VARCHAR(64),
    pending_id INTEGER,
    state VARCHAR(20) NOT NULL,
    last_error TEXT,
    created_at DATETIME,
    updated_at DATETIME,
    PRIMARY KEY (task_pk)
)
"""

_DDL_IMPORT_BATCHES = """
CREATE TABLE IF NOT EXISTS import_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name VARCHAR(200) NOT NULL,
    source_type VARCHAR(20) NOT NULL DEFAULT 'file',
    source_ref VARCHAR(500) DEFAULT '',
    platform VARCHAR(20) NOT NULL DEFAULT 'qq',
    playlist_id INTEGER,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    total INTEGER DEFAULT 0,
    matched_count INTEGER DEFAULT 0,
    confirm_count INTEGER DEFAULT 0,
    notfound_count INTEGER DEFAULT 0,
    enqueued_count INTEGER DEFAULT 0,
    error_msg TEXT DEFAULT '',
    created_at DATETIME,
    updated_at DATETIME
)
"""

_DDL_IMPORT_ITEMS = """
CREATE TABLE IF NOT EXISTS import_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER NOT NULL,
    seq INTEGER DEFAULT 0,
    title VARCHAR(300) NOT NULL DEFAULT '',
    artist VARCHAR(300) DEFAULT '',
    album VARCHAR(300) DEFAULT '',
    duration INTEGER DEFAULT 0,
    status VARCHAR(20) NOT NULL DEFAULT 'pending',
    score INTEGER DEFAULT 0,
    reason VARCHAR(500) DEFAULT '',
    selected_json TEXT DEFAULT '',
    candidates_json TEXT DEFAULT '[]',
    task_pk INTEGER,
    error_msg VARCHAR(300) DEFAULT '',
    prev_status VARCHAR(20) DEFAULT '',
    created_at DATETIME,
    updated_at DATETIME
)
"""

_DDL_SETTING = """
CREATE TABLE IF NOT EXISTS setting (
    "key" VARCHAR(100) NOT NULL,
    value TEXT,
    PRIMARY KEY ("key")
)
"""

_DDL_USERS = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER NOT NULL,
    username VARCHAR(50) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    is_admin BOOLEAN,
    enabled BOOLEAN,
    created_at DATETIME,
    last_login_at DATETIME,
    must_change_password BOOLEAN NOT NULL,
    fnos_uid VARCHAR(32),
    announcement_dismissed_date VARCHAR(10),
    PRIMARY KEY (id),
    UNIQUE (username)
)
"""

_DDL_TABLE_ORDER = (
    ("playlists", _DDL_PLAYLISTS),
    ("import_batches", _DDL_IMPORT_BATCHES),
    ("import_items", _DDL_IMPORT_ITEMS),
    ("accounts", _DDL_ACCOUNTS),
    ("songs", _DDL_SONGS),
    ("download_tasks", _DDL_DOWNLOAD_TASKS),
    ("apple_jobs", _DDL_APPLE_JOBS),
    ("setting", _DDL_SETTING),
    ("users", _DDL_USERS),
)


def _column_names(conn: sqlite3.Connection, table: str) -> set[str]:
    """PRAGMA table_info 取列名（替代 SQLAlchemy inspector）"""
    try:
        rows = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
    except sqlite3.Error:
        return set()
    return {r["name"] for r in rows}


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    return row is not None


def _column_is_integer(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """检查某列是否为 INTEGER 类型（用于触发表重建迁移）"""
    if not _table_exists(conn, table):
        return False
    for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall():
        if r["name"] == column:
            return "INTEGER" in str(r["type"]).upper()
    return False


def _pk_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    """取主键列集合（PRAGMA table_info 的 pk 序号非 0 即主键列）"""
    cols = set()
    for r in conn.execute(f'PRAGMA table_info("{table}")').fetchall():
        if _to_int(r["pk"], 0) > 0:
            cols.add(r["name"])
    return cols


def _migrate_song_ids_to_text(conn: sqlite3.Connection) -> None:
    """songs.id / download_tasks.song_id 列 Integer → VARCHAR(64)（表重建迁移）

    QQ 音乐歌曲 ID（songmid）为字符串（如 003rJSwm3TechU），数据库需以文本存储；
    且 SQLite 中 INTEGER 值与 TEXT 值不相等，旧数字 id 必须 CAST 为 TEXT 才能被
    str 化后的查询命中。SQLite 不支持 ALTER COLUMN，采用建新表 → 复制 → 删旧表
    → 改名，单事务执行，失败整体回滚。新库建表即为 VARCHAR，本迁移自动跳过。
    必须在补列迁移（platform/account_id 等）之后执行。
    """
    if _column_is_integer(conn, "songs", "id"):
        conn.execute("""
            CREATE TABLE songs_new (
                id VARCHAR(64) NOT NULL,
                platform VARCHAR(20) DEFAULT 'netease' NOT NULL,
                name VARCHAR(300) NOT NULL,
                artists VARCHAR(300),
                album VARCHAR(300),
                duration_ms INTEGER,
                quality VARCHAR(20),
                file_path VARCHAR(500),
                file_size INTEGER,
                playlist_id INTEGER,
                downloaded_at DATETIME,
                status VARCHAR(20),
                error_msg VARCHAR(500),
                source_name VARCHAR(200),
                account_id INTEGER,
                PRIMARY KEY (id),
                FOREIGN KEY(playlist_id) REFERENCES playlists (id)
            )
        """)
        conn.execute("""
            INSERT INTO songs_new
                (id, platform, name, artists, album, duration_ms, quality,
                 file_path, file_size, playlist_id, downloaded_at, status,
                 error_msg, source_name, account_id)
            SELECT CAST(id AS TEXT), platform, name, artists, album, duration_ms,
                   quality, file_path, file_size, playlist_id, downloaded_at,
                   status, error_msg, source_name, account_id
            FROM songs
        """)
        conn.execute("DROP TABLE songs")
        conn.execute("ALTER TABLE songs_new RENAME TO songs")
        print("[init_db] songs.id 已迁移为 VARCHAR(64)（song_id 字符串化）")

    if _column_is_integer(conn, "download_tasks", "song_id"):
        conn.execute("""
            CREATE TABLE download_tasks_new (
                pk INTEGER NOT NULL,
                platform VARCHAR(20) DEFAULT 'netease' NOT NULL,
                song_id VARCHAR(64) NOT NULL,
                song_name VARCHAR(300),
                artists VARCHAR(300),
                playlist_id INTEGER,
                playlist_name VARCHAR(200),
                status VARCHAR(20),
                progress INTEGER,
                error_msg VARCHAR(500),
                account_id INTEGER,
                fee INTEGER,
                priority INTEGER DEFAULT 0,
                replace_old_path VARCHAR(500) DEFAULT '',
                replace_old_size INTEGER DEFAULT 0,
                replace_delete_old INTEGER DEFAULT 1,
                created_at DATETIME,
                updated_at DATETIME,
                PRIMARY KEY (pk)
            )
        """)
        conn.execute("""
            INSERT INTO download_tasks_new
                (pk, platform, song_id, song_name, artists, playlist_id,
                 playlist_name, status, progress, error_msg, account_id, fee,
                 priority, replace_old_path, replace_old_size, replace_delete_old,
                 created_at, updated_at)
            SELECT pk, platform, CAST(song_id AS TEXT), song_name, artists,
                   playlist_id, playlist_name, status, progress, error_msg,
                   account_id, fee, COALESCE(priority, 0),
                   COALESCE(replace_old_path, ''), COALESCE(replace_old_size, 0),
                   COALESCE(replace_delete_old, 1),
                   created_at, updated_at
            FROM download_tasks
        """)
        conn.execute("DROP TABLE download_tasks")
        conn.execute("ALTER TABLE download_tasks_new RENAME TO download_tasks")
        print("[init_db] download_tasks.song_id 已迁移为 VARCHAR(64)（song_id 字符串化）")


def _migrate_song_pk_to_composite(conn: sqlite3.Connection) -> None:
    """songs.id 单列主键 → (id, platform) 复合主键（表重建迁移，幂等）

    必须在 platform 归一化 UPDATE 之后调用（songs_new.platform 为 NOT NULL，
    遗留 NULL/空 platform 的行会让 INSERT 失败、整体回滚）。
    """
    if not _table_exists(conn, "songs"):
        return
    if _pk_columns(conn, "songs") == {"id", "platform"}:
        return                      # 已是复合主键，幂等跳过
    conn.execute("""
        CREATE TABLE songs_new (
            id VARCHAR(64) NOT NULL,
            platform VARCHAR(20) DEFAULT 'netease' NOT NULL,
            name VARCHAR(300) NOT NULL,
            artists VARCHAR(300),
            album VARCHAR(300),
            duration_ms INTEGER,
            quality VARCHAR(20),
            file_path VARCHAR(500),
            file_size INTEGER,
            playlist_id INTEGER,
            downloaded_at DATETIME,
            status VARCHAR(20),
            error_msg VARCHAR(500),
            source_name VARCHAR(200),
            account_id INTEGER,
            PRIMARY KEY (id, platform),
            FOREIGN KEY(playlist_id) REFERENCES playlists (id)
        )
    """)
    conn.execute("""
        INSERT INTO songs_new
            (id, platform, name, artists, album, duration_ms, quality,
             file_path, file_size, playlist_id, downloaded_at, status,
             error_msg, source_name, account_id)
        SELECT id, platform, name, artists, album, duration_ms, quality,
               file_path, file_size, playlist_id, downloaded_at, status,
               error_msg, source_name, account_id
        FROM songs
    """)                       # 显式列名（不依赖列顺序）；现数据按 id 唯一，无冲突
    conn.execute("DROP TABLE songs")
    conn.execute("ALTER TABLE songs_new RENAME TO songs")
    print("[init_db] songs 主键已迁移为 (id, platform) 复合主键")


def init_db(app, db_path: str = "downloads.db") -> None:
    """初始化数据库：登记路径、建表、兼容迁移、默认配置、初始管理员

    app 允许为 None（reset_password.py 等命令行场景）：此时只登记进程级路径，
    后续操作全部回落到 _DB_PATH（见模块 docstring 第 3 条）。
    """
    abs_db_path = Path(db_path).resolve()
    abs_db_path.parent.mkdir(parents=True, exist_ok=True)
    set_db_path(abs_db_path, app=app)

    # 1) 建表（顺序硬约束：playlists 先于 songs）
    with db_conn(write=True) as conn:
        for _name, ddl in _DDL_TABLE_ORDER:
            conn.execute(ddl)

    # 2) 补列迁移（account_id / platform）
    with db_conn(write=True) as conn:
        if _table_exists(conn, "songs") and "account_id" not in _column_names(conn, "songs"):
            conn.execute("ALTER TABLE songs ADD COLUMN account_id INTEGER")
        if _table_exists(conn, "download_tasks") and "account_id" not in _column_names(conn, "download_tasks"):
            conn.execute("ALTER TABLE download_tasks ADD COLUMN account_id INTEGER")
        if _table_exists(conn, "accounts") and "platform" not in _column_names(conn, "accounts"):
            conn.execute("ALTER TABLE accounts ADD COLUMN platform VARCHAR(20) DEFAULT 'netease' NOT NULL")
        if _table_exists(conn, "songs") and "platform" not in _column_names(conn, "songs"):
            conn.execute("ALTER TABLE songs ADD COLUMN platform VARCHAR(20) DEFAULT 'netease' NOT NULL")
        if _table_exists(conn, "download_tasks") and "platform" not in _column_names(conn, "download_tasks"):
            conn.execute("ALTER TABLE download_tasks ADD COLUMN platform VARCHAR(20) DEFAULT 'netease' NOT NULL")
        if _table_exists(conn, "playlists") and "platform" not in _column_names(conn, "playlists"):
            conn.execute("ALTER TABLE playlists ADD COLUMN platform VARCHAR(20) DEFAULT 'netease' NOT NULL")
        # 歌单绑定账号（0.9.0）：可空，存量歌单为空表示沿用默认账号
        if _table_exists(conn, "playlists") and "account_id" not in _column_names(conn, "playlists"):
            conn.execute("ALTER TABLE playlists ADD COLUMN account_id INTEGER")
        # Apple 歌单外部真实 ID（0.10.0）：可空，三平台歌单为空
        if _table_exists(conn, "playlists") and "external_id" not in _column_names(conn, "playlists"):
            conn.execute("ALTER TABLE playlists ADD COLUMN external_id TEXT")
        # Apple 媒体库歌单的 catalog 侧标识（0.11.0）：可空，三平台与目录歌单为空
        if _table_exists(conn, "playlists") and "catalog_ref" not in _column_names(conn, "playlists"):
            conn.execute("ALTER TABLE playlists ADD COLUMN catalog_ref TEXT")
        # 任务优先级（0.11.0）：两级 0=普通 / 1=优先。补列必须早于
        # _migrate_song_ids_to_text 的表重建迁移，且后者列清单已同步含该列，
        # 否则存量库（song_id 为 INTEGER）升级时该列会被表重建丢弃
        if _table_exists(conn, "download_tasks") and "priority" not in _column_names(conn, "download_tasks"):
            conn.execute("ALTER TABLE download_tasks ADD COLUMN priority INTEGER DEFAULT 0")
        if _table_exists(conn, "download_tasks") and "replace_old_path" not in _column_names(conn, "download_tasks"):
            conn.execute("ALTER TABLE download_tasks ADD COLUMN replace_old_path VARCHAR(500) DEFAULT ''")
        if _table_exists(conn, "download_tasks") and "replace_old_size" not in _column_names(conn, "download_tasks"):
            conn.execute("ALTER TABLE download_tasks ADD COLUMN replace_old_size INTEGER DEFAULT 0")
        if _table_exists(conn, "download_tasks") and "replace_delete_old" not in _column_names(conn, "download_tasks"):
            conn.execute("ALTER TABLE download_tasks ADD COLUMN replace_delete_old INTEGER DEFAULT 1")
        # Apple 账号同步键与区域（0.10.0）：三平台账号为空
        if _table_exists(conn, "accounts") and "external_id" not in _column_names(conn, "accounts"):
            conn.execute("ALTER TABLE accounts ADD COLUMN external_id TEXT")
        if _table_exists(conn, "accounts") and "region" not in _column_names(conn, "accounts"):
            conn.execute("ALTER TABLE accounts ADD COLUMN region TEXT")
        # 导入条目跳过前状态（0.11.4）：用于「跳过 → 恢复」回到跳过前的匹配状态
        if _table_exists(conn, "import_items") and "prev_status" not in _column_names(conn, "import_items"):
            conn.execute("ALTER TABLE import_items ADD COLUMN prev_status VARCHAR(20) DEFAULT ''")

    # 3) songs.id / download_tasks.song_id Integer → VARCHAR(64)
    #    （QQ songmid 字符串化，须在补列迁移之后执行）
    with db_conn(write=True) as conn:
        _migrate_song_ids_to_text(conn)

    # 4) platform 归一化（确保所有记录都有正确的平台标记）
    with db_conn(write=True) as conn:
        for table in ("songs", "download_tasks", "playlists", "accounts"):
            if _table_exists(conn, table) and "platform" in _column_names(conn, table):
                conn.execute(
                    f'UPDATE "{table}" SET platform = \'netease\' '
                    "WHERE platform IS NULL OR platform = ''"
                )

    # 5) 写入缺失的默认配置
    with db_conn(write=True) as conn:
        existing = {r["key"] for r in conn.execute('SELECT "key" FROM setting').fetchall()}
        for key, value in DEFAULT_SETTINGS.items():
            if key not in existing:
                _upsert_setting(conn, key, value)

    # 6) songs.id 单列主键 → (id, platform) 复合主键
    #    （必须在 platform 归一化之后：songs_new.platform 为 NOT NULL）
    with db_conn(write=True) as conn:
        _migrate_song_pk_to_composite(conn)

    # 7) 常用查询索引（download_tasks 表重建迁移会删掉先建的索引，故必须在
    #    _migrate_song_ids_to_text 之后创建）
    with db_conn(write=True) as conn:
        conn.execute("CREATE INDEX IF NOT EXISTS ix_tasks_platform_song "
                     "ON download_tasks (platform, song_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_tasks_status "
                     "ON download_tasks (status)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_apple_jobs_state "
                     "ON apple_jobs (state)")
        conn.execute("CREATE INDEX IF NOT EXISTS ix_apple_jobs_resource "
                     "ON apple_jobs (resource_kind, resource_id)")

    # 8) users 补列 + 唯一索引
    with db_conn(write=True) as conn:
        if _table_exists(conn, "users"):
            cols = _column_names(conn, "users")
            if "must_change_password" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN must_change_password "
                             "BOOLEAN DEFAULT 0 NOT NULL")
            if "fnos_uid" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN fnos_uid VARCHAR(32)")
            # 弹窗公告「不再提示」（0.9.1）：可空，NULL/空串=未读
            if "announcement_dismissed_date" not in cols:
                conn.execute("ALTER TABLE users ADD COLUMN "
                             "announcement_dismissed_date VARCHAR(10)")
        # 一个飞牛账号只能绑定一个宿主账号；SQLite 唯一索引允许多个 NULL（未绑定）
        if _table_exists(conn, "users") and "fnos_uid" in _column_names(conn, "users"):
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS ix_users_fnos_uid "
                         "ON users (fnos_uid)")

    # 9) 初始化默认管理员账号（仅当 users 表为空时）
    if not has_any_user():
        admin = User(username="admin", is_admin=True, enabled=True)
        admin.set_password(DEFAULT_ADMIN_PASSWORD)
        # 默认口令公开于源码/README：首登强制修改，改完才可使用其他功能
        admin.must_change_password = True
        create_user(admin)
        print("[init_db] 已创建初始管理员账号：admin / admin123（首次登录须修改密码）")
        # 空 users 建 admin = 强制改密的唯一触发点。若是旧版本升级后出现，
        # 说明数据目录未跟随升级（原数据库未被加载）。升级为 WARNING 级
        # 主动诊断标记（webapp.log 可 grep「数据落点漂移」）。
        logger.warning(
            "[init_db] users 表为空，已创建初始管理员 admin/%s 并置首登强制改密。"
            "若是旧版本升级后出现本日志，说明数据目录未跟随升级（数据落点漂移），"
            "原数据库未被加载！当前数据库: %s",
            DEFAULT_ADMIN_PASSWORD, db_path,
        )
