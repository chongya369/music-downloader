"""Flask 应用入口

启动方式：
    python webapp/app.py
访问：http://localhost:45600
"""

import argparse
import atexit
import errno
import logging
import os
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

# 把项目根目录（code/client）和 webapp 目录加入 sys.path
# 使 core、webapp 内的模块（models/task_manager）均可导入
# frozen: PyInstaller 打包后用 exe 同级目录作为根目录
if getattr(sys, "frozen", False):
    _ROOT = Path(sys.executable).resolve().parent
else:
    _ROOT = Path(__file__).resolve().parent.parent
_WEBAPP = Path(__file__).resolve().parent
for p in (str(_ROOT), str(_WEBAPP)):
    if p not in sys.path:
        sys.path.insert(0, p)

# 日志：控制台 + 落盘（UTF-8）。必须在任何 import 之前配置，且
# force=True 强制 INFO 级别生效——即使第三方库预先配置过 root logger 也不被吞掉
_log_handlers = [logging.StreamHandler(sys.stdout or sys.stderr)]
# fnOS/服务场景安装目录只读：frozen 且注入了 APP_DATA_DIR 时，
# 日志落到可写数据卷（data/logs）而非安装目录，保证 webapp.log 真实存在
_log_dir = (Path(os.environ["APP_DATA_DIR"]).expanduser().resolve() / "logs"
            if getattr(sys, "frozen", False) and os.environ.get("APP_DATA_DIR")
            else _ROOT / "logs")
try:
    _log_dir.mkdir(parents=True, exist_ok=True)
    _log_handlers.append(logging.FileHandler(str(_log_dir / "webapp.log"), encoding="utf-8"))
except OSError as _e:
    print(f"[webapp] 日志文件初始化失败，仅输出到控制台: {_e}", file=sys.stderr)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
    handlers=_log_handlers,
    force=True,
)
logger = logging.getLogger("webapp")

# 启动可观测性（0.11.5）：模块级初始化起点、网关 socket 就绪标志、看门狗。
# 看门狗只在 main() 内启动（不在 import 期，避免测试导入时产生定时线程）
_BOOT_T0 = time.monotonic()
_SERVE_READY = threading.Event()
_WATCHDOG_ENV = "DEEN_STARTUP_WATCHDOG_SECONDS"
_WATCHDOG_DEFAULT_TIMEOUT = 45.0


def _boot_elapsed() -> float:
    """自本模块模块级初始化起的累计耗时（秒），用于启动阶段耗时日志。"""
    return time.monotonic() - _BOOT_T0


def _dump_all_thread_stacks() -> None:
    """看门狗诊断：把当前所有线程的栈帧逐条写入日志（只读诊断，不改状态）。"""
    frames = sys._current_frames()
    for t in threading.enumerate():
        frame = frames.get(t.ident)
        if frame is None:
            continue
        stack = "".join(traceback.format_stack(frame, limit=12)).rstrip()
        logger.error("看门狗线程栈: thread=%s daemon=%s\n%s", t.name, t.daemon, stack)


def _start_startup_watchdog() -> None:
    """启动看门狗（daemon）：_SERVE_READY 超时未置位 → 转储全部线程栈后退出。

    阈值取环境变量 DEEN_STARTUP_WATCHDOG_SECONDS，默认 45 秒（早于 fnOS
    生命周期脚本的等待窗口，保证栈先落盘）；非法值回退默认，<=0 表示关闭。
    只转储不退出进程：超时收尾仍由 fnOS 生命周期脚本负责。
    """
    raw = os.environ.get(_WATCHDOG_ENV, "")
    try:
        timeout = float(raw) if raw.strip() else _WATCHDOG_DEFAULT_TIMEOUT
    except ValueError:
        logger.warning("%s=%r 非法，看门狗使用默认 %.0fs",
                       _WATCHDOG_ENV, raw, _WATCHDOG_DEFAULT_TIMEOUT)
        timeout = _WATCHDOG_DEFAULT_TIMEOUT
    if timeout <= 0:
        return

    def _watch() -> None:
        if _SERVE_READY.wait(timeout):
            return
        logger.error("启动看门狗: 已过 %.0f 秒仍未进入 serve()"
                     "（或网关 socket 未就绪），转储全部线程栈", timeout)
        _dump_all_thread_stacks()

    threading.Thread(target=_watch, name="startup-watchdog", daemon=True).start()


