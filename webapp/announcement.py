"""弹窗公告：远程 Markdown 抓取、解析与展示判定（0.9.1）

设计要点（详见 md文档/方案-弹窗公告-2026-12-14.md）：
- 源：https://anncmnt.jyzone.cn/deen-music-dl.md（**开发者写死**，不可配置；
  自 2026-12-15 起忽略数据库中的 announcement_url / announcement_enabled）
- 节奏：进程启动 20s 后首抓，之后**固定每 12 小时一次**（常量，不做配置项）；
        手动刷新（弹窗【获取最新公告】或管理脚本）另有全局 60s 冷却
        （MANUAL_REFRESH_INTERVAL_SECONDS），与自动节奏互不干扰
- 解析：按 `## YYYY.MM.DD` 分节，一节一期，**只取日期最新的一期**；
        文档中没有任何合法日期节 → 整篇丢弃（fail closed）；该期标题行按原文
        保留为 markdown 首行（二级标题显示在正文开头，不再作为标题栏日期徽标）
- 缓存：APP_DATA_DIR/announcement_cache.json，**只存原文**；解析在读取时做，
        解析规则升级无需重抓
- 判定：should_show() 是唯一入口，仅当该期日期严格大于用户已 dismiss 日期才展示；
        get_payload(force=True) 额外绕过「已读」（供总览页【查看最新公告】），
        「每次登录只弹一次」由调用方的 session["ann_shown_date"] 控制，不在本模块
- 安全：抓取用独立 Session，不带任何用户 Cookie；重定向限制 2 跳且必须 https +
        host 白名单；正文渲染的安全边界在前端（marked + DOMPurify）

本模块 import 时**不建线程、不读网络**，只有 start() 才起线程（测试友好）。
"""

from __future__ import annotations

import json
import logging
import math
import os
import re
import threading
import time
from datetime import date as _date
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

logger = logging.getLogger("webapp")

# ----------------------------------------------------------------------
# 常量
# ----------------------------------------------------------------------
DEFAULT_URL = "https://anncmnt.jyzone.cn/deen-music-dl.md"
#: 抓取周期：固定 12 小时（需求明确，不做配置项、不被 Cache-Control 覆盖）
FETCH_INTERVAL_SECONDS = 12 * 3600
#: 进程启动后首次抓取的延迟（让 Web 服务/网关 socket 先就绪）
FIRST_FETCH_DELAY_SECONDS = 20
#: 抓取失败时的退避重试间隔（秒），成功后回到 12 小时节奏
BACKOFF_SECONDS = (1800, 3600, 7200, 21600)
#: 手动刷新（弹窗【获取最新公告】）的全局冷却（秒）：冷却期内不发起任何上游请求
MANUAL_REFRESH_INTERVAL_SECONDS = 60
#: 源文档体积上限（多期累积文档，需留余量）
MAX_RAW_BYTES = 256 * 1024
MAX_LINES = 5000
MAX_LINE_LEN = 2000
#: 缓存新鲜度：超过 7 天（14 个抓取周期）未更新则不再展示
STALE_SECONDS = 7 * 24 * 3600
CACHE_FILENAME = "announcement_cache.json"
#: 单次抓取超时（connect, read）
HTTP_TIMEOUT = (3.05, 8)
#: 最大重定向跳数
MAX_REDIRECTS = 2

_SECTION_RE = re.compile(r"^##\s*(\d{4})[.\-/](\d{1,2})[.\-/](\d{1,2})\s*$")
_H1_RE = re.compile(r"^#\s+(.+?)\s*$")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_LEVELS = ("info", "warning", "danger")


# ----------------------------------------------------------------------
# 解析（纯函数，无副作用）
# ----------------------------------------------------------------------
def _to_iso_date(y: str, m: str, d: str) -> str | None:
    """节标题日期 → ISO（YYYY-MM-DD）；非法日期返回 None"""
    try:
        return _date(int(y), int(m), int(d)).isoformat()
    except ValueError:
        return None


