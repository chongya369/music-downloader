"""歌曲下载器模块

负责：
- 文件名清洗与生成
- 断点续传下载（HTTP Range）
- 失败重试
- 已存在文件跳过
- 协作式中断（用户暂停/删除任务）

注意：下载去重改由数据库（models.Song）处理，本模块只负责文件下载本身。

下载器协议（task_manager 与注入式替身共同依赖的显式契约）
----------------------------------------------------------
必需方法：
- ``download(url, sub_dir, filename, expected_size=None, progress_callback=None,
  abort_check=None, identity=None, file_policy="smart", target_quality="")``
  返回 ``DownloadOutcome`` 或 None（失败时末次原因见 ``last_error``）。
- ``target_path(sub_dir, filename) -> Path``：计算目标路径**并创建目录**
  （有副作用）。只需路径、不允许产生目录副作用时**必须**改用模块级纯函数
  ``compute_target_path(output_dir, sub_dir, filename)``。
可选属性：``output_dir`` / ``overwrite`` / ``last_error``。

调用方 ``TaskManager._call_download()`` 按 ``inspect.signature`` 探测实际签名
并过滤未声明的关键字参数，因此只实现旧签名的替身仍可工作；但新增参数若属
语义必需，必须同时升级替身。
"""

import logging
import re
import threading
import time
from pathlib import Path
from typing import Callable, NamedTuple

import requests

from core.abortable import ABORT_POLL_INTERVAL, close_quietly as _close_quietly

logger = logging.getLogger(__name__)

# 中止检查回调：返回 True 表示调用方要求立即中止本次下载
AbortCheck = Callable[[], bool]


class DownloadAborted(Exception):
    """用户主动中止下载（暂停 / 删除任务）

    刻意继承 Exception 而非 IOError/OSError：download() 内部对
    OSError / RequestException / 裸 Exception 都有"记日志 + 进重试"的
    处理分支，误继承会让中止被吞掉并最终返回 None（被上层判为下载失败）。

    part_path 指向当前未完成的 .part 临时文件：暂停时调用方保留它以便
    后续 Range 续传，删除任务时调用方负责清理。
    """

    def __init__(self, part_path: Path):
        super().__init__("下载已被用户中止")
        self.part_path = part_path


class DownloadOutcome(NamedTuple):
    """下载结果

    produced: True  = 本次调用真正写盘（传输完成后临时文件覆盖目标）
              False = 目标已存在同一首歌（或大小相符）提前返回，未做任何写入

    区分二者的原因：提前返回时 path 指向的是调用前就已存在于磁盘上的
    文件，并非本次任务的产物。调用方若要"删除任务时一并清理产物"，
    必须只在 produced=True 时删除，否则会误删用户既有文件。

    status: downloaded = 本次正常下载；adopted = 目标已存在同一首歌，跳过
            下载并沿用该文件（quality 为从文件探测到的音质档）
    """

    path: Path
    produced: bool
    status: str = "downloaded"
    quality: str = ""


class FileConflictError(OSError):
    """目标路径已有同名文件且判定为冲突（不同歌曲 / 无法确认归属 / 策略为停下）

    继承 OSError 便于调用方统一按本地文件问题处理；任务层会单独识别它并给出
    冲突说明，不切换账号重试。
    """


class SizeMismatchError(OSError):
    """文件实际大小小于预期（上游直链为截断/试听音源）

    继承 OSError：与原先 raise IOError 的行为完全一致——由 download()
    内部的 except OSError 分支记日志并进入重试，不会抛给调用方。
    expected / actual 供上层区分「大小不足」与其他失败。
    """

    def __init__(self, expected: int, actual: int):
        super().__init__(f"文件大小不匹配: 期望 {expected}, 实际 {actual}")
        self.expected = expected
        self.actual = actual


_INVALID_CHARS = re.compile(r'[\\/:*?"<>|\r\n\t]')
_CONTROL_CHARS = re.compile(r"[\x00-\x1f]")

# Windows 保留设备名（大小写不敏感）
_WINDOWS_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
    "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
}


def sanitize_filename(name: str, max_len: int = 80) -> str:
    """清洗文件名：去除非法字符、首尾空格、限制长度"""
    name = _INVALID_CHARS.sub("_", name)
    name = _CONTROL_CHARS.sub("", name)
    name = name.strip().strip(".")
    # 检查 Windows 保留名
    if name.upper() in _WINDOWS_RESERVED:
        name = "_" + name
    if len(name) > max_len:
        name = name[:max_len].rstrip()
    return name or "未知"


