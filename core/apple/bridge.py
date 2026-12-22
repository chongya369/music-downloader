"""AMDL（Apple Music 下载器）子进程管理（跨平台单例）。

拉起预编译二进制：
    amdl serve --listen 127.0.0.1:<port> --db <APP_DATA_DIR>/apple/amdl.db --no-console

启动后通过 PUT /api/v1/config 幂等下发 Deen 侧运行配置（缓存目录、
路径模板、禁止边车文件、禁止自主重试等，见方案 §5.5）。同时固定单线程下载
（``download.max_running_jobs=1`` / ``download.max_parallel_downloads=1``）：
两键为 AMDL 重启类键，PUT 响应 ``pending_restart`` 命中时调用
``POST /api/v1/system/restart`` 原地重启并等待生效。子进程生命周期由
``_proc.spawn_protected`` 保证父亡子亡；Linux 启动前做执行位兜底。
"""

import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

from core.providers import _proc
from core.apple.client import AmdlClient, AmdlError
from core.paths import resolve_output_dir as _resolve_paths_output_dir

logger = logging.getLogger(__name__)

_BINARIES = {"win32": "amdl.exe", "linux": "amdl"}

# 独立进程运行时的 AMDL meta 环境变量（含 AMDL_<SECTION>_<KEY> 键覆盖，
# 统一按前缀清理；否则会锁定键，使 PUT /config 返回 422 config_key_not_mutable）
_AMDL_ENV_PREFIX = "AMDL_"

_LIBRARY_PATH_FORMAT = "library/{AlbumId}/{SongNumber:02d} {SongName}"
_PLAYLIST_PATH_FORMAT = "playlists/{PlaylistName}/{SongNumber:02d} {SongName}"

# 固定单线程下载（网络/媒体传输维度）：1 个并发 run × 1 路媒体传输（AMDL 默认 3 / 16）。
# 两键均为 AMDL 重启类键：PUT /config 只保存，POST /system/restart 后生效。
# max_parallel_downloads 同时约束进程级媒体传输、分片池与 HTTP 连接池；
# 解密池固定为 GOMAXPROCS，不受该配置约束。
_CONCURRENCY_CONFIG_KEYS = (
    "download.max_running_jobs",
    "download.max_parallel_downloads",
)


def _resolve_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # core/apple/bridge.py → code 根目录
    return Path(__file__).resolve().parents[2]


def _resolve_output_dir(settings: dict, base_dir: Path | None = None,
                        *, create_default: bool = False) -> Path:
    """解析有效下载目录（委托 core.paths 统一解析器）。"""
    out = _resolve_paths_output_dir(
        settings.get("output_dir") if settings else None,
        base_dir or _resolve_base_dir(),
        create_default=create_default,
    )
    return out.path


def resolve_cache_dir(settings: dict, base_dir: Path | None = None,
                      *, create_default: bool = False) -> Path:
    """缓存目录恒等于 <有效下载目录>/.apple-cache（apple_cache_dir 已废弃忽略）。"""
    out_dir = _resolve_output_dir(settings, base_dir,
                                  create_default=create_default)
    return (out_dir / ".apple-cache").resolve()