def _parse_front_matter(lines: list[str]) -> tuple[dict, list[str]]:
    """可选 front matter：首行 `---` 且存在闭合 `---` 时解析 key: value

    只支持扁平 `key: value`（取首个冒号后内容）、`#` 注释行与空行；
    未闭合或不存在 → 整段当作正文（不单独报错）。
    """
    if not lines or lines[0].strip() != "---":
        return {}, lines
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            meta: dict[str, str] = {}
            for raw in lines[1:i]:
                s = raw.strip()
                if not s or s.startswith("#") or ":" not in s:
                    continue
                key, value = s.split(":", 1)
                meta[key.strip().lower()] = value.strip()
            return meta, lines[i + 1:]
    return {}, lines


def parse_announcement(raw: str | None) -> dict | None:
    """解析公告原文，返回**最新一期**公告；不可用时返回 None

    返回字段：date / title / markdown / level / enabled /
              min_version / max_version / history_count
            其中 markdown 以该期原文的 `## 日期` 标题行开头（二级标题展示在
            正文开头，原文格式保留不归一化），随后才是节内正文。
    """
    if not raw:
        return None
    text = str(raw).replace("\r\n", "\n").replace("\r", "\n")
    if text.startswith("\ufeff"):          # 容忍 BOM（缓存原文可能带）
        text = text[1:]
    if len(text) > MAX_RAW_BYTES:
        logger.warning("公告文档过大（%d 字符），已丢弃", len(text))
        return None
    lines = text.split("\n")
    if len(lines) > MAX_LINES:
        logger.warning("公告文档行数超限（%d 行），已丢弃", len(lines))
        return None
    for line in lines:
        if len(line) > MAX_LINE_LEN:
            logger.warning("公告文档存在超长行（%d 字符），已丢弃", len(line))
            return None

    meta, body = _parse_front_matter(lines)

    title = ""
    sections: list[tuple[str, str, list[str]]] = []
    current: list[str] | None = None
    for line in body:
        m = _SECTION_RE.match(line)
        if m:
            iso = _to_iso_date(*m.groups())
            if iso:
                current = []
                # 原文标题行一并保留（二级标题按作者写法展示，不做归一化）
                sections.append((iso, line.strip(), current))
                continue
            logger.warning("公告文档存在非法日期节标题：%s", line.strip())
        if not title:
            h1 = _H1_RE.match(line)
            if h1:
                title = h1.group(1).strip()
                continue
        if current is not None:
            current.append(line)

    # 同日期多节取第一个；空节作废（只看正文，仅标题行不算有效内容）
    picked: dict[str, tuple[str, str]] = {}
    for iso, heading, body_lines in sections:
        content = "\n".join(body_lines).strip()
        if not content:
            continue
        if iso in picked:
            logger.warning("公告文档存在重复日期节：%s（取第一个）", iso)
            continue
        picked[iso] = (heading, content)

    if not picked:
        logger.warning("公告文档未识别到日期节，已丢弃")
        return None

    latest = max(picked)
    heading, content = picked[latest]
    level = (meta.get("level") or "info").strip().lower()
    if level not in _LEVELS:
        level = "info"
    enabled = (meta.get("enabled") or "true").strip().lower() not in (
        "false", "0", "no", "off",
    )
    min_version = (meta.get("min_version") or "").strip()
    max_version = (meta.get("max_version") or "").strip()
    if min_version and not _VERSION_RE.match(min_version):
        min_version = ""
    if max_version and not _VERSION_RE.match(max_version):
        max_version = ""

    return {
        "date": latest,
        "title": ((meta.get("title") or "").strip() or title or "公告")[:60],
        "markdown": heading + "\n\n" + content,
        "level": level,
        "enabled": enabled,
        "min_version": min_version,
        "max_version": max_version,
        "history_count": len(picked) - 1,
    }


def _version_tuple(value: str) -> tuple[int, ...] | None:
    if not value or not _VERSION_RE.match(value):
        return None
    return tuple(int(x) for x in value.split("."))


def version_in_range(app_version: str, min_version: str, max_version: str) -> bool:
    """版本区间过滤；区间为空或非法时一律放行"""
    cur = _version_tuple(app_version)
    if cur is None:
        return True
    lo = _version_tuple(min_version)
    hi = _version_tuple(max_version)
    if lo is not None and cur < lo:
        return False
    if hi is not None and cur > hi:
        return False
    return True


