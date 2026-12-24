# -*- coding: utf-8 -*-
"""启动时自动写回下载目录（迁移设备后下载目录自愈）。

背景：``core.paths.resolve_output_dir`` 是纯函数，配置目录缺失/非目录时只在
内存中回退默认目录、不写库；迁移设备后库内旧绝对路径一直保留，每次启动都
重新回退，设置页永远显示旧值；fnOS 网关模式下默认目录还会落到安装目录。

本模块在启动时（``init_db`` 之后、业务线程之前）做一次性自愈：

1. 配置目录可用 → 不写库；
2. 网关模式且仍为默认 raw → 写回网关数据卷默认目录（保留 0.11.2 首启语义）；
3. 非默认 raw 且配置目录缺失/非目录 → 复核（直判 ``out.configured.is_dir()``，
   默认 3s × 3 次，可用环境变量覆盖）→ 探针可写 → 同一写事务内留档
   ``output_dir_previous`` 并写回 ``output_dir``；
4. 任一步失败只记 ERROR、不写库、不抛异常（不阻断启动）。

只 import ``models`` / ``core.paths``，不 import ``webapp.app``，便于单测直接
调用（单测需先 ``models.init_db(None, tmp)`` 或 ``models.set_db_path``）。
注意：F-string ``{}`` 内禁止反斜杠/同引号/换行注释（兼容 Python 3.11）。
"""

import logging
import os
import sqlite3
import time
from pathlib import Path

from core.paths import (
    DEFAULT_DOWNLOAD_DIR_NAME,
    default_output_dir,
    probe_writable,
    resolve_output_dir,
)
from models import Setting, db_conn

logger = logging.getLogger(__name__)

_DEFAULT_RETRY_DELAY_S = 3.0
_DEFAULT_RETRY_TIMES = 3
_ENV_RETRY_DELAY = "DEEN_OUTPUT_DIR_SYNC_RETRY_DELAY"
_ENV_RETRY_TIMES = "DEEN_OUTPUT_DIR_SYNC_RETRY_TIMES"


def _result(changed: bool, old: str, new: str, reason: str,
            fallback: bool, error: str | None) -> dict:
    """统一返回结构（error 无错为 None；new=本次结束后的库值）。"""
    return {
        "changed": bool(changed),
        "old": old,
        "new": new,
        "reason": reason,
        "fallback": bool(fallback),
        "error": error,
    }


def _same_path(a, b) -> bool:
    return (os.path.normcase(os.path.abspath(str(a)))
            == os.path.normcase(os.path.abspath(str(b))))


def _is_gateway(env: dict) -> bool:
    return bool(env.get("FNNAS_GATEWAY_SOCKET") and env.get("APP_DATA_DIR"))


def _retry_params(env: dict, retry_delay_s, retry_times) -> tuple[float, int]:
    """复核窗口参数：显式入参优先，否则读环境变量，缺省 3.0s × 3 次。"""
    delay = retry_delay_s
    if delay is None:
        raw_delay = env.get(_ENV_RETRY_DELAY)
        try:
            delay = (float(raw_delay) if raw_delay not in (None, "")
                     else _DEFAULT_RETRY_DELAY_S)
        except (TypeError, ValueError):
            delay = _DEFAULT_RETRY_DELAY_S
    try:
        delay = float(delay)
    except (TypeError, ValueError):
        delay = _DEFAULT_RETRY_DELAY_S
    if delay < 0:
        delay = 0.0

    times = retry_times
    if times is None:
        raw_times = env.get(_ENV_RETRY_TIMES)
        try:
            times = (int(raw_times) if raw_times not in (None, "")
                     else _DEFAULT_RETRY_TIMES)
        except (TypeError, ValueError):
            times = _DEFAULT_RETRY_TIMES
    try:
        times = int(times)
    except (TypeError, ValueError):
        times = _DEFAULT_RETRY_TIMES
    if times < 0:
        times = 0
    return delay, times


def sync_startup_output_dir(*, base_dir, retry_delay_s=None, retry_times=None,
                            environ=None) -> dict:
    """启动时自愈 output_dir（规则见模块 docstring 与方案 §3.2）。

    返回 ``{"changed", "old", "new", "reason", "fallback", "error"}``：
    - ``error``：无错为 None；否则为失败原因字符串；
    - ``new``：本次结束后的库值（未写库时等于 ``old``）；
    - ``reason``：""（配置目录可用）/ "default_raw" / "already_target" /
      "recheck_hit" / out.reason（"missing" / "not_dir"）/ "probe_failed" /
      "error"。

    任何异常均在本函数内捕获并转为 ``error``，不向调用方抛出。
    """
    try:
        return _sync_impl(base_dir=base_dir, retry_delay_s=retry_delay_s,
                          retry_times=retry_times, environ=environ)
    except Exception as e:   # 最后兜底：任何异常都不得阻断启动
        logger.error("下载目录自愈异常（原值保留）：%s", e)
        return _result(False, "", "", "error", False, f"启动自愈异常: {e}")