def build_config_patch(settings: dict, data_dir: Path,
                       base_dir: Path | None = None,
                       cache_dir: Path | None = None) -> dict:
    """按方案 §5.5 构造 PUT /api/v1/config 的配置补丁（只含要改的键）。

    ``cache_dir`` 传入时直接使用（与 spawn 时 env 覆盖同源派生，避免两次
    解析产生字符串差异触发 422 剔除重试）；未传时按统一解析器推导。
    """
    data_dir = Path(data_dir)
    if cache_dir is None:
        cache_dir = resolve_cache_dir(settings, base_dir)
    else:
        cache_dir = Path(cache_dir)
    storefront = str(settings.get("apple_storefront") or "").strip().lower() or "cn"
    lossless = str(settings.get("apple_lossless_format") or "alac").strip().lower()
    if lossless not in ("alac", "flac"):
        lossless = "alac"
    priority_raw = str(settings.get("apple_quality_priority") or "alac,aac")
    priority = [x.strip() for x in priority_raw.split(",") if x.strip()]
    if not priority:
        priority = ["alac", "aac"]
    return {
        "download": {
            "downloads_dir": str(cache_dir),
            "temp_dir": str((data_dir / "tmp").resolve()),
            "library_path_format": _LIBRARY_PATH_FORMAT,
            "playlist_path_format": _PLAYLIST_PATH_FORMAT,
            "save_album_cover": False,
            "save_artist_cover": False,
            "save_playlist_cover": False,
            "lyrics_files": [],
            "motion_cover_files": [],
            "embed_cover": True,
            "embed_lyrics": True,
            "give_up_after_runs": 1,
            "max_attempts": 2,
            "overwrite_existing": False,
            "quality_priority": priority,
            "lossless_format": lossless,
            "max_running_jobs": 1,
            "max_parallel_downloads": 1,
        },
        "library_sync": {"enabled": False},
        "catalog": {
            "default_storefront": storefront,
            "album_track_url_mode": "song",
            "motion_artwork_enabled": False,
        },
        "logging": {"console": True, "buffer_size": 2000},
        "simulate": {"enabled": False},
    }


def sanitized_env(env: dict | None = None) -> dict:
    """返回清理过 AMDL_* meta 变量的环境副本（不修改 os.environ）。"""
    src = os.environ if env is None else env
    out = {}
    for k, v in src.items():
        if str(k).upper().startswith(_AMDL_ENV_PREFIX):
            continue
        out[k] = v
    return out


