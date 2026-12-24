# -*- coding: utf-8 -*-
"""统一目录解析器（纯函数、无数据库依赖）。

所有需要解析下载目录的位置（三平台下载、Apple 缓存推导/搬运、删除安全
边界、.part 兜底清理、设置接口展示）统一调用本模块，规则：

- 默认下载目录由 ``default_output_dir()`` 推导：网关模式（同时存在
  ``FNNAS_GATEWAY_SOCKET`` 与 ``APP_DATA_DIR``）为 ``APP_DATA_DIR/downloads``
  （数据卷，可写），其余为 ``<base_dir>/downloads``；
- 空 / 全空白：使用默认下载目录（``reason="empty"``，不算回退；
  ``configured`` 与 ``path`` 相同）；
- 相对路径按 ``base_dir`` 拼接（与既有行为一致）；
- 配置目录 ``is_dir()`` 为真：采用（``fallback=False``、``reason=""``）；
- 配置路径不存在：回退默认下载目录（``reason="missing"``），不创建配置目录；
- 配置路径存在但非目录：回退默认下载目录（``reason="not_dir"``）；
- 默认下载目录不存在：按 ``create_default`` 创建（``parents=True``），
  失败抛 ``RuntimeError``（中文原因），不静默。

回退 WARNING 按 ``reason`` 做进程级去重：同一回退状态只记一次，状态变化
（恢复可用或配置路径改变）后再记。判定回退后的挂载延迟复核必须直接判断
``out.configured.is_dir()``，不得重跑本解析器（避免扰动告警去重状态）。

可写探针 ``probe_writable()`` 与 ``routes/api.py::_check_output_dir_writable``
语义须保持一致（两处为独立实现，见函数 docstring）。

注意：F-string ``{}`` 内禁止反斜杠/同引号/换行注释（兼容 Python 3.11）。
"""

import logging
import os
import sys
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_DOWNLOAD_DIR_NAME = "downloads"


def default_output_dir(base_dir: Path | str, environ: dict | None = None) -> Path:
    """默认下载目录：网关模式（FNNAS_GATEWAY_SOCKET **且** APP_DATA_DIR）用
    APP_DATA_DIR/downloads（数据卷，可写）；其余沿用 <base_dir>/downloads。"""
    env = os.environ if environ is None else environ
    if env.get("FNNAS_GATEWAY_SOCKET") and env.get("APP_DATA_DIR"):
        return (Path(env["APP_DATA_DIR"]).expanduser().resolve()
                / DEFAULT_DOWNLOAD_DIR_NAME)
    return (Path(base_dir) / DEFAULT_DOWNLOAD_DIR_NAME).resolve()


