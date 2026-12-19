"""协作式放弃（cooperative abandon）工具

需求 4 的核心：把阻塞调用改成「可被放弃的等待」——**不杀死线程，只放弃等待**。

Python 无法安全终止线程，因此本模块的做法是：

1. 把阻塞调用放进 daemon 线程执行；
2. 主线程以 ≤0.2s 的分段等待轮询完成事件，每段之间调用 ``abort_check``；
3. 命中中止即抛 ``DownloadAborted``，同时在共享状态上置「已被放弃」标志；
4. daemon 线程拿到响应后检查该标志，**自行关闭响应对象**后退出，
   不做任何后续处理（不写盘、不回调）。

资源归属（方案 R4-4）：

- **daemon 线程泄漏**：线程为 ``daemon=True``，进程退出时不阻塞；单任务最多
  同时存在个位数个放弃线程（每档一次请求），不构成累积泄漏。
- **连接泄漏**：以「resp 是否已移交主线程」为界——未移交由 daemon 线程关闭；
  已移交由调用方的 ``finally`` 关闭，**两者不得重复关闭**。
- **错误归因**：放弃抛出 ``DownloadAborted``，它不继承 ``OSError`` /
  ``RequestException``，且调用方必须 ``except`` 在最前，避免被吞后进入重试。
"""

import logging
import threading
import time
from typing import Any, Callable

logger = logging.getLogger(__name__)

# 分段等待的单段上限（秒）。方案 R4-3 要求 ≤0.2s：
# 用户中止后 worker 必须在 1 秒内让出，0.2s 粒度留足余量。
ABORT_POLL_INTERVAL = 0.2


class _AbandonBox:
    """放弃标志容器：主线程置位，daemon 线程读取后自行收尾"""

    __slots__ = ("abandoned", "resp", "lock")

    def __init__(self) -> None:
        self.abandoned = False
        self.resp = None
        self.lock = threading.Lock()

    def mark_abandoned(self) -> None:
        with self.lock:
            self.abandoned = True
            resp = self.resp
            self.resp = None
        # 已拿到响应但主线程不再使用：由本线程（或置位方）关闭，避免连接泄漏
        _close_quietly(resp)

    def take(self):
        """主线程取走响应；返回 None 表示已被放弃（不得再使用）"""
        with self.lock:
            if self.abandoned:
                return None
            resp = self.resp
            self.resp = None
            return resp


def close_quietly(resp) -> None:
    """静默关闭响应/连接（任何异常都不外抛）"""
    if resp is None:
        return
    try:
        resp.close()
    except Exception:  # noqa: BLE001 - 关闭失败不影响控制流
        pass


# 兼容内部旧名（模块内既有调用点）
_close_quietly = close_quietly


def abortable_call(fn: Callable[[], Any], abort_check: Callable[[], bool] | None,
                   abort_exc: Callable[[], BaseException],
                   timeout: float | None = None) -> Any:
    """在 daemon 线程中执行 ``fn``，主线程可随时放弃等待

    Args:
        fn: 阻塞调用（如 ``requests.get(...)``）。返回值原样返回给主线程。
        abort_check: 中止检查回调；None 表示不可中断（退化为普通阻塞调用）。
        abort_exc: 命中中止时构造的异常工厂（``DownloadAborted`` 需 part_path，
            由调用方闭包提供）。
        timeout: 整体等待上限（秒）。None 表示只受 abort_check 控制。

    Returns:
        ``fn()`` 的返回值。

    Raises:
        abort_exc(): 命中中止。此时 ``fn`` 的返回结果被丢弃并由 daemon 线程
            自行关闭（若它是可关闭对象）。
        TimeoutError: 超过 ``timeout`` 仍未完成（且未命中中止）。
        BaseException: ``fn`` 抛出的异常原样透传。
    """
    if abort_check is None and timeout is None:
        return fn()

    box = _AbandonBox()
    done = threading.Event()
    result: dict = {}

    def run() -> None:
        try:
            resp = fn()
            with box.lock:
                if box.abandoned:
                    # 主线程已放弃：由本线程关闭响应后退出，不做任何后续处理
                    need_close = resp
                    resp = None
                else:
                    need_close = None
                    box.resp = resp
            _close_quietly(need_close)
            result["value"] = resp
        except BaseException as e:  # noqa: BLE001 - 任何异常都回传主流程
            result["err"] = e
        finally:
            done.set()

    th = threading.Thread(target=run, daemon=True, name="abortable-call")
    th.start()

    deadline = None if timeout is None else time.monotonic() + timeout
    while True:
        # 分段等待：每段 ≤ ABORT_POLL_INTERVAL，段间检查中止
        if done.wait(ABORT_POLL_INTERVAL):
            break
        if abort_check is not None and abort_check():
            box.mark_abandoned()
            raise abort_exc()
        if deadline is not None and time.monotonic() >= deadline:
            box.mark_abandoned()
            raise TimeoutError(f"可放弃调用超过 {timeout}s 未完成")

    # 完成但主线程已放弃（极窄窗口：wait 返回前后命中放弃）
    if "err" in result:
        raise result["err"]
    value = box.take()
    if value is None and abort_check is not None and abort_check():
        raise abort_exc()
    return value


def check_abort(abort_check: Callable[[], bool] | None,
                abort_exc: Callable[[], BaseException] | None = None) -> None:
    """命中中止则抛异常（provider 重试循环的 attempt 前后调用）

    ``abort_exc`` 缺省时使用 ``DownloadAborted``（延迟导入，避免循环依赖）。
    """
    if abort_check is None:
        return
    try:
        hit = abort_check()
    except Exception:      # 检查回调自身异常不得影响主流程
        return
    if not hit:
        return
    if abort_exc is None:
        from core.downloader import DownloadAborted
        raise DownloadAborted(None)
    raise abort_exc()


def request_abortable(method: Callable[..., Any], url: str,
                      abort_check: Callable[[], bool] | None = None,
                      abort_exc: Callable[[], BaseException] | None = None,
                      **kwargs) -> Any:
    """provider 单次 HTTP 请求的「可放弃包装」（方案 R4-3 窗口 2）

    在 daemon 线程中执行 ``method(url, **kwargs)``，主线程分段等待并在段间
    调用 ``abort_check``；命中即抛 ``DownloadAborted``，已发出的请求由
    daemon 线程在拿到响应后自行关闭（见 ``abortable_call``）。

    未提供 ``abort_check`` 时退化为直接调用，零行为变更。
    """
    if abort_check is None:
        return method(url, **kwargs)

    def _call():
        return method(url, **kwargs)

    return abortable_call(_call, abort_check,
                          abort_exc or (lambda: _default_abort()),
                          timeout=None)


def _default_abort() -> BaseException:
    from core.downloader import DownloadAborted
    return DownloadAborted(None)


def sleep_abortable(seconds: float, abort_check: Callable[[], bool] | None,
                    abort_exc: Callable[[], BaseException]) -> None:
    """可中断的 sleep（分段等待，命中中止立即抛异常）

    用于替代 provider 重试退避与元数据重试中的整段 ``time.sleep()``：
    整段 sleep 会让暂停最多多等数秒（方案 R4-3 窗口 2/3）。
    """
    if seconds <= 0:
        if abort_check is not None and abort_check():
            raise abort_exc()
        return
    end = time.monotonic() + seconds
    while True:
        remaining = end - time.monotonic()
        if remaining <= 0:
            return
        if abort_check is not None and abort_check():
            raise abort_exc()
        time.sleep(min(ABORT_POLL_INTERVAL, remaining))