def should_show(announcement: dict | None, dismissed_date: str | None,
                app_version: str) -> bool:
    """是否应向该用户展示（服务端唯一判定入口）

    dismissed_date 为空/非法 → 视为未读；仅当公告日期严格大于已 dismiss 日期才展示。
    """
    if not announcement:
        return False
    if not announcement.get("enabled", True):
        return False
    ann_date = str(announcement.get("date") or "")
    if not _ISO_DATE_RE.match(ann_date):
        return False
    if not version_in_range(app_version,
                            announcement.get("min_version", ""),
                            announcement.get("max_version", "")):
        return False
    dismissed = str(dismissed_date or "").strip()
    if _ISO_DATE_RE.match(dismissed) and ann_date <= dismissed:
        return False
    return True


def allowed_hosts_for(url: str) -> set[str]:
    """由公告源 URL 推导链接白名单：{源 host, 去掉最左标签后的父域}

    例：anncmnt.jyzone.cn → {anncmnt.jyzone.cn, jyzone.cn}
    """
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return set()
    hosts = {host} if host else set()
    parts = host.split(".")
    if len(parts) >= 3:
        hosts.add(".".join(parts[1:]))
    return {h for h in hosts if h}


def _decode(content: bytes, content_type: str = "") -> str:
    """按 Content-Type charset → utf-8-sig → gb18030 顺序解码

    源站实测存在 GB18030（GBK 超集）编码的文档（Content-Type 未带 charset），
    只认 UTF-8 会导致公告永远拉不到；因此加一层兜底并打 WARNING，
    提示运营把源文档改成 UTF-8。
    """
    charset = ""
    if content_type and "charset=" in content_type.lower():
        charset = (content_type.lower().split("charset=", 1)[1]
                   .split(";")[0].strip().strip("\"'"))
    order = ([charset] if charset else []) + ["utf-8-sig", "gb18030"]
    for enc in order:
        try:
            text = content.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
        if enc.lower() not in ("utf-8", "utf-8-sig"):
            logger.warning("公告文档不是 UTF-8（已按 %s 解码），建议源站改为 UTF-8", enc)
        return text
    raise RuntimeError("公告文档编码无法识别（仅支持 UTF-8 / GB18030）")


def _is_https_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and bool(parts.hostname)


def _is_allowed_url(url: str, hosts: set[str]) -> bool:
    if not _is_https_url(url):
        return False
    return (urlsplit(url).hostname or "").lower() in hosts


# ----------------------------------------------------------------------
# 抓取与缓存
# ----------------------------------------------------------------------
def _app_version() -> str:
    try:
        from version import get_version
        return str(get_version() or "0.0.0")
    except Exception:            # 版本读取失败不影响公告
        return "0.0.0"