def _parse_data_dir_arg(argv=None):
    """解析 --data-dir 启动参数；未知参数忽略，不影响其他启动方式"""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--data-dir", help="数据目录（数据库为 <目录>/downloads.db）")
    args, _ = parser.parse_known_args(argv)
    return args


from flask import Flask, request, session

from models import DEFAULT_SETTINGS, init_db, Setting
from task_manager import TaskManager
from core.providers.kugou import bridge as kugou_bridge
from core.providers.netease import bridge
from core.providers.qq import bridge as qq_bridge
from core.apple import bridge as apple_bridge
from apple_manager import AppleManager
from import_manager import ImportManager
from routes.api import api_bp
from announcement import CACHE_FILENAME, get_service as get_announcement_service
from routes.views import views_bp
from version import get_version
from output_dir_sync import sync_startup_output_dir

# 客户端版本号（从项目根目录 VERSION 文件读取，统一管理）
__version__ = get_version()

app = Flask(__name__)
# Session 签名密钥：在数据目录确定后由 _resolve_secret_key() 三级解析
# （环境变量 > 数据目录持久化文件 > 硬编码兜底告警），见下方 DB_PATH 之后
app.config["SESSION_COOKIE_NAME"] = "md_session"
# 版本号入 config（账号导出文件等处经 current_app.config 读取）
app.config["APP_VERSION"] = __version__

# 飞牛统一网关环境变量（模块级读取一次；未设置表示普通 TCP 模式）
GATEWAY_SOCKET = os.environ.get("FNNAS_GATEWAY_SOCKET") or None
GATEWAY_PREFIX = (os.environ.get("FNNAS_GATEWAY_PREFIX") or "").strip().rstrip("/")
if GATEWAY_PREFIX:
    # 网关前缀模式的登录 cookie 绑定到前缀路径，避免被同域其他应用读取
    app.config["SESSION_COOKIE_PATH"] = GATEWAY_PREFIX

# 网关免密登录：飞牛 App 内嵌 WebView 经 fn connect 中转打开时，iframe 中的
# 业务 cookie 可能被第三方策略丢弃，导致登录后会话无法保持。统一网关已校验
# fnOS 会话并注入 X-Trim-* 可信头，故在网关模式下据其自动建立宿主会话。
# 仅在 Unix Socket 网关模式注册；TCP 模式（本地/Windows/Docker）绝不可信任
# 这些头——客户端可自行伪造，启用即等于提权漏洞（serve() 为 socket/TCP 二选一）。
if GATEWAY_SOCKET:
    from auth import gateway_auto_login, gateway_identity_drift

    _gateway_header_probe_done = False

    @app.before_request
    def _gateway_auto_login_hook():
        global _gateway_header_probe_done
        if not _gateway_header_probe_done:
            # 首请求一次性自检：确认网关确实注入鉴权头（部署后日志可查）
            _gateway_header_probe_done = True
            if request.headers.get("X-Trim-Username"):
                logger.info("网关鉴权头就绪（X-Trim-Username=%s），免密登录启用",
                            request.headers.get("X-Trim-Username"))
            else:
                logger.warning("网关模式未见 X-Trim-* 头：免密登录不可用"
                               "（请确认请求经统一网关转发）")
        # P2：先做身份漂移校验——SSO 会话的飞牛身份变化时废弃旧会话，
        # 否则旧会话会一直沿用前一个飞牛账号的宿主身份。
        # strict 策略下返回 True 表示已抑制，本次不再自动登录；
        # rebind 策略下会话已清空，随后的 auto_login 会按新身份重建。
        if gateway_identity_drift():
            return None
        gateway_auto_login()


@app.context_processor
def inject_version():
    """把版本号注入所有模板上下文，供 {{ version }} 使用"""
    return {"version": __version__}