class AmdlBridge:
    """AMDL 子进程桥接（幂等 start/stop/status）。"""

    def __init__(self, bin_dir: Path | str, data_dir: Path | str,
                 port: int = 0, timeout: float = 30.0, auto_start: bool = True):
        self.bin_dir = Path(bin_dir).resolve()
        self.bin_path = self.bin_dir / _BINARIES.get(sys.platform, "")
        self.data_dir = Path(data_dir).resolve()
        self.db_path = self.data_dir / "amdl.db"
        self.timeout = float(timeout or 30.0)
        self._preferred_port = int(port or 0)
        self.auto_start = auto_start
        self.proc: subprocess.Popen | None = None
        self.port: int | None = None
        self.base_url: str | None = None
        self._lock = threading.Lock()
        self._log_fh = None
        self._log_path: str | None = None
        self._config_provisioned = False
        self._config_error: str = ""
        self._timeout_seconds: float | None = None
        self._start_settings: dict = {}

    def set_settings(self, settings: dict, timeout_seconds: float | None = None) -> None:
        """登记后台自启动（start() 无参）时使用的设置快照。"""
        self._start_settings = dict(settings or {})
        self._timeout_seconds = timeout_seconds

    # ------------------------------------------------------------------
    # 状态
    # ------------------------------------------------------------------
    def status(self) -> dict:
        p = self.proc
        return {
            "running": self._is_alive(),
            "port": self.port,
            "preferred_port": self._preferred_port,
            "base_url": self.base_url,
            "pid": p.pid if p else None,
            "exe": str(self.bin_path),
            "platform": sys.platform,
            "bin_exists": self.bin_path.exists(),
            "auto_start": self.auto_start,
            "data_dir": str(self.data_dir),
            "db_path": str(self.db_path),
            "config_provisioned": self._config_provisioned,
            "config_error": self._config_error,
        }

    def client(self) -> AmdlClient | None:
        if not self.base_url:
            return None
        return AmdlClient(self.base_url, timeout=float(self._timeout_seconds or 20))

    # ------------------------------------------------------------------
    # 启动 / 停止
    # ------------------------------------------------------------------
    def start(self, settings: dict | None = None,
              timeout_seconds: float | None = None) -> str:
        """启动（幂等），返回 base_url；失败抛 RuntimeError（中文原因）。"""
        with self._lock:
            if self._is_alive():
                return self.base_url
            if settings is None:
                settings = getattr(self, "_start_settings", None) or {}
            if timeout_seconds is None:
                timeout_seconds = getattr(self, "_timeout_seconds", None)
            self.proc = None
            self.port = None
            self.base_url = None
            self._config_provisioned = False
            self._config_error = ""
            self._timeout_seconds = timeout_seconds
            if not self.bin_path.exists():
                raise RuntimeError(
                    f"未找到 AMDL 二进制: {self.bin_path}，请确认已放入 api 目录"
                )
            if sys.platform == "linux":
                try:
                    self.bin_path.chmod(0o755)
                except PermissionError:
                    if not os.access(self.bin_path, os.X_OK):
                        raise RuntimeError(
                            f"无法为 {self.bin_path} 设置执行权限且文件不可执行"
                        )
                    logger.debug("%s 已可执行，跳过 chmod", self.bin_path.name)
            try:
                self.data_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise RuntimeError(f"无法创建 AMDL 数据目录 {self.data_dir}: {e}") from e

            # 启动期目录准备：与后续 _provision_config 的补丁同源派生
            # （NR-2：只解析一次），并通过环境变量注入覆盖 amdl.db 中可能
            # 残留的旧设备绝对路径（env 层级高于 DB，启动期 MkdirAll 用
            # 生效配置，避免旧库路径不存在导致进程退出形成死锁）。
            out_dir = _resolve_output_dir(settings or {}, create_default=True)
            cache_dir = (out_dir / ".apple-cache").resolve()
            tmp_dir = (self.data_dir / "tmp").resolve()
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise RuntimeError(f"无法创建 Apple 缓存目录 {cache_dir}: {e}") from e
            try:
                tmp_dir.mkdir(parents=True, exist_ok=True)
            except OSError as e:
                raise RuntimeError(f"无法创建 AMDL 临时目录 {tmp_dir}: {e}") from e

            last_exc: Exception | None = None
            for attempt in range(2):
                if attempt:
                    logger.warning("AMDL 探活失败，换随机端口重试一次")
                self._close_log()
                self.port = self._find_free_port(self._preferred_port if attempt == 0 else 0)
                listen = f"127.0.0.1:{self.port}"
                cmd = [
                    str(self.bin_path), "serve",
                    "--listen", listen,
                    "--db", str(self.db_path),
                    "--no-console",
                ]
                env = sanitized_env()
                env["AMDL_DOWNLOAD_DOWNLOADS_DIR"] = str(cache_dir)
                env["AMDL_DOWNLOAD_TEMP_DIR"] = str(tmp_dir)
                log_fh, log_path = _proc.open_api_log("amdl")
                self._log_fh = log_fh
                self._log_path = log_path
                try:
                    self.proc = _proc.spawn_protected(
                        cmd, cwd=str(self.data_dir), env=env,
                        stdout=log_fh if log_fh else subprocess.DEVNULL,
                        stderr=subprocess.STDOUT if log_fh else subprocess.DEVNULL,
                    )
                except OSError as e:
                    self._close_log()
                    self.port = None
                    raise RuntimeError(f"AMDL 进程启动失败（{e}），请检查二进制与执行权限") from e
                self.base_url = f"http://127.0.0.1:{self.port}"
                try:
                    self._wait_ready(self.timeout)
                    self._provision_config(settings or {}, timeout_seconds,
                                           cache_dir=cache_dir)
                    return self.base_url
                except Exception as e:
                    self._kill_proc()
                    self.proc = None
                    self.port = None
                    self.base_url = None
                    last_exc = e
                    if ("create downloads dir" in str(e)
                            or "create temp dir" in str(e)):
                        logger.warning("AMDL 启动目录类错误，跳过换端口重试: %s", e)
                        break
            assert last_exc is not None
            if isinstance(last_exc, RuntimeError):
                raise last_exc
            raise RuntimeError(f"AMDL 服务启动失败: {last_exc}")

    def stop(self) -> None:
        with self._lock:
            self._kill_proc()
            self.proc = None
            self.port = None
            self.base_url = None
            self._config_provisioned = False
            self._close_log()

    def _close_log(self) -> None:
        if self._log_fh is not None:
            try:
                self._log_fh.close()
            except OSError:
                pass
            self._log_fh = None

    def _kill_proc(self) -> None:
        if self.proc is None:
            return
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=5)

    def _is_alive(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def _find_free_port(self, preferred: int = 0) -> int:
        if preferred > 0:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                try:
                    s.bind(("127.0.0.1", preferred))
                    return preferred
                except OSError:
                    pass
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def _log_tail(self, max_chars: int = 800) -> str:
        """读取 AMDL 日志尾部（仅用于异常信息增强，失败返回空串）。"""
        if not self._log_path:
            return ""
        try:
            with open(self._log_path, "r", encoding="utf-8",
                      errors="replace") as f:
                f.seek(0, os.SEEK_END)
                size = f.tell()
                f.seek(max(0, size - max_chars * 4))
                data = f.read()
        except OSError:
            return ""
        return data[-max_chars:].strip()

    def _wait_ready(self, timeout: float) -> None:
        deadline = time.time() + timeout
        url = f"{self.base_url}/api/v1/health"
        while time.time() < deadline:
            if self.proc.poll() is not None:
                tail = (f"（exit code={self.proc.returncode}，输出见 {self._log_path}）"
                        if self._log_path else "")
                log_tail = self._log_tail()
                if log_tail:
                    tail += f"；日志尾部: {log_tail}"
                raise RuntimeError(f"AMDL 进程异常退出{tail}")
            try:
                r = requests.get(url, timeout=2, proxies={"http": None, "https": None})
                if r.status_code in (200, 503):
                    return
            except requests.exceptions.RequestException:
                pass
            time.sleep(0.25)
        raise RuntimeError("AMDL 服务启动超时")

    def _provision_config(self, settings: dict,
                          timeout_seconds: float | None,
                          cache_dir: Path | None = None) -> None:
        patch = build_config_patch(settings, self.data_dir,
                                   cache_dir=cache_dir)
        client = AmdlClient(self.base_url, timeout=timeout_seconds or 20)
        self._config_error = ""
        try:
            result, stripped = self._put_config_stripping_locked(client, patch)
            self._config_provisioned = True
        except AmdlError as e:
            # 配置下发失败不阻断服务启动；
            # 记录状态供 /api/apple/status 展示与排障。
            self._config_error = f"{e.code}: {e.message}"
            logger.warning("AMDL 运行配置下发未完成: %s", self._config_error)
            return
        except Exception as e:  # 防御：配置下发异常不得带崩启动
            self._config_error = str(e)
            logger.warning("AMDL 运行配置下发未完成: %s", e)
            return

        errors: list[str] = []
        blocked = [k for k in stripped if k in _CONCURRENCY_CONFIG_KEYS]
        if blocked:
            # 被 config.yaml / 环境变量锁定而剔除：单线程不生效，必须通过
            # _config_error（/api/apple/status 展示）暴露，不能静默。
            errors.append(
                "config_key_not_mutable: 单线程配置键被锁定未生效: " + ", ".join(blocked)
            )
            logger.warning("AMDL 单线程配置键被锁定: %s", blocked)

        pending = result.get("pending_restart") if isinstance(result, dict) else None
        pending_keys = [str(k) for k in pending] if isinstance(pending, list) else []
        if any(k in _CONCURRENCY_CONFIG_KEYS for k in pending_keys):
            # 仅当并发键在 pending_restart 中才重启：logging.* 等其它重启键
            # 不触发重启，避免无谓重启/中断在途 job。
            try:
                client.restart()
                self._wait_restart_applied(client)
            except Exception as e:
                errors.append(f"单线程配置重启未生效: {e}")
                logger.warning("AMDL 重启应用单线程配置失败: %s", e)

        if errors:
            self._config_error = "；".join(errors)

    def _wait_restart_applied(self, client: AmdlClient) -> None:
        """原地重启后等待单线程键生效：/config 可读且 pending_restart 不再含并发键。"""
        deadline = time.time() + float(self.timeout or 0)
        last = ""
        while time.time() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                raise RuntimeError(
                    f"AMDL 进程重启后退出（exit code={self.proc.returncode}）")
            try:
                cfg = client.get_config()
                pending = cfg.get("pending_restart") if isinstance(cfg, dict) else None
                pending_keys = [str(k) for k in pending] if isinstance(pending, list) else []
                if not any(k in _CONCURRENCY_CONFIG_KEYS for k in pending_keys):
                    return
                last = "pending_restart=" + ",".join(pending_keys)
            except AmdlError as e:
                last = f"{e.code}: {e.message}"
            except Exception as e:
                last = str(e)
            time.sleep(0.25)
        raise RuntimeError(f"等待单线程配置重启生效超时（{last or 'timeout'}）")

    @staticmethod
    def _put_config_stripping_locked(client: AmdlClient,
                                     patch: dict) -> tuple[dict, list[str]]:
        """PUT /config；若因锁定键 422，剔除 details.keys 后重试（最多 3 轮）。

        返回 (PUT 成功响应, 被剔除的完整键名列表)。
        """
        cur = dict(patch)
        stripped: list[str] = []
        for _ in range(4):
            try:
                return client.put_config(cur), stripped
            except AmdlError as e:
                if e.status != 422 or e.code != "config_key_not_mutable":
                    raise
                locked = []
                if isinstance(e.details, dict):
                    locked = e.details.get("keys") or []
                if not isinstance(locked, list) or not locked:
                    raise
                new_cur = {}
                removed: list[str] = []
                for sec, vals in cur.items():
                    if not isinstance(vals, dict):
                        new_cur[sec] = vals
                        continue
                    kept = {}
                    for k, v in vals.items():
                        full = f"{sec}.{k}"
                        if full in locked or k in locked:
                            removed.append(full)
                        else:
                            kept[k] = v
                    if kept:
                        new_cur[sec] = kept
                if not new_cur:
                    raise
                logger.warning("AMDL 配置键被锁定，剔除后重试: %s", locked)
                for k in removed:
                    if k not in stripped:
                        stripped.append(k)
                cur = new_cur
        raise AmdlError("config_key_not_mutable", 422, "配置键锁定，重试耗尽")


# ---------------- 模块级单例 ----------------
_bridge: AmdlBridge | None = None
_bridge_lock = threading.Lock()


def get_bridge(bin_dir: Path | str | None = None,
               data_dir: Path | str | None = None,
               auto_start: bool = True, port: int = 0) -> AmdlBridge:
    """获取全局唯一 bridge（不访问数据库，无需 app context）。"""
    global _bridge
    if _bridge is None:
        with _bridge_lock:
            if _bridge is None:
                base = _resolve_base_dir()
                app_data = os.environ.get("APP_DATA_DIR")
                if data_dir is None:
                    data_dir = (Path(app_data).expanduser().resolve() / "apple"
                                if app_data else base / "apple")
                if bin_dir is None:
                    bin_dir = base / "api"
                _bridge = AmdlBridge(bin_dir=bin_dir, data_dir=data_dir,
                                     port=port, auto_start=auto_start)
    return _bridge


def reset_bridge_for_tests() -> None:
    """仅测试用：清空模块级单例。"""
    global _bridge
    _bridge = None