def _fit_path(path: Path, max_path_len: int = 240) -> Path:
    """如果路径超过 Windows MAX_PATH 限制（260），自动截断文件名

    Args:
        path: 目标路径
        max_path_len: 最大允许路径长度（默认 240，留 20 字符安全余量）

    Returns:
        调整后的路径（如无超长则原样返回）
    """
    full = str(path)
    if len(full) <= max_path_len:
        return path

    parent = path.parent
    name = path.name
    stem = path.stem
    suffix = path.suffix

    parent_len = len(str(parent)) + 1
    available = max_path_len - parent_len - len(suffix)

    if available <= 10:
        logger.warning("路径目录部分过长，无法截断文件名: %s", full)
        return path

    if len(stem) > available:
        original = stem
        stem = stem[:available].rstrip()
        truncated = parent / (stem + suffix)
        logger.info("路径过长，截断文件名: %s -> %s", name, truncated.name)
        return truncated

    # 目录部分已占满可用长度、文件名无需截断，但 full 仍超限（父目录本身过长）：
    # 无日志时下游 open() 抛的 OSError 无法归因到"路径过长"，故此处补告警
    logger.warning("路径仍超过 %d 字符上限且无法通过截断文件名解决: %s",
                   max_path_len, full)
    return path


def build_filename(artist: str, title: str, ext: str, album: str = "") -> str:
    """生成文件名：歌手 - 歌名.ext；专辑非空时为 歌手 - 歌名 [专辑].ext

    专辑参与命名：同歌手同名不同版本（录音室/Live/翻唱）仅靠「歌手 - 歌名」
    无法区分，会生成同名文件互相覆盖，或被"同名已存在跳过"误判为已下载
    """
    artist = sanitize_filename(artist) if artist else "未知歌手"
    title = sanitize_filename(title) if title else "未知歌曲"
    name = f"{artist} - {title}"
    if album and album.strip():
        name = f"{name} [{sanitize_filename(album)}]"
    return f"{name}.{(ext or 'mp3').lower()}"


def compute_target_path(output_dir, sub_dir: str | None, filename: str) -> Path:
    """计算目标文件路径（**纯函数**：只算不建目录，不触碰磁盘）。

    与 ``Downloader.target_path`` 走同一套分段清洗与长度截断规则，两处结果
    逐字节一致；区别仅在于本函数不创建任何目录。写入前的同名归属终检等
    只读场景必须用它，避免判定为冲突后留下空目录残渣。

    Args:
        output_dir: 下载根目录
        sub_dir: 子目录（支持模板渲染出的多级相对路径，按 / 拆段）
        filename: 目标文件名
    """
    base = Path(output_dir)
    if sub_dir:
        # 空段与 ./.. 丢弃后再逐段 sanitize；单级 sub_dir 行为与逐字节一致
        for raw_seg in str(sub_dir).split("/"):
            raw_text = raw_seg.strip()
            if not raw_text or raw_text in (".", ".."):
                continue
            seg = sanitize_filename(raw_seg)
            if not seg or seg in (".", ".."):
                continue
            base = base / seg
    # 路径长度保护：自动截断过长的文件名
    return _fit_path(base / filename)