@app.context_processor
def inject_user_flag():
    """把 is_admin 注入所有模板上下文，供前端隐藏管理员专属操作（如保存设置）"""
    from auth import current_user
    try:
        user = current_user()
    except Exception:       # 无请求上下文等场景下渲染模板不该炸
        user = None
    return {"is_admin": bool(user and user.is_admin)}


@app.context_processor
def inject_gateway_flag():
    """注入网关相关模板变量（两个语义必须分开）

    - is_gateway：部署级常量，表示"进程跑在飞牛统一网关（Unix Socket）下"，
      供用户管理页的改名告警等"部署形态"判断使用；
    - auth_source：会话级认证来源（"gateway"=本次由可信头免密建立，
      "password"=用户手动输入账号密码）。模板据此决定显示「飞牛账号免密登录」
      标记还是「退出登录」入口——旧实现用 is_gateway 判断，导致密码登录
      的会话也被标成免密登录、且退出入口被隐藏；
    - gateway_identity：当前请求的飞牛身份（仅网关模式可信），供用户管理页
      「绑定到当前飞牛账号」使用；TCP 模式一律 None，绝不向模板暴露可伪造值。
    """
    identity = None
    if GATEWAY_SOCKET:
        identity = {
            "username": (request.headers.get("X-Trim-Username") or "").strip(),
            "uid": (request.headers.get("X-Trim-Userid") or "").strip(),
        }
    return {
        "is_gateway": bool(GATEWAY_SOCKET),
        "auth_source": session.get("auth_source"),
        "gateway_identity": identity,
    }


@app.context_processor
def inject_static_v():
    """静态文件带 mtime 缓存戳的 URL：{{ static_v('js/xxx.js') }}

    文件一修改 URL 即变化，浏览器缓存自动失效（解决改 JS 后页面
    不生效的问题）；文件不存在时回退 ?v=0。
    """
    def static_v(filename: str) -> str:
        from flask import url_for
        p = _WEBAPP / "static" / filename
        try:
            ts = int(p.stat().st_mtime)
        except OSError:
            ts = 0
        return f"{url_for('static', filename=filename)}?v={ts}"
    return {"static_v": static_v}

# 初始化数据库：位置优先级 --data-dir > APP_DATA_DIR 环境变量 > 缺省(exe同目录/项目根)
_data_dir = _parse_data_dir_arg().data_dir
if _data_dir:
    DB_PATH = Path(_data_dir).expanduser().resolve() / "downloads.db"
elif os.environ.get("APP_DATA_DIR"):
    DB_PATH = Path(os.environ["APP_DATA_DIR"]).expanduser().resolve() / "downloads.db"
else:
    DB_PATH = _ROOT / "downloads.db"   # 缺省：保持原行为