def runtime_root() -> Path:
    """相对 output_dir 的基准目录：冻结态 = exe 所在目录；源码态 = code 根。

    本次仅 4 处直读点（library / history_organize / import_manager / task_manager
    的 _cleanup_replaced_old_file）改用本函数；app.py:19-24、task_manager.py:80-85、
    routes/api.py:1215-1220、core/apple/bridge.py:50-54 仍各自推导基准，本次未改
    （缩小改动面）；新增调用点应优先用本函数，避免再次分叉。
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


_warn_lock = threading.Lock()
_last_warn: tuple[str, str] | None = None


@dataclass(frozen=True)
class OutputDir:
    """下载目录解析结果。

    path: 生效目录（绝对路径）
    configured: 配置原值解析结果（绝对路径；空值时为默认目录）
    fallback: 是否因配置目录不可用（缺失/非目录）回退到默认目录
    reason: ""（采用配置）| "empty"（空配置用默认）| "missing" | "not_dir"
    """

    path: Path
    configured: Path
    fallback: bool
    reason: str


def _emit_fallback_warning(reason: str, configured: Path, effective: Path) -> None:
    global _last_warn
    key = (reason, str(configured))
    with _warn_lock:
        if _last_warn == key:
            return
        _last_warn = key
    label = "不是目录" if reason == "not_dir" else "不存在"
    logger.warning(
        "配置的下载目录%s（%s），已回退默认下载目录 %s",
        label, configured, effective,
    )


def _clear_warning_state() -> None:
    global _last_warn
    with _warn_lock:
        _last_warn = None


def _ensure_default_dir(path: Path, create_default: bool) -> None:
    if not create_default:
        return
    if path.is_dir():
        return
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise RuntimeError(f"无法创建默认下载目录 {path}: {e}") from e
    if not path.is_dir():
        raise RuntimeError(f"默认下载目录不可用（不是目录）: {path}")


def probe_writable(path: Path) -> str:
    """可写探针：mkdir(parents=True, exist_ok=True) → 临时文件写入 + 读回 → finally 清理。

    返回空串=可写；否则返回中文原因（区分「无法创建目录」与「目录存在但不可写」）。
    语义与 routes/api.py::_check_output_dir_writable（api.py:1248-1280）一致：
    不依赖 os.access、清理失败不作为判定依据；两处为独立实现，语义须长期保持一致
    （docstring 互标 + 一致性用例，见方案 §7 S15）。
    """
    p = Path(path)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except (OSError, ValueError) as e:
        return f"无法创建目录: {e}"
    try:
        if not p.is_dir():
            return "无法创建目录: 目标不是目录"
    except (OSError, ValueError) as e:
        return f"无法创建目录: {e}"
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".deen_rw_", dir=str(p))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("ok")
        with open(tmp, "r", encoding="utf-8") as f:
            if f.read() != "ok":
                return "目录存在但不可写: 探针文件读回不一致"
    except (OSError, ValueError) as e:
        return f"目录存在但不可写: {e}"
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError as e:
                logger.warning("下载目录探针文件清理失败: %s (%s)", tmp, e)
    return ""


def resolve_output_dir(raw: str | None, base_dir: Path | str, *,
                       create_default: bool = True,
                       default_dir: Path | str | None = None,
                       environ: dict | None = None) -> OutputDir:
    """解析下载目录，配置目录不可用时回退默认目录（推导见 ``default_output_dir``）。

    Args:
        raw: 配置值（可为 None / 空串 / 相对路径 / 绝对路径 / 含 ``~``）
        base_dir: 相对路径基准目录（冻结态 = exe 所在目录；源码态 = code 根）
        create_default: 有效目录为默认目录且不存在时是否创建；只读场景传
            False（不得产生建目录副作用）
        default_dir: 显式指定默认目录（覆盖 ``default_output_dir`` 推导，统一
            ``resolve()`` 归一）；供启动自愈等场景注入写库目标
        environ: 环境变量映射（默认 ``os.environ``，仅用于默认目录推导；
            测试可注入 ``{}`` 隔离宿主网关环境）

    回退复核约定：判定回退后的挂载延迟复核必须直接判断
    ``out.configured.is_dir()``，不得重跑本解析器（避免扰动进程级告警去重）。

    Raises:
        RuntimeError: 默认目录创建失败（仅 create_default=True 时）
    """
    base = Path(base_dir)
    if default_dir is not None:
        default = Path(default_dir).resolve()
    else:
        default = default_output_dir(base, environ)
    text = str(raw or "").strip()
    if not text:
        _clear_warning_state()
        _ensure_default_dir(default, create_default)
        return OutputDir(default, default, False, "empty")

    p = Path(text).expanduser()
    if not p.is_absolute():
        p = base / p
    configured = p.resolve()
    if configured.is_dir():
        _clear_warning_state()
        return OutputDir(configured, configured, False, "")

    reason = "missing" if not configured.exists() else "not_dir"
    _emit_fallback_warning(reason, configured, default)
    _ensure_default_dir(default, create_default)
    return OutputDir(default, configured, True, reason)


def is_library_path(path, base) -> bool:
    """路径是否属于「库内可用文件」：位于 base 之内，且**不在回收站子树内**。

    回收站（``<base>/_recycle``）是用户「隔离待审」的文件。历史整理、音频库
    音质体检、导入批次删除等批量操作必须跳过它，否则会把隔离文件按当前模板
    搬回库目录或直接删除，静默撤销用户意图。history_organize / library /
    import_manager 共用本判定，避免三处口径分叉。

    Args:
        path: 待判定路径
        base: 下载根目录

    Returns:
        True = 在下载目录内且不属于回收站；判定异常（跨盘/非法路径）返回 False。
    """
    from core.audio_library import RECYCLE_DIRNAME   # 延迟导入，避免模块级循环依赖
    try:
        p = os.path.normcase(os.path.abspath(str(path)))
        b = os.path.normcase(os.path.abspath(str(base)))
        if os.path.commonpath([p, b]) != b:
            return False
        rec = os.path.join(b, os.path.normcase(RECYCLE_DIRNAME))
        return os.path.commonpath([p, rec]) != rec
    except (ValueError, OSError):
        return False