class Downloader:
    """文件下载器，支持断点续传与重试"""

    def __init__(
        self,
        output_dir: str | Path,
        chunk_size: int = 64 * 1024,
        max_retries: int = 3,
        timeout: int = 30,
        overwrite: bool = False,
        max_total_seconds: int = 900,
        # 无数据静默上限（秒）。0.11.0 由 60 降为 5（方案 R4-3 窗口 5）：
        # iter_content 在无数据时会阻塞到该值，60s 意味着「上游静默」场景
        # worker 最长被卡 60s；降到 5s 后走既有重试路径（抛 requests.Timeout），
        # 卡住窗口缩短一个数量级。
        idle_timeout: int = 5,
    ):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.chunk_size = chunk_size
        self.max_retries = max_retries
        self.timeout = timeout
        self.overwrite = overwrite
        # 兜底保护：单首下载总时长上限 + 无数据空闲上限，防 CDN 慢速/静默拖死任务
        self.max_total_seconds = max_total_seconds
        self.idle_timeout = idle_timeout
        # download() 重试耗尽返回 None 时的末次异常；成功/提前返回/被中止时为 None。
        # 每次 download() 入口重置。实例按次新建（task_manager._get_downloader），
        # 单 worker 线程使用，无并发共享。
        self.last_error: Exception | None = None

    def _safe_get(self, url: str, headers: dict,
                  abort_check: AbortCheck | None = None) -> requests.Response:
        """带 DNS 挂起保护 + 可放弃等待的 GET 请求

        requests 的 timeout 只覆盖 TCP 连接与读取，不覆盖 DNS 解析
        （socket.getaddrinfo 会无限阻塞）。这里把请求放入 daemon 线程，
        外层**分段等待**（每段 ≤0.2s，方案 R4-3 窗口 4）：

        - 超时（timeout + 10s）：视为 DNS/连接挂起并抛 requests.Timeout；
        - 命中 abort_check：立即抛 DownloadAborted，**不等阻塞调用自然返回**
          （这是需求 4 的核心：卡住的任务必须能立刻让出 worker）。

        放弃后的资源归属（R4-4）：
        - daemon 线程不可强杀，会跑完当前请求后退出；
        - 该线程内持「已被放弃」标志，拿到响应后**自行 resp.close()** 后退出，
          不做任何后续处理（本方法只建连接、不写盘，故放弃安全）；
        - 响应若已移交主线程，则由调用方的 ``finally: resp.close()`` 负责关闭，
          两者以「是否移交」为界，不重复关闭。
        """
        state = {"abandoned": False, "resp": None}
        lock = threading.Lock()
        done = threading.Event()

        def run() -> None:
            resp = None
            try:
                resp = requests.get(url, headers=headers, stream=True, timeout=self.timeout)
                with lock:
                    if state["abandoned"]:
                        # 主线程已放弃：由本线程关闭响应后退出，不做任何后续处理
                        _close_quietly(resp)
                        resp = None
                    else:
                        state["resp"] = resp
            except Exception as e:  # 任何异常都回传主流程处理
                state["err"] = e
            finally:
                done.set()

        t = threading.Thread(target=run, daemon=True, name="safe-get")
        t.start()

        limit = self.timeout + 10
        deadline = time.monotonic() + limit
        while True:
            # 分段等待：每段 ≤0.2s，段间检查中止（放弃点落在「写盘之前」，
            # 本方法只建连接不写盘，故此处放弃不会产生 .part 写入竞态）
            if done.wait(ABORT_POLL_INTERVAL):
                break
            if abort_check is not None and abort_check():
                with lock:
                    state["abandoned"] = True
                    resp = state["resp"]
                    state["resp"] = None
                _close_quietly(resp)      # 已移交则收回并关闭，避免连接泄漏
                raise DownloadAborted(None)   # part_path 由调用方补齐
            if time.monotonic() >= deadline:
                with lock:
                    state["abandoned"] = True
                    resp = state["resp"]
                    state["resp"] = None
                _close_quietly(resp)
                raise requests.Timeout(
                    f"请求超时（>{limit}s，可能 DNS 解析挂起）: {url}")

        if "err" in state:
            raise state["err"]
        with lock:
            resp = state["resp"]
            state["resp"] = None
        if resp is None:
            # 已放弃（极窄窗口：wait 返回前后命中放弃）
            raise DownloadAborted(None)
        return resp

    def target_path(self, sub_dir: str | None, filename: str) -> Path:
        """计算目标路径并确保目录存在（compute_target_path 的薄封装）。

        目录创建只发生在这里；只读场景（写入前终检等）请用模块级纯函数
        ``compute_target_path``，避免留下空目录残渣。
        """
        path = compute_target_path(self.output_dir, sub_dir, filename)
        if sub_dir:
            # 仅在带子目录时建目录：与原实现一致（无 sub_dir 时不触碰
            # output_dir，它已在 __init__ 中创建）
            path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def download(
        self,
        url: str,
        sub_dir: str | None,
        filename: str,
        expected_size: int | None = None,
        progress_callback=None,
        abort_check: AbortCheck | None = None,
        identity: dict | None = None,
        file_policy: str = "smart",
        target_quality: str = "",
        require_quality: bool = False,
    ) -> DownloadOutcome | None:
        """下载文件到指定子目录，支持断点续传

        Args:
            url: 音频文件直链
            sub_dir: 子目录（歌单名），None 表示根目录
            filename: 目标文件名
            expected_size: 预期文件大小（字节），用于校验
            progress_callback: 可选的进度回调 callback(downloaded_bytes, total_bytes)
            abort_check: 可选的中止检查回调，返回 True 时立即抛出
                DownloadAborted 并保留 .part（供断点续传）；默认 None = 不可中断

        Returns:
            DownloadOutcome（path 为下载完成的文件路径，produced 表示是否本次写盘）；
            失败返回 None（末次原因见 self.last_error）

        Raises:
            DownloadAborted: abort_check 返回 True。此为正常控制流，
                不是错误，调用方不得计入重试与失败统计。
        """
        self.last_error = None
        try:
            target = self.target_path(sub_dir, filename)

            # existing_file_policy 为唯一权威：旧开关 overwrite_existing 不再
            # 外层短路（否则 stop / smart 会被静默旁路成"直接覆盖"）。它只在
            # 调用方未提供曲目身份（无 identity）时保留旧行为。
            if target.exists():
                action = "legacy"
                check = None
                if identity is not None:
                    from core.audio_identity import classify_existing
                    check = classify_existing(
                        target,
                        title=str(identity.get("title") or ""),
                        artists=str(identity.get("artists") or ""),
                        target_quality=target_quality,
                        policy=file_policy or "smart",
                        expected_size=expected_size,
                        album=str(identity.get("album") or ""),
                        require_quality=require_quality,
                    )
                    action = check["action"]
                elif self.overwrite:
                    # 无身份信息 + 旧开关要求覆盖：沿用旧行为直接重下
                    action = "legacy_overwrite"
                if action == "adopt":
                    logger.info("目标已存在同一首歌，跳过下载并沿用: %s（%s）",
                                target.relative_to(self.output_dir), check["reason"])
                    # produced=False：文件早于本次任务存在；quality 供上层登记实际音质
                    return DownloadOutcome(target, False, "adopted",
                                           str(check.get("quality") or ""))
                if action == "conflict":
                    msg = str(check.get("reason") or "同名文件冲突")
                    logger.warning("同名文件冲突，未下载: %s（%s）",
                                   target.relative_to(self.output_dir), msg)
                    self.last_error = FileConflictError(msg)
                    return None
                if action == "overwrite":
                    logger.info("覆盖已有同名文件重新下载: %s（%s）",
                                target.relative_to(self.output_dir), check["reason"])
                    # 不返回，继续走下载流程，完成后由 tmp.replace(target) 覆盖
                elif action == "legacy":
                    # 无曲目身份信息（非任务调用方）：保持旧行为——大小相符
                    # 视为已存在跳过，大小不符才重新下载
                    # （action == "legacy_overwrite" 不匹配任何分支：直接重下）
                    if expected_size and abs(target.stat().st_size - expected_size) > 1024:
                        logger.warning("文件已存在但大小不符，重新下载: %s", target.name)
                    else:
                        logger.info("跳过已存在: %s", target.relative_to(self.output_dir))
                        return DownloadOutcome(target, False)

            # 检查路径长度，防止临时文件路径溢出
            tmp = target.with_suffix(target.suffix + ".part")
            if len(str(tmp)) > 260:
                logger.warning("临时文件路径过长(%d字符)，尝试截断: %s", len(str(tmp)), tmp)
                tmp = _fit_path(tmp, max_path_len=250)

            resume_pos = tmp.stat().st_size if tmp.exists() else 0
        except OSError as e:
            logger.error(
                "下载 %s 预处理阶段失败 [Errno %d]: %s (路径: %s)",
                filename, e.errno or 0, e, filename,
            )
            self.last_error = e
            return None

        def _aborted() -> bool:
            """是否已被要求中止（abort_check 为空时恒为 False）"""
            return abort_check is not None and abort_check()

        for attempt in range(1, self.max_retries + 1):
            try:
                # 中止检查点①：重试循环入口。用户已放弃的任务不应再发起请求
                if _aborted():
                    raise DownloadAborted(tmp)

                headers = {}
                if resume_pos > 0:
                    headers["Range"] = f"bytes={resume_pos}-"

                # 中止检查点②：发起连接前（_safe_get 最长阻塞 timeout+10s，
                # 期间对外部信号无感知，故在其之前抢一次判断）
                if _aborted():
                    raise DownloadAborted(tmp)

                resp = self._safe_get(url, headers, abort_check=abort_check)
                if resp.status_code == 416:
                    # 416 表示 Range 越界（文件已完成或范围无效），需先关闭原连接，
                    # 再无 Range 重试，避免在此处重新赋值 resp 导致连接泄漏
                    resp.close()
                    resume_pos = 0
                    headers.pop("Range", None)
                    resp = self._safe_get(url, headers, abort_check=abort_check)

                try:
                    resp.raise_for_status()

                    total = int(resp.headers.get("Content-Length", 0))
                    if resume_pos > 0 and resp.status_code == 206:
                        total += resume_pos
                    mode = "ab" if resume_pos > 0 and resp.status_code == 206 else "wb"
                    if mode == "wb":
                        resume_pos = 0

                    downloaded = resume_pos
                    start_ts = time.monotonic()
                    last_activity = start_ts
                    with open(str(tmp), mode) as f:
                        for chunk in resp.iter_content(self.chunk_size):
                            # 中止检查点③：主中断点。64KB 分块粒度，
                            # 暂停/删除的响应延迟通常在 100ms 内
                            if _aborted():
                                raise DownloadAborted(tmp)
                            if chunk:
                                f.write(chunk)
                                downloaded += len(chunk)
                                if progress_callback:
                                    progress_callback(downloaded, total or None)
                            now = time.monotonic()
                            if chunk:
                                last_activity = now
                            # 兜底保护：无进度空闲 / 总时长超限立即中断本次尝试（走重试）
                            elif now - last_activity > self.idle_timeout:
                                raise requests.Timeout(
                                    f"下载空闲超过 {self.idle_timeout}s，中断本次尝试"
                                )
                            if now - start_ts > self.max_total_seconds:
                                raise requests.Timeout(
                                    f"下载总时长超过 {self.max_total_seconds}s，中断本次尝试"
                                )
                finally:
                    resp.close()

                actual = tmp.stat().st_size
                if expected_size and actual < expected_size - 1024:
                    raise SizeMismatchError(expected_size, actual)
                # 上限校验（#29）：actual 显著大于 expected（>1MB 容差，容忍
                # chunked/头部差异）说明上游返回了脏数据/劫持响应，拒绝落盘
                if expected_size and actual > expected_size + 1024 * 1024:
                    raise IOError(f"文件大小超出预期: 期望 {expected_size}, 实际 {actual}")

                tmp.replace(target)
                logger.info("下载完成: %s", target.relative_to(self.output_dir))
                # produced=True：本次调用真正完成了写盘
                return DownloadOutcome(target, True)

            except DownloadAborted:
                # 必须置于最前：否则会被下面的 except Exception 捕获 →
                # 记日志 → 进入重试 → 最终 return None，用户的中止被当失败
                raise
            except OSError as e:
                logger.error(
                    "下载 %s 第 %d/%d 次失败 [Errno %d]: %s (路径: %s)",
                    filename, attempt, self.max_retries, e.errno or 0, e, target,
                )
                self.last_error = e
            except (requests.RequestException, IOError) as e:
                logger.warning(
                    "下载 %s 第 %d/%d 次失败: %s",
                    filename, attempt, self.max_retries, e,
                )
                self.last_error = e
            except Exception as e:
                logger.error(
                    "下载 %s 第 %d/%d 次失败 [未知异常]: %s (路径: %s)",
                    filename, attempt, self.max_retries, e, target,
                )
                self.last_error = e
            if tmp.exists():
                resume_pos = tmp.stat().st_size
                # 脏 .part 清理（#29）：残留明显超出预期大小（>1MB 容差）时
                # 丢弃续传从零重下，避免在劫持/错误响应的残留文件上继续追加
                if expected_size and resume_pos > expected_size + 1024 * 1024:
                    logger.warning("残留 .part 超出预期大小(%d > %d)，丢弃重下: %s",
                                   resume_pos, expected_size, tmp)
                    tmp.unlink(missing_ok=True)
                    resume_pos = 0
            if attempt < self.max_retries:
                # 中止检查点④：退避等待分段进行。整段 sleep(1.5*attempt) 会让
                # 暂停最多多等 4.5s（max_retries=3 时的最坏情况）
                backoff_end = time.monotonic() + 1.5 * attempt
                while time.monotonic() < backoff_end:
                    if _aborted():
                        raise DownloadAborted(tmp)
                    time.sleep(min(0.2, max(0.0, backoff_end - time.monotonic())))

        logger.error("下载失败，已达最大重试次数: %s", filename)
        if tmp.exists():
            tmp.unlink(missing_ok=True)
        return None