def _sync_impl(*, base_dir, retry_delay_s, retry_times, environ) -> dict:
    env = os.environ if environ is None else environ

    # 1) 读当前值
    try:
        raw = Setting.get("output_dir", "downloads")
    except sqlite3.Error as e:
        logger.error("读取 output_dir 失败，未执行启动自愈：%s", e)
        return _result(False, "", "", "error", False, f"读取配置失败: {e}")
    except Exception as e:
        logger.error("读取 output_dir 异常，未执行启动自愈：%s", e)
        return _result(False, "", "", "error", False, f"读取配置失败: {e}")
    old = str(raw or "")
    raw_norm = old.strip()

    # 2) 默认目标（网关=数据卷 downloads，其余=<base>/downloads）
    try:
        target = default_output_dir(base_dir, environ)
    except (OSError, ValueError) as e:
        logger.error("默认下载目录不可创建，未写回 output_dir（原值保留）：%s", e)
        return _result(False, old, old, "error", False, str(e))

    # 3) 短路：raw 归一后已是 target（旧首启段先写库但目录未建的场景）
    if raw_norm:
        try:
            cand = Path(raw_norm).expanduser()
            if cand.is_absolute() and _same_path(cand, target):
                return _result(False, old, old, "already_target", False, None)
        except (OSError, ValueError):
            pass

    # 4) 解析有效目录（写库目标一律 target，禁用 out.path）
    try:
        out = resolve_output_dir(raw, base_dir, create_default=True,
                                 default_dir=target, environ=environ)
    except (RuntimeError, OSError, ValueError) as e:
        logger.error("默认下载目录不可创建，未写回 output_dir（原值保留）：%s", e)
        return _result(False, old, old, "error", False, str(e))

    # 5) 是否为默认 raw（与解析器同源 + 平台归一，不依赖 CWD）
    try:
        cand_raw = Path(raw_norm).expanduser()
        if not cand_raw.is_absolute():
            cand_raw = Path(base_dir) / cand_raw
        default_cand = Path(base_dir) / DEFAULT_DOWNLOAD_DIR_NAME
        is_default_raw = (raw_norm == "") or (
            not Path(raw_norm).is_absolute()
            and _same_path(cand_raw, default_cand)
        )
    except (OSError, ValueError):
        is_default_raw = False

    gateway = _is_gateway(env)

    # 6) 写库判定
    if is_default_raw:
        if not gateway:
            return _result(False, old, old, "default_raw", False, None)
        reason = "default_raw"
        fallback_flag = False
    elif not out.fallback:
        return _result(False, old, old, "", False, None)
    else:
        # 7) 复核：直判 out.configured.is_dir()，不重跑解析器
        delay, times = _retry_params(env, retry_delay_s, retry_times)
        try:
            hit = out.configured.is_dir()
        except (OSError, ValueError):
            hit = False
        if hit:
            return _result(False, old, old, "recheck_hit", True, None)
        for _ in range(times):
            if delay > 0:
                time.sleep(delay)
            try:
                if out.configured.is_dir():
                    return _result(False, old, old, "recheck_hit", True, None)
            except (OSError, ValueError):
                continue
        reason = out.reason
        fallback_flag = True

    # 8) 写库前探针（自带 mkdir，早退分支不会创建 target）
    msg = probe_writable(target)
    if msg:
        logger.error("默认下载目录不可写，未写回 output_dir（原值保留）：%s", msg)
        return _result(False, old, old, "probe_failed", fallback_flag, msg)

    # 9) 留档 + 写库同一事务（conn 复用；不得调用不传 conn 的 Setting.set）
    try:
        with db_conn(write=True) as conn:
            Setting.set("output_dir_previous", old, conn=conn)
            Setting.set("output_dir", str(target), conn=conn)
    except sqlite3.Error as e:
        logger.error("写回 output_dir 失败（原值保留，事务已回滚）：%s", e)
        return _result(False, old, old, "error", fallback_flag, str(e))
    except Exception as e:
        logger.error("写回 output_dir 异常（原值保留，事务已回滚）：%s", e)
        return _result(False, old, old, "error", fallback_flag, str(e))

    # 10) 成功日志（打印留档值便于自助恢复）
    logger.warning(
        "下载目录自愈：原配置 %r 不可用，已回退并写回 %s；原值已留档 output_dir_previous=%r",
        old, target, old)
    return _result(True, old, str(target), reason, fallback_flag, None)