class AnnouncementService:
    """公告抓取/缓存/判定的进程内单例服务"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._session: requests.Session | None = None
        self._cache_path: Path | None = None
        self._raw = ""
        self._fetched_at = 0.0
        self._etag = ""
        self._last_modified = ""
        self._fail_streak = 0
        self._last_error = ""
        # 手动刷新节流（全局）：_manual_at 为上次占位时刻（time.monotonic）
        self._manual_at = 0.0
        self._manual_gate = threading.Lock()

    # ---------------- 生命周期 ----------------
    def configure(self, cache_path: Path) -> None:
        """指定缓存文件路径（数据目录，APP_DATA_DIR 下）"""
        self._cache_path = Path(cache_path)

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._load_cache()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop, name="announcement-fetcher", daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
        self._thread = None

    def _loop(self) -> None:
        if self._stop.wait(FIRST_FETCH_DELAY_SECONDS):
            return
        while not self._stop.is_set():
            self.refresh()
            if self._stop.wait(self._next_delay()):
                return

    def _next_delay(self) -> float:
        with self._lock:
            streak = self._fail_streak
        if streak <= 0:
            return FETCH_INTERVAL_SECONDS
        return BACKOFF_SECONDS[min(streak, len(BACKOFF_SECONDS)) - 1]

    # ---------------- 配置读取 ----------------
    def current_url(self) -> str:
        """公告源地址：开发者写死（常量），不再读取数据库配置"""
        return DEFAULT_URL

    def is_enabled(self) -> bool:
        """总开关：开发者写死恒为启用（忽略数据库中可能残留的历史设置行）"""
        return True

    # ---------------- 抓取 ----------------
    def _get_session(self) -> requests.Session:
        if self._session is None:
            session = requests.Session()
            session.trust_env = True      # 开发机走系统代理，fnOS 直连
            self._session = session
        return self._session

    def _fetch(self, url: str) -> tuple[str, str, dict]:
        """单次抓取，返回 (status, text, headers)；status ∈ ok / not_modified"""
        hosts = allowed_hosts_for(url)
        session = self._get_session()
        headers = {
            "User-Agent": "DeenMusicDownloader/%s (+%s)" % (_app_version(), url),
            "Accept": "text/markdown, text/plain;q=0.9, */*;q=0.8",
        }
        current = url
        hops = 0
        while True:
            with self._lock:
                etag, last_modified = self._etag, self._last_modified
            if etag:
                headers["If-None-Match"] = etag
            if last_modified:
                headers["If-Modified-Since"] = last_modified
            resp = session.get(current, headers=headers, timeout=HTTP_TIMEOUT,
                               allow_redirects=False, stream=True)
            try:
                if resp.status_code in (301, 302, 303, 307, 308):
                    if hops >= MAX_REDIRECTS:
                        raise RuntimeError("重定向次数过多")
                    nxt = urljoin(current, resp.headers.get("Location") or "")
                    if not _is_allowed_url(nxt, hosts):
                        raise RuntimeError("重定向目标不在白名单：%s" % nxt)
                    current = nxt
                    hops += 1
                    continue
                if resp.status_code == 304:
                    return "not_modified", "", dict(resp.headers)
                if not (200 <= resp.status_code < 300):
                    raise RuntimeError("HTTP %d" % resp.status_code)
                chunks: list[bytes] = []
                total = 0
                for chunk in resp.iter_content(8192):
                    total += len(chunk)
                    if total > MAX_RAW_BYTES:
                        raise RuntimeError("公告文档过大（超过 %d 字节）" % MAX_RAW_BYTES)
                    chunks.append(chunk)
                content = b"".join(chunks)
            finally:
                resp.close()
            text = _decode(content, resp.headers.get("Content-Type", ""))
            return "ok", text, dict(resp.headers)

    def refresh(self, force: bool = False) -> bool:
        """抓取一次。成功返回 True；失败保留旧缓存并累计退避次数

        force 仅用于语义标记（管理员「立即刷新」），不改变抓取行为。
        """
        url = self.current_url()
        try:
            status, text, headers = self._fetch(url)
        except Exception as exc:                      # 任何异常都不得影响主服务
            with self._lock:
                self._fail_streak += 1
                self._last_error = str(exc)
                streak = self._fail_streak
            if streak <= 3:
                logger.warning("公告抓取失败（第 %d 次）：%s", streak, exc)
            return False

        with self._lock:
            if status == "ok":
                self._raw = text
                self._etag = headers.get("ETag", "") or ""
                self._last_modified = headers.get("Last-Modified", "") or ""
            self._fetched_at = time.time()
            self._fail_streak = 0
            self._last_error = ""
        self._save_cache()
        ann = self.get_current()
        logger.info("公告抓取成功：date=%s 期数=%s",
                    ann["date"] if ann else "(无有效日期节)",
                    (ann["history_count"] + 1) if ann else 0)
        return True

    def manual_refresh(self) -> tuple[str, int]:
        """手动刷新：服务端全局 60s 节流的抓取入口（弹窗【获取最新公告】用）

        返回 (status, retry_after)：status ∈ ok / failed / throttled。
        - 冷却期内（与上一次手动触发间隔 < 60s）：返回 ("throttled", 剩余秒数)，
          不发起任何网络请求；剩余秒数向上取整、最小 1；
        - 冷却以「占位」为准：锁内先判定并写入 _manual_at，再出锁抓取，
          并发请求只有第一个进入 refresh()，其余立即 throttled（不阻塞）；
        - 抓取失败（failed）同样占用冷却，避免失败时被连续点击反复打源站；
        - 仅约束手动入口：后台 12h 自动抓取不消耗冷却，也不被冷却拦截。
        """
        with self._manual_gate:
            now = time.monotonic()
            remain = MANUAL_REFRESH_INTERVAL_SECONDS - (now - self._manual_at)
            if self._manual_at > 0 and remain > 0:
                return "throttled", max(1, math.ceil(remain))
            self._manual_at = now
        return ("ok" if self.refresh() else "failed"), 0

    # ---------------- 缓存 ----------------
    def _save_cache(self) -> None:
        path = self._cache_path
        if path is None:
            return
        with self._lock:
            data = {
                "fetched_at": self._fetched_at,
                "etag": self._etag,
                "last_modified": self._last_modified,
                "raw": self._raw,
            }
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            logger.warning("公告缓存写入失败：%s", exc)

    def _load_cache(self) -> None:
        path = self._cache_path
        if path is None or not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        with self._lock:
            self._raw = str(data.get("raw") or "")
            try:
                self._fetched_at = float(data.get("fetched_at") or 0)
            except (TypeError, ValueError):
                self._fetched_at = 0.0
            self._etag = str(data.get("etag") or "")
            self._last_modified = str(data.get("last_modified") or "")

    # ---------------- 读取 ----------------
    def is_fresh(self) -> bool:
        with self._lock:
            fetched_at = self._fetched_at
        return fetched_at > 0 and (time.time() - fetched_at) <= STALE_SECONDS

    def get_current(self) -> dict | None:
        """解析缓存原文，返回最新一期公告（不做新鲜度/已读判定）"""
        with self._lock:
            raw = self._raw
        return parse_announcement(raw)

    def get_payload(self, dismissed_date: str | None, app_version: str,
                    force: bool = False) -> dict | None:
        """面向接口的最终判定：总开关 + 新鲜度 + 已读 + 版本区间

        force=True（总览页【查看最新公告】）**只**绕过「用户已 dismiss 该日期」
        一条：总开关关闭、缓存过期、无有效公告、front matter enabled=false、
        版本区间不符一律照旧返回 None（方案 §2.2 判定顺序）。
        「本次登录已展示过」不在此处判定，由调用方（routes/api.py）用
        session 标记处理；force 也不写该标记。

        返回体新增 dismissed：当前用户是否已屏蔽该日期。普通场景恒为 False
        （已屏蔽时 should_show 已提前返回 None），仅 force 场景可能为 True。
        """
        if not self.is_enabled() or not self.is_fresh():
            return None
        ann = self.get_current()
        if not ann:
            return None
        if force:
            # force 只绕过已读：front matter 停用与版本区间仍生效
            if not ann.get("enabled", True):
                return None
            if not version_in_range(app_version,
                                    ann.get("min_version", ""),
                                    ann.get("max_version", "")):
                return None
        elif not should_show(ann, dismissed_date, app_version):
            return None
        dismissed = str(dismissed_date or "").strip()
        blocked = bool(_ISO_DATE_RE.match(dismissed)
                       and str(ann.get("date") or "") <= dismissed)
        payload = dict(ann)
        payload["source_url"] = self.current_url()
        # 链接白名单随接口下发：前端据此做二次校验，单一来源不漂移
        payload["allowed_hosts"] = sorted(allowed_hosts_for(payload["source_url"]))
        payload["dismissed"] = blocked
        return payload

    def status(self) -> dict:
        """设置页展示用状态（不触发网络请求）"""
        with self._lock:
            fetched_at = self._fetched_at
            last_error = self._last_error
            streak = self._fail_streak
        ann = self.get_current()
        return {
            "enabled": self.is_enabled(),
            "url": self.current_url(),
            "fetched_at": (time.strftime("%Y-%m-%d %H:%M:%S",
                                         time.localtime(fetched_at))
                           if fetched_at > 0 else ""),
            "fresh": self.is_fresh(),
            "last_error": last_error,
            "fail_streak": streak,
            "date": ann["date"] if ann else "",
            "title": ann["title"] if ann else "",
            "sections": (ann["history_count"] + 1) if ann else 0,
            "interval_hours": FETCH_INTERVAL_SECONDS // 3600,
        }


_service = AnnouncementService()


def get_service() -> AnnouncementService:
    """进程内单例"""
    return _service
