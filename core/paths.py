# -*- coding: utf-8 -*-
"""统一目录解析器（纯函数、无数据库依赖）。

所有需要解析下载目录的位置（三平台下载、Apple 缓存推导/搬运、删除安全
边界、.part 兜底清理、设置接口展示）统一调用本模块，规则：

- 空 / 全空白：使用默认 ``<base_dir>/downloads``（``reason="empty"``，
  不算回退；``configured`` 与 ``path`` 相同）；
- 相对路径按 ``base_dir`` 拼接（与既有行为一致）；
- 配置目录 ``is_dir()`` 为真：采用（``fallback=False``、``reason=""``）；
- 配置路径不存在：回退默认下载目录（``reason="missing"``），不创建配置目录；
- 配置路径存在但非目录：回退默认下载目录（``reason="not_dir"``）；
- 默认下载目录不存在：按 ``create_default`` 创建（``parents=True``），
  失败抛 ``RuntimeError``（中文原因），不静默。

回退 WARNING 按 ``reason`` 做进程级去重：同一回退状态只记一次，状态变化
（恢复可用或配置路径改变）后再记。

注意：F-string ``{}`` 内禁止反斜杠/同引号/换行注释（兼容 Python 3.11）。
"""

import logging
import os
import threading
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

DEFAULT_DOWNLOAD_DIR_NAME = "downloads"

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


def resolve_output_dir(raw: str | None, base_dir: Path | str, *,
                       create_default: bool = True) -> OutputDir:
    """解析下载目录，配置目录不可用时回退默认 ``<base_dir>/downloads``。

    Args:
        raw: 配置值（可为 None / 空串 / 相对路径 / 绝对路径 / 含 ``~``）
        base_dir: 相对路径基准目录（冻结态 = exe 所在目录；源码态 = code 根）
        create_default: 有效目录为默认目录且不存在时是否创建；只读场景传
            False（不得产生建目录副作用）

    Raises:
        RuntimeError: 默认目录创建失败（仅 create_default=True 时）
    """
    base = Path(base_dir)
    default = (base / DEFAULT_DOWNLOAD_DIR_NAME).resolve()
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
