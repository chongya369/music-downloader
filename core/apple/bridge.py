"""AMDL（Apple Music 下载器）子进程管理（跨平台单例）。

拉起预编译二进制：
    amdl serve --listen 127.0.0.1:<port> --db <APP_DATA_DIR>/apple/amdl.db --no-console

启动后通过 PUT /api/v1/config 幂等下发 Deen 侧运行配置（缓存目录、
路径模板、禁止边车文件、禁止自主重试等，见方案 §5.5）。子进程生命周期由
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

logger = logging.getLogger(__name__)

_BINARIES = {"win32": "amdl.exe", "linux": "amdl"}

# 独立进程运行时的 AMDL meta 环境变量（含 AMDL_<SECTION>_<KEY> 键覆盖，
# 统一按前缀清理；否则会锁定键，使 PUT /config 返回 422 config_key_not_mutable）
_AMDL_ENV_PREFIX = "AMDL_"

_LIBRARY_PATH_FORMAT = "library/{AlbumId}/{SongNumber:02d} {SongName}"
_PLAYLIST_PATH_FORMAT = "playlists/{PlaylistName}/{SongNumber:02d} {SongName}"


def _resolve_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # core/apple/bridge.py → code 根目录
    return Path(__file__).resolve().parents[2]


def _resolve_output_dir(settings: dict, base_dir: Path | None = None) -> Path:
    raw = str(settings.get("output_dir") or "downloads").strip() or "downloads"
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = (base_dir or _resolve_base_dir()) / raw
    return p.resolve()


def resolve_cache_dir(settings: dict, base_dir: Path | None = None) -> Path:
    """解析缓存目录：apple_cache_dir 非空时用其值，否则 <output_dir>/.apple-cache。"""
    raw = str(settings.get("apple_cache_dir") or "").strip()
    if raw:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            p = (base_dir or _resolve_base_dir()) / raw
        return p.resolve()
    return (_resolve_output_dir(settings, base_dir) / ".apple-cache").resolve()


def build_config_patch(settings: dict, data_dir: Path,
                       base_dir: Path | None = None) -> dict:
    """按方案 §5.5 构造 PUT /api/v1/config 的配置补丁（只含要改的键）。"""
    data_dir = Path(data_dir)
    cache_dir = resolve_cache_dir(settings, base_dir)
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
                    self._provision_config(settings or {}, timeout_seconds)
                    return self.base_url
                except Exception as e:
                    self._kill_proc()
                    self.proc = None
                    self.port = None
                    self.base_url = None
                    last_exc = e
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

    def _wait_ready(self, timeout: float) -> None:
        deadline = time.time() + timeout
        url = f"{self.base_url}/api/v1/health"
        while time.time() < deadline:
            if self.proc.poll() is not None:
                tail = (f"（exit code={self.proc.returncode}，输出见 {self._log_path}）"
                        if self._log_path else "")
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
                          timeout_seconds: float | None) -> None:
        patch = build_config_patch(settings, self.data_dir)
        client = AmdlClient(self.base_url, timeout=timeout_seconds or 20)
        self._config_error = ""
        try:
            self._put_config_stripping_locked(client, patch)
            self._config_provisioned = True
        except AmdlError as e:
            # 配置下发失败不阻断服务启动（可能被外部 config.yaml/env 锁定）；
            # 记录状态供 /api/apple/status 展示与排障。
            self._config_error = f"{e.code}: {e.message}"
            logger.warning("AMDL 运行配置下发未完成: %s", self._config_error)
        except Exception as e:  # 防御：配置下发异常不得带崩启动
            self._config_error = str(e)
            logger.warning("AMDL 运行配置下发未完成: %s", e)

    @staticmethod
    def _put_config_stripping_locked(client: AmdlClient, patch: dict) -> dict:
        """PUT /config；若因锁定键 422，剔除 details.keys 后重试（最多 3 轮）。"""
        cur = dict(patch)
        for _ in range(4):
            try:
                return client.put_config(cur)
            except AmdlError as e:
                if e.status != 422 or e.code != "config_key_not_mutable":
                    raise
                locked = []
                if isinstance(e.details, dict):
                    locked = e.details.get("keys") or []
                if not isinstance(locked, list) or not locked:
                    raise
                new_cur = {}
                for sec, vals in cur.items():
                    if not isinstance(vals, dict):
                        new_cur[sec] = vals
                        continue
                    kept = {k: v for k, v in vals.items()
                            if f"{sec}.{k}" not in locked and k not in locked}
                    if kept:
                        new_cur[sec] = kept
                if not new_cur:
                    raise
                logger.warning("AMDL 配置键被锁定，剔除后重试: %s", locked)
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