def _resolve_secret_key() -> str:
    """Session 签名密钥三级解析：环境变量 > 数据目录持久化文件 > 硬编码兜底

    源码公开场景下硬编码密钥可被用于伪造管理员 session cookie，故首启生成
    随机密钥并持久化到数据目录（与数据库同目录）。仅当文件系统不可写等极端
    情况才回退硬编码并显式告警（保证 fnOS 只读安装目录场景不拒绝启动——
    网关模式数据卷可写，正常不会走到兜底）。密钥变更 = 全部 session 失效，
    用户重新登录即可（属预期）。
    """
    env_key = os.environ.get("FLASK_SECRET_KEY")
    if env_key:
        return env_key
    key_file = DB_PATH.parent / "secret_key"
    fallback = "netease-downloader-secret-key-v060"
    try:
        if key_file.exists():
            val = key_file.read_text(encoding="utf-8").strip()
            if val:
                return val
        import secrets
        val = secrets.token_hex(32)
        key_file.parent.mkdir(parents=True, exist_ok=True)
        # O_CREAT|O_EXCL 原子创建：并发首启只有一个进程写入成功
        try:
            fd = os.open(str(key_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(val)
        except FileExistsError:
            val = key_file.read_text(encoding="utf-8").strip() or val
        return val
    except OSError as e:
        logger.warning("密钥文件读写失败（目录只读？），回退默认密钥（会话可被伪造，不安全）: %s", e)
        return fallback


app.config["SECRET_KEY"] = _resolve_secret_key()

# 旧库迁移：数据位置被指定、且老库仍在程序目录时，自动搬迁（含 SQLite
# 附属文件）。搬迁失败 → 回滚 + 拒绝启动（db_migrate 内 SystemExit），
# 不再静默降级新空库（静默降级曾是"升级后被强制改密"的数据漂移根因）
from db_migrate import migrate_old_db
migrate_old_db(_ROOT, DB_PATH)

init_db(app, str(DB_PATH))
logger.info("数据库文件: %s", DB_PATH)
logger.info("启动阶段: 数据库初始化完成，累计 %.2fs", _boot_elapsed())

# 启动自愈（0.11.4）：output_dir 指向的配置目录不可用时回退默认目录并写库
# 留档（output_dir_previous）；网关模式下默认 raw 也在此规整为数据卷绝对路径。
# 必须放在下方旧首启段之前：旧段只写库不建目录，若先执行会让自愈读到不存在
# 的绝对路径而白等复核。自愈任何失败都不得阻断启动。
try:
    with app.app_context():
        _sync = sync_startup_output_dir(base_dir=_ROOT)
        if _sync.get("changed"):
            logger.info("启动时已写回 output_dir: %s -> %s", _sync["old"], _sync["new"])
        elif _sync.get("error"):
            logger.error("下载目录自愈未完成（不阻断启动）: %s", _sync["error"])
except Exception as e:
    logger.error("下载目录自愈异常（不阻断启动）: %s: %s", type(e).__name__, e)

# 网关模式首启：把默认下载目录固定为持久化数据卷下的绝对路径
# （APP_DATA_DIR 由生命周期脚本注入为 TRIM_PKGVAR/data；init_db 会预写
#  默认值 output_dir=downloads，故判定条件是"仍为默认值"才覆盖，用户手动
#  修改过的路径不受影响）
if GATEWAY_SOCKET and os.environ.get("APP_DATA_DIR"):
    _default_downloads = str(Path(os.environ["APP_DATA_DIR"]).resolve() / "downloads")
    with app.app_context():
        _current_out = Setting.get("output_dir", "downloads")
        if _current_out in ("", "downloads"):
            Setting.set("output_dir", _default_downloads)
            logger.info("网关模式首启：默认下载目录固定为 %s", _default_downloads)

# 缓存目录固定为 <有效下载目录>/.apple-cache：apple_cache_dir 独立配置已废弃
# （保留键仅为兼容旧前端/脚本），启动时一次性清空库内非空旧值并留痕
with app.app_context():
    _legacy_cache_dir = str(Setting.get("apple_cache_dir", "") or "").strip()
    if _legacy_cache_dir:
        Setting.set("apple_cache_dir", "")
        logger.warning(
            "apple_cache_dir 已废弃（缓存目录固定为 <下载目录>/.apple-cache），"
            "已清空库内旧值: %s", _legacy_cache_dir)

# 注册蓝图
app.register_blueprint(views_bp)
app.register_blueprint(api_bp, url_prefix="/api")

# 初始化任务管理器
# TaskManager 不再持有 app（数据库走进程级兜底路径，worker 线程无需 app_context）
task_manager = TaskManager()
app.config["TASK_MANAGER"] = task_manager

# Apple Music（AMDL）任务桥：线程只在 main() 内 start()，import 阶段不启线程
apple_manager = AppleManager()
app.config["APPLE_MANAGER"] = apple_manager
task_manager.set_apple_manager(apple_manager)

# 导入歌单匹配管理：import 阶段不启线程；main() 内显式 start() 续跑遗留批次。
# 与 announcement 的差异原因：匹配线程只需按需唤醒（创建/恢复批次时也会拉起），
# 但进程重启后必须主动扫一次 pending/matching 批次，否则断点续跑承诺不成立；
# 公告线程则必须启动即拉取。两者策略不同属有意设计。
import_manager = ImportManager(task_manager=task_manager)
app.config["IMPORT_MANAGER"] = import_manager

# 弹窗公告服务（0.9.1）：缓存落数据目录；线程只在 main() 内 start()，
# import 阶段不起线程、不读网络（测试友好）
announcement_service = get_announcement_service()
announcement_service.configure(DB_PATH.parent / CACHE_FILENAME)
logger.info("启动阶段: 模块级初始化完成，累计 %.2fs", _boot_elapsed())


@app.after_request
def _no_cache_html(resp):
    """HTML 页面禁止浏览器缓存：页面永远取最新（JS/CSS 由 static_v
    的 mtime 缓存戳控制失效），避免改代码后浏览器仍用旧页面/旧脚本"""
    if resp.mimetype == "text/html":
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.template_filter("filesize")
def filesize_filter(size: int) -> str:
    """文件大小格式化"""
    if not size:
        return "0 B"
    for unit in ["B", "KB", "MB", "GB"]:
        if size < 1024:
            return f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def _read_web_bind() -> tuple:
    """从设置读取 web 服务监听地址（启动时调用）

    支持格式: "host:port"、":port"、"port"、"*:port"
    返回 (host, port) 元组
    """
    with app.app_context():
        raw = str(Setting.get("web_port", "*:45600")).strip()

    # 纯端口号，默认监听所有网卡
    if ":" not in raw:
        try:
            return ("0.0.0.0", int(raw))
        except (TypeError, ValueError):
            return ("0.0.0.0", 45600)

    host, _, port_str = raw.rpartition(":")
    if host == "" or host == "*":
        host = "0.0.0.0"
    try:
        return (host, int(port_str))
    except (TypeError, ValueError):
        return ("0.0.0.0", 45600)


class PrefixMiddleware:
    """WSGI 前缀中间件：剥离网关前缀、设置 SCRIPT_NAME

    飞牛统一网关把 /app/deen-music-downloader/xxx 原样转发到 Unix Socket，
    本中间件把前缀写入 SCRIPT_NAME、从 PATH_INFO 剥离，使 Flask 内部
    路由、url_for、静态资源自动带上前缀。非网关模式不启用。
    """

    def __init__(self, app, prefix: str):
        self.app = app
        self.prefix = prefix.rstrip("/")

    def __call__(self, environ, start_response):
        path = environ.get("PATH_INFO", "")
        if path == self.prefix or path.startswith(self.prefix + "/"):
            environ["SCRIPT_NAME"] = self.prefix
            environ["PATH_INFO"] = path[len(self.prefix):] or "/"
        return self.app(environ, start_response)


def _log_socket_setup_error(exc: OSError, socket_file: Path, phase: str) -> None:
    """网关 socket 准备/绑定失败的中文诊断（分支 A：多为安装目录不可写）。"""
    parent = socket_file.parent
    try:
        st = parent.stat()
        owner = f"uid={st.st_uid} mode={oct(st.st_mode & 0o7777)}"
    except OSError:
        owner = "（父目录无法 stat，可能不存在）"
    uid = getattr(os, "getuid", lambda: -1)()
    if exc.errno == errno.EADDRINUSE:
        hint = "常见原因: 该 socket 路径已被其他进程占用（残留实例），请检查进程列表"
    elif exc.errno in (errno.EACCES, errno.EPERM):
        hint = ("常见原因: 安装目录对当前运行用户不可写（网关 socket 位于 $TRIM_APPDEST 下）。"
                "处置: 停止应用后以 root 执行 chown -R <运行用户>:<运行用户组> <安装目录>，"
                "并确认安装目录对运行用户可写（chmod u+rwx <安装目录>）后重试")
    else:
        hint = "请检查网关 socket 路径所在目录的状态与权限"
    logger.error(
        "网关 socket %s失败: %s；path=%s；当前 uid=%s；父目录属主/权限=%s；%s",
        phase, exc, socket_file, uid, owner, hint,
    )


def serve(app, gateway_socket, gateway_prefix, host, port) -> None:
    """监听入口：网关模式走 Unix Socket，否则保持原有 TCP 行为（兼容本地/Windows）"""
    if not gateway_socket:
        _SERVE_READY.set()                     # TCP 模式无网关 socket 判定
        app.run(host=host, port=port, debug=False, use_reloader=False, threaded=True)
        return
    from werkzeug.serving import make_server
    # 确保 Socket 父目录存在，并清理陈旧的残留 socket（防绑定失败）
    socket_file = Path(gateway_socket)
    try:
        socket_file.parent.mkdir(parents=True, exist_ok=True)
        if socket_file.exists():
            socket_file.unlink()
    except OSError as e:
        _log_socket_setup_error(e, socket_file, "准备")
        raise
    # 包一层前缀中间件（非网关模式无此层）
    wrapped = PrefixMiddleware(app, gateway_prefix) if gateway_prefix else app
    # 注意：host 参数必须带 unix:// 前缀——Werkzeug 的
    # select_address_family() 只识别以 "unix://" 开头的 host，
    # 裸绝对路径会被当作 IPv4 主机名解析，启动直接失败
    try:
        srv = make_server(f"unix://{gateway_socket}", 0, wrapped, threaded=True)
    except OSError as e:
        _log_socket_setup_error(e, socket_file, "绑定")
        raise
    # socket 已 bind：结束看门狗计时并记录就绪耗时
    _SERVE_READY.set()
    logger.info("启动阶段: 网关 socket 就绪，累计 %.2fs", _boot_elapsed())
    # Socket 权限 0o660（飞牛网关同组访问）；失败再放宽 0o666
    try:
        socket_file.chmod(0o660)
    except OSError:
        try:
            socket_file.chmod(0o666)
        except OSError as e:
            logger.warning("网关 socket 权限设置失败（保持默认权限）: %s", e)
    logger.info("统一网关模式: socket=%s prefix=%s", gateway_socket, gateway_prefix)
    srv.serve_forever()


def _start_api_bridges(bridges: list[tuple[str, Any]]) -> None:
    """后台线程体：逐个拉起 auto_start 的 API 桥接。

    - start() 幂等且锁内串行；失败只记 WARNING（与原 main() 行为一致），
      不影响 Web 服务（已在 serve() 中就绪）
    - 客户端 base_url 属性自带惰性 start()：本线程尚未拉起时，首个业务
      请求会在锁上等待/自行拉起，语义与 auto_start=false 的"用到再拉"一致
    """
    for name, br in bridges:
        if not br.auto_start:
            continue
        try:
            br.start()
            logger.info("%sAPI 服务就绪: %s", name, br.base_url)
        except RuntimeError as e:
            logger.warning("%sAPI 服务启动失败: %s", name, e)
        except Exception as e:            # 后台线程兜底：任何异常不得带崩线程
            logger.warning("%sAPI 服务启动异常: %s", name, e)


def main() -> None:
    _start_startup_watchdog()
    host, port = _read_web_bind()
    # Setting.get 需在 app context 内调用；读出后显式传入，
    # get_bridge 自身不碰数据库
    with app.app_context():
        auto_start = Setting.get("ncm_api_auto_start", "true") == "true"
        try:
            ncm_api_port = int(Setting.get("ncm_api_port", "45601"))
        except (TypeError, ValueError):
            ncm_api_port = 45601
        qq_auto_start = Setting.get("qq_api_auto_start", "true") == "true"
        try:
            qq_api_port = int(Setting.get("qq_api_port", "45602"))
        except (TypeError, ValueError):
            qq_api_port = 45602
        kugou_auto_start = Setting.get("kugou_api_auto_start", "true") == "true"
        try:
            kugou_api_port = int(Setting.get("kugou_api_port", "45603"))
        except (TypeError, ValueError):
            kugou_api_port = 45603
        apple_auto_start = Setting.get("apple_api_auto_start", "true") == "true"
        try:
            apple_api_port = int(Setting.get("apple_api_port", "45604"))
        except (TypeError, ValueError):
            apple_api_port = 45604
        try:
            apple_timeout = float(Setting.get("apple_timeout_seconds", "20") or 20)
        except (TypeError, ValueError):
            apple_timeout = 20.0
        apple_settings = {k: Setting.get(k, v) for k, v in
                          DEFAULT_SETTINGS.items()
                          if (k.startswith("apple_") and k != "apple_cache_dir")
                          or k in ("output_dir", "overwrite_existing",
                                   "filename_include_album",
                                   "path_template", "filename_template")}
    ncm_bridge = bridge.get_bridge(auto_start=auto_start, port=ncm_api_port)
    # atexit 注册必须写在 main() 内（此时单例已用真实 auto_start 创建）；
    # 若放模块顶层会在 import 时以默认 auto_start=True 先建单例，忽略用户配置
    atexit.register(ncm_bridge.stop)
    qq_bridge_inst = qq_bridge.get_bridge(auto_start=qq_auto_start, port=qq_api_port)
    atexit.register(qq_bridge_inst.stop)
    kugou_bridge_inst = kugou_bridge.get_bridge(auto_start=kugou_auto_start, port=kugou_api_port)
    atexit.register(kugou_bridge_inst.stop)
    apple_bridge_inst = apple_bridge.get_bridge(auto_start=apple_auto_start, port=apple_api_port)
    apple_bridge_inst.set_settings(apple_settings, timeout_seconds=apple_timeout)
    atexit.register(apple_bridge_inst.stop)
    apple_manager.set_bridge(apple_bridge_inst)
    # API 桥接后台异步启动：同步启动曾在 serve() 之前阻塞最长 6×60s，
    # 撞上飞牛启动脚本 60s socket 等待窗口导致应用启动失败（见
    # 《修复方案-API桥接后台异步启动-2026-09-27.md》§1）。
    # daemon 线程 + 逐个串行，顺序与原逻辑一致（ncm → qq → kugou）
    threading.Thread(
        target=_start_api_bridges,
        args=([
            ("网易云", ncm_bridge),
            ("QQ音乐", qq_bridge_inst),
            ("酷狗音乐", kugou_bridge_inst),
            ("Apple Music", apple_bridge_inst),
        ],),
        name="api-bridge-starter",
        # daemon=True 是方案成立的关键：主进程退出时该线程被强制带走，
        # 避免 stop() 在 finally 处阻塞等待；在途子进程由 spawn_protected
        # 的 PDEATHSIG / Win 作业对象兜底回收
        daemon=True,
    ).start()
    logger.info("启动阶段: API 桥接后台线程已启动，累计 %.2fs", _boot_elapsed())
    logger.info("API 服务转后台启动，Web 服务先行就绪")
    task_manager.start()
    logger.info("启动阶段: task_manager 启动完成，累计 %.2fs", _boot_elapsed())
    apple_manager.start()
    logger.info("启动阶段: apple_manager 启动完成，累计 %.2fs", _boot_elapsed())
    announcement_service.start()   # 首抓延迟 20s，之后每 12 小时一次
    logger.info("启动阶段: announcement 启动完成，累计 %.2fs", _boot_elapsed())
    # 续跑遗留的 pending/matching 导入批次（进程重启后断点续跑）
    import_manager.start()
    logger.info("启动阶段: import_manager 启动完成，累计 %.2fs", _boot_elapsed())
    logger.info("=" * 50)
    logger.info("Deen音乐下载器 Web 服务启动 (v%s)", __version__)
    if GATEWAY_SOCKET:
        logger.info("飞牛统一网关模式: socket=%s prefix=%s", GATEWAY_SOCKET, GATEWAY_PREFIX or "(未配置)")
    else:
        logger.info("访问地址: http://localhost:%d", port)
    logger.info("=" * 50)
    logger.info("启动阶段: 进入 serve()，累计 %.2fs", _boot_elapsed())
    try:
        serve(app, GATEWAY_SOCKET, GATEWAY_PREFIX, host, port)
    finally:
        apple_manager.stop()
        task_manager.stop()
        announcement_service.stop()
        ncm_bridge.stop()          # 主程序退出 -> 自动关闭 API 服务
        qq_bridge_inst.stop()      # 主程序退出 -> 自动关闭 QQ音乐API 服务
        kugou_bridge_inst.stop()   # 主程序退出 -> 自动关闭 酷狗音乐API 服务
        apple_bridge_inst.stop()   # 主程序退出 -> 自动关闭 Apple Music(AMDL) 服务


if __name__ == "__main__":
    main()
