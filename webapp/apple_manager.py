"""Apple Music（AMDL）任务桥管理线程。

职责：
- 提交：download_tasks + apple_jobs 登记后向 AMDL POST /downloads，逐条解析
  SubmitResult（accepted/pending/already_downloaded/duplicate_active/invalid/
  queue_full/error），瞬时错误退避重试；
- 轮询：按记录 GET /library/{kind}/{id} 读取槽位状态（纯本地，不打上游），
  pending 阶段用 GET /library/pending 定位记录；
- 搬运：槽位 audio_state == 'done' 且缓存文件存在时，按 Deen 规则移动到
  output_dir 并落库 songs，随后对齐 AMDL 状态（删除记录，文件保留）；
- 控制：暂停/继续/删除映射到 AMDL cancel/retry/resume/library 操作；
- 恢复：启动时扫描非终态 apple_jobs 重新推进；每日清理过期缓存文件。
"""

import logging
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

import models
from models import Setting
from core.apple.client import AmdlClient, AmdlError
from core.apple.bridge import (AmdlBridge, build_config_patch, resolve_cache_dir,
                               _resolve_output_dir)
from core.apple.mover import MoveError, move_to_deen
from failure_reasons import ReasonCode, classify_apple_auth, render

logger = logging.getLogger(__name__)

_APPLE_ACTIVE_JOB_STATES = ("submitted", "pending", "running", "moving")
_APPLE_FINAL_JOB_STATES = ("done", "failed", "cancelled")
_GC_INTERVAL_SECONDS = 24 * 3600
_PENDING_TIMEOUT_SECONDS = 180.0
_PENDING_PROBE_BASE_SECONDS = 5.0
_PENDING_PROBE_MAX_SECONDS = 30.0
_PENDING_PROBE_JITTER_STEP = 0.2      # D-4：首个探测错峰
_PENDING_PROBE_JITTER_SLOTS = 5


def _apple_settings() -> dict:
    """读取 Apple 相关设置（默认值兜底；不依赖 app context）。"""
    out = {}
    for k in ("output_dir", "overwrite_existing", "filename_include_album",
              "path_template", "filename_template",
              "apple_api_auto_start", "apple_api_port",
              "apple_storefront", "apple_lossless_format",
              "apple_quality_priority", "apple_timeout_seconds"):
        if k in models.DEFAULT_SETTINGS:
            out[k] = Setting.get(k, models.DEFAULT_SETTINGS[k])
    return out


def _to_int(v, default=0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _apple_timeout() -> int:
    """读取 apple_timeout_seconds 并限制在 1–60 秒（无法解析取默认 20）。"""
    raw = _apple_settings().get("apple_timeout_seconds")
    return max(1, min(60, _to_int(raw, 20)))


class AppleManager:
    def __init__(self, bridge: AmdlBridge | None = None, poll_interval: float = 2.5,
                 pending_timeout: float = _PENDING_TIMEOUT_SECONDS):
        self._bridge = bridge
        self._poll_interval = float(poll_interval or 2.5)
        self._submit_queue: "queue.Queue[int]" = queue.Queue()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False
        self._lock = threading.Lock()
        self._retry_at: dict[int, float] = {}
        self._attempts: dict[int, int] = {}
        self._last_gc = 0.0
        self._pending_timeout = float(pending_timeout or 0.0)
        self._pending_since: dict[int, float] = {}
        self._pending_probe_at: dict[int, float] = {}
        self._pending_probe_count: dict[int, int] = {}

    # ------------------------------------------------------------------
    # 桥接 / 生命周期
    # ------------------------------------------------------------------
    def set_bridge(self, bridge: AmdlBridge) -> None:
        self._bridge = bridge

    def _bridge_obj(self) -> AmdlBridge:
        if self._bridge is not None:
            return self._bridge
        from core.apple import bridge as bridge_mod
        self._bridge = bridge_mod.get_bridge()
        return self._bridge

    def _client(self) -> AmdlClient:
        settings = _apple_settings()
        timeout = _apple_timeout()
        br = self._bridge_obj()
        if not br._is_alive() or not br.base_url:
            try:
                br.start(settings, timeout_seconds=timeout)
            except RuntimeError as e:
                raise AmdlError("unreachable", 503, str(e)) from e
            except Exception as e:
                raise AmdlError("unreachable", 503, str(e)) from e
        return AmdlClient(br.base_url, timeout=timeout)

    def client(self) -> AmdlClient:
        """公开的客户端获取入口（路由层预览/歌单校验使用）。"""
        return self._client()

    def error_message(self, exc: AmdlError, *, twofa: bool = False) -> str:
        """AmdlError → 用户可见文案（复用 apple.* 原因模板）。"""
        code = self._code_for_error(exc, twofa=twofa)
        return render(code, self._error_detail(exc, code, twofa=twofa))

    def error_reason(self, exc: AmdlError, *, twofa: bool = False) -> str:
        """AmdlError → reason_code（路由在失败响应中带出 reason_code）。"""
        return self._code_for_error(exc, twofa=twofa)

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        self._stop_event.clear()
        try:
            self.recover_jobs()
        except Exception:
            logger.exception("AppleManager 启动对账未完成")
        self._thread = threading.Thread(target=self._worker_loop, daemon=True,
                                        name="apple-manager")
        self._thread.start()
        logger.info("AppleManager 已启动")

    def stop(self) -> None:
        if not self._started:
            return
        self._stop_event.set()
        self._started = False
        logger.info("AppleManager 已停止")

    def _worker_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.process_once()
            except Exception:
                logger.exception("AppleManager 轮询异常")
            self._stop_event.wait(self._poll_interval)

    # ------------------------------------------------------------------
    # 状态 / 登录代理
    # ------------------------------------------------------------------
    def status(self) -> dict:
        settings = _apple_settings()
        br = self._bridge_obj()
        bst = br.status()
        data = {
            "bridge": bst,
            "healthy": False,
            "version": "",
            "default_storefront": str(settings.get("apple_storefront") or "").strip().lower() or "cn",
            "logged_in": False,
            "login_supported": False,
            "regions": [],
            "accounts": [],
            "error": "",
        }
        if not bst.get("running") or not bst.get("base_url"):
            return data
        try:
            client = AmdlClient(bst["base_url"], timeout=_apple_timeout())
            h = client.health()
            data["healthy"] = h.get("status") == "ok"
            try:
                sysinfo = client.system()
                data["version"] = str(sysinfo.get("version") or "")
                if not str(settings.get("apple_storefront") or "").strip():
                    sf = str(sysinfo.get("default_storefront") or "").strip().lower()
                    if sf:
                        data["default_storefront"] = sf
            except AmdlError as e:
                data["error"] = f"{e.code}: {e.message}"
            try:
                ws = client.wrapper_status()
                data["logged_in"] = bool(ws.get("logged_in"))
                data["login_supported"] = bool(ws.get("login_supported", True))
                regs = ws.get("regions")
                data["regions"] = regs if isinstance(regs, list) else []
            except AmdlError as e:
                data["error"] = data["error"] or f"{e.code}: {e.message}"
            try:
                data["accounts"] = client.accounts()
            except AmdlError:
                data["accounts"] = []
        except AmdlError as e:
            data["error"] = f"{e.code}: {e.message}"
        return data

    def login(self, username: str, password: str) -> dict:
        client = self._client()
        res = client.login(username, password)
        # 凭据不落库、不写日志；响应只透传状态字段
        return {"status": str(res.get("status") or ""),
                "login_id": res.get("login_id"),
                "logged_in": bool(res.get("logged_in", res.get("status") == "logged_in"))}

    def twofa(self, login_id: str, code: str) -> dict:
        client = self._client()
        res = client.twofa(login_id, code)
        return {"status": str(res.get("status") or "logged_in")}

    def logout(self, payload: dict) -> dict:
        client = self._client()
        return client.logout(payload)

    # ------------------------------------------------------------------
    # 账号统一管理（AMDL 为真相源；先 AMDL 成功，后本地镜像）
    # ------------------------------------------------------------------
    @staticmethod
    def _parse_amdl_dt(value):
        """解析 AMDL 时间（ISO8601 / YYYY-MM-DD HH:MM:SS / YYYY-MM-DD），失败返回 None。"""
        text = str(value or "").strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                dt = dt.astimezone().replace(tzinfo=None)
            return dt.replace(microsecond=0)
        except (TypeError, ValueError):
            pass
        for raw, fmt in ((text[:19], "%Y-%m-%d %H:%M:%S"),
                         (text[:19], "%Y-%m-%dT%H:%M:%S"),
                         (text[:10], "%Y-%m-%d")):
            try:
                return datetime.strptime(raw, fmt)
            except (TypeError, ValueError):
                continue
        return None

    @staticmethod
    def _apply_subscription_fields(fields: dict, sub: dict) -> None:
        """AMDL 订阅响应 → 本地字段（active → vip_type 0/1；expires_at 可空）。"""
        active = sub.get("active")
        if active is None:
            state = str(sub.get("state") or "").strip().lower()
            active = state in ("active", "subscribed", "valid")
        fields["vip_type"] = 1 if active else 0
        fields["vip_expire_at"] = AppleManager._parse_amdl_dt(sub.get("expires_at"))

    @staticmethod
    def _account_fields_from_amdl(ra: dict, now: datetime) -> dict:
        """AMDL 账号条目 → accounts 表 Apple 行字段（cookie 恒为空串）。"""
        ext = str(ra.get("id") or "").strip()
        name = str(ra.get("name") or "").strip() or ext
        enabled_raw = ra.get("enabled")
        return {
            "name": name,
            "cookie": "",
            "nickname": "",
            "region": str(ra.get("region") or "").strip().lower(),
            "external_id": ext,
            "quota_limit": 0,
            "sort_order": _to_int(ra.get("position"), 0),
            "enabled": True if enabled_raw is None else bool(enabled_raw),
            "last_check_at": now,
        }

    def _apple_account_by_ext(self, external_id: str):
        ext = str(external_id or "").strip()
        if not ext:
            return None
        for acc in models.list_accounts(platform="apple"):
            if str(acc.external_id or "").strip() == ext:
                return acc
        return None

    def _ready_client(self) -> AmdlClient | None:
        """仅当 AMDL 已在运行时返回客户端（不触发惰性启动；对账降级用）。"""
        settings = _apple_settings()
        timeout = _apple_timeout()
        br = self._bridge_obj()
        if not br._is_alive() or not br.base_url:
            return None
        return AmdlClient(br.base_url, timeout=timeout)

    def list_accounts(self) -> list:
        """读取 AMDL 账号列表（不自动拉起服务；不可用抛 AmdlError）。"""
        client = self._ready_client()
        if client is None:
            raise AmdlError("unreachable", 503, "Apple Music 服务未就绪")
        return client.accounts()

    def _mirror_accounts(self, client: AmdlClient, now: datetime,
                         with_subscription: bool = True) -> dict:
        """拉取 AMDL 账号并镜像到本地 accounts（不删除本地多出的行）。"""
        remote = client.accounts()
        remote_list = [a for a in remote
                       if isinstance(a, dict) and str(a.get("id") or "").strip()]
        local = models.list_accounts(platform="apple")
        local_by_ext = {str(a.external_id or "").strip(): a
                        for a in local if a.external_id}
        inserted = updated = 0
        with models.db_conn(write=True) as conn:
            for ra in remote_list:
                ext = str(ra.get("id") or "").strip()
                fields = self._account_fields_from_amdl(ra, now)
                if with_subscription:
                    try:
                        sub = client.account_subscription(ext)
                    except AmdlError:
                        sub = None
                    if isinstance(sub, dict):
                        self._apply_subscription_fields(fields, sub)
                acc = local_by_ext.get(ext)
                if acc is None:
                    new_acc = models.Account(platform="apple", **fields)
                    new_acc.id = models.insert_account(conn, new_acc)
                    inserted += 1
                else:
                    models.update_account(conn, acc.id, **fields)
                    updated += 1
        return {"remote": remote_list, "inserted": inserted, "updated": updated}

    def sync_accounts(self) -> dict:
        """AMDL ↔ 本地 accounts 表对账（AMDL 为真相源；不可用降级读本地）。

        - AMDL 有、本地无 → 插入
        - 本地有、AMDL 无 → 保留本地行并在 missing 中标记（不静默删除）
        - AMDL 不可达 → ok=False 降级返回本地行
        """
        now = datetime.now()
        local = models.list_accounts(platform="apple")
        local_rows = [a.to_dict(monthly_downloaded=0) for a in local]

        def _degraded() -> dict:
            return {"ok": False, "message": "Apple 服务未就绪，显示本地缓存",
                    "inserted": 0, "updated": 0, "missing": [],
                    "accounts": local_rows, "remote": []}

        client = self._ready_client()
        if client is None:
            return _degraded()
        try:
            res = self._mirror_accounts(client, now, with_subscription=True)
        except AmdlError as e:
            logger.debug("Apple 账号对账未完成（降级本地）: %s", e)
            return _degraded()
        remote_exts = {str(a.get("id") or "").strip() for a in res["remote"]}
        missing = [str(a.external_id).strip() for a in local
                   if a.external_id and str(a.external_id).strip() not in remote_exts]
        rows = models.list_accounts(platform="apple")
        return {
            "ok": True, "message": "",
            "inserted": res["inserted"], "updated": res["updated"],
            "missing": missing,
            "accounts": [a.to_dict(monthly_downloaded=0) for a in rows],
            "remote": res["remote"],
        }

    def update_account(self, external_id: str, fields: dict) -> dict:
        """修改 Apple 账号 enabled/position（AMDL 成功后才写本地；失败本地不变）。"""
        ext = str(external_id or "").strip()
        if not ext:
            raise ValueError("缺少 Apple 账号 ID")
        payload: dict = {}
        if isinstance(fields, dict):
            if fields.get("enabled") is not None:
                payload["enabled"] = bool(fields["enabled"])
            if fields.get("position") is not None:
                pos = _to_int(fields["position"], -1)
                if pos < 0:
                    raise ValueError("position 必须为 >= 0 的整数")
                payload["position"] = pos
        if not payload:
            raise ValueError("仅支持修改 enabled 或 position")
        acc = self._apple_account_by_ext(ext)
        if acc is None:
            raise KeyError(f"Apple 账号不存在: {ext}")
        client = self._client()
        client.patch_account(ext, **payload)   # AMDL 失败抛 AmdlError，本地不动
        local = {"last_check_at": datetime.now()}
        if "enabled" in payload:
            local["enabled"] = payload["enabled"]
        if "position" in payload:
            local["sort_order"] = payload["position"]
        with models.db_conn(write=True) as conn:
            models.update_account(conn, acc.id, **local)
        # 设为默认会联动其它账号 position：尽力以 AMDL 列表回填
        try:
            self._mirror_accounts(client, datetime.now(), with_subscription=False)
        except AmdlError:
            pass
        cur = self._apple_account_by_ext(ext) or acc
        return cur.to_dict(monthly_downloaded=0)

    def remove_account(self, external_id: str) -> dict:
        """删除 Apple 账号：先 AMDL DELETE 成功，再清引用并删本地行。"""
        ext = str(external_id or "").strip()
        if not ext:
            raise ValueError("缺少 Apple 账号 ID")
        client = self._client()
        client.delete_account(ext)      # AMDL 失败抛 AmdlError，本地保留
        acc = self._apple_account_by_ext(ext)
        if acc is not None:
            with models.db_conn(write=True) as conn:
                models.clear_account_refs(conn, acc.id)
                models.delete_account(conn, acc.id)
            logger.info("已删除 Apple 账号: %s (external_id=%s)", acc.name, ext)
        return {"deleted": ext, "local_id": acc.id if acc is not None else None}

    def logout_account(self, external_id: str) -> dict:
        """仅登出 Apple 账号（本地行保留；AMDL 行保留置 missing，UI 提示需重新登录）。"""
        ext = str(external_id or "").strip()
        if not ext:
            raise ValueError("缺少 Apple 账号 ID")
        acc = self._apple_account_by_ext(ext)
        if acc is None:
            raise KeyError(f"Apple 账号不存在: {ext}")
        client = self._client()
        res = client.logout({"account_id": ext})
        with models.db_conn(write=True) as conn:
            models.update_account(conn, acc.id, last_check_at=datetime.now())
        out = dict(res) if isinstance(res, dict) else {}
        out["logged_out"] = True
        return out

    def account_subscription(self, external_id: str) -> dict:
        """查询 Apple 订阅状态并刷新本地 vip_type/vip_expire_at/last_check_at。"""
        ext = str(external_id or "").strip()
        if not ext:
            raise ValueError("缺少 Apple 账号 ID")
        acc = self._apple_account_by_ext(ext)
        if acc is None:
            raise KeyError(f"Apple 账号不存在: {ext}")
        client = self._client()
        sub = client.account_subscription(ext)   # 失败抛 AmdlError，本地不变
        sub_dict = sub if isinstance(sub, dict) else {}
        fields: dict = {}
        self._apply_subscription_fields(fields, sub_dict)
        fields["last_check_at"] = datetime.now()
        with models.db_conn(write=True) as conn:
            models.update_account(conn, acc.id, **fields)
        for k, v in fields.items():
            setattr(acc, k, v)
        return {
            "active": fields["vip_type"] > 0,
            "expires_at": sub_dict.get("expires_at"),
            "state": str(sub_dict.get("state") or ""),
            "vip_text": models.vip_text_for("apple", acc.vip_type),
            "account": acc.to_dict(monthly_downloaded=0),
        }

    # ------------------------------------------------------------------
    # 登记 / 提交
    # ------------------------------------------------------------------
    def enqueue_task(self, task_pk: int, url: str, storefront: str | None = None,
                     resource_kind: str | None = None, resource_id: str | None = None,
                     task: dict | None = None) -> None:
        """登记 apple_jobs（state=submitted）并把 pk 放入提交队列。"""
        t = task if isinstance(task, dict) else None
        if t is None:
            dt = models.get_task(task_pk)
            if dt is not None:
                t = {"song_id": dt.song_id, "song_name": dt.song_name,
                     "artists": dt.artists, "playlist_id": dt.playlist_id,
                     "playlist_name": dt.playlist_name}
        t = t or {}
        settings = _apple_settings()
        sf = (storefront or str(settings.get("apple_storefront") or "").strip().lower()
              or "cn")
        job = {
            "task_pk": int(task_pk),
            "song_id": str(t.get("song_id") or ""),
            "platform": "apple",
            "storefront": sf,
            "url": str(url or ""),
            "resource_kind": resource_kind,
            "resource_id": resource_id,
            "amdl_job_id": None,
            "pending_id": None,
            "state": "submitted",
            "last_error": "",
        }
        models.create_apple_job(job)
        self._forget_pending(int(task_pk))
        self._retry_at.pop(int(task_pk), None)
        self._attempts.pop(int(task_pk), None)
        self._submit_queue.put(int(task_pk))

    def _submit_overrides(self, settings: dict) -> dict:
        lossless = str(settings.get("apple_lossless_format") or "alac").strip().lower()
        if lossless not in ("alac", "flac"):
            lossless = "alac"
        priority = [x.strip() for x in str(settings.get("apple_quality_priority") or "alac,aac").split(",") if x.strip()]
        out = {"lossless_format": lossless}
        if priority:
            out["quality_priority"] = priority
        return out

    @staticmethod
    def _norm_kind(kind) -> str | None:
        k = str(kind or "").strip().lower()
        if k in ("album", "albums"):
            return "album"
        if k in ("playlist", "playlists"):
            return "playlist"
        return None

    def _forget_pending(self, pk: int) -> None:
        """清理 pending 计时与探测状态（防 pk 复用脏计时）"""
        self._pending_since.pop(int(pk), None)
        self._pending_probe_at.pop(int(pk), None)
        self._pending_probe_count.pop(int(pk), None)

    def _update_job(self, task_pk: int, **fields) -> None:
        with models.db_conn(write=True) as conn:
            models.update_apple_job(conn, task_pk, **fields)
        # 状态离开 pending 才清理；pending 状态更新不清理（保证多次探测从首次计时）
        if "state" in fields and fields["state"] != "pending":
            self._forget_pending(task_pk)

    def _schedule_retry(self, job: dict, code: str, detail: str = "",
                        retry_after: int | None = None) -> None:
        pk = int(job["task_pk"])
        n = self._attempts.get(pk, 0) + 1
        self._attempts[pk] = n
        delay = float(retry_after) if retry_after else min(60.0, 5.0 * (2 ** min(n - 1, 3)))
        self._retry_at[pk] = time.time() + delay
        reason = render(code, {"msg": detail} if detail else {})
        self._update_job(pk, state="submitted", last_error=reason)
        logger.info("Apple 任务 %s 提交/轮询暂缓重试（%.0fs）: %s", pk, delay, reason)

    def _process_submit(self, pk: int) -> None:
        pk = int(pk)
        job = models.get_apple_job(pk)
        if not job:
            return
        task = models.get_task(pk)
        if not task:
            with models.db_conn(write=True) as conn:
                models.delete_apple_job(conn, pk)
            return
        if job.get("state") != "submitted":
            return
        if self._retry_at.get(pk, 0.0) > time.time():
            return
        settings = _apple_settings()
        url = str(job.get("url") or "").strip()
        if not url:
            self._fail_job(job, ReasonCode.APPLE_INVALID_URL, "缺少 Apple 链接")
            return
        try:
            client = self._client()
        except AmdlError as e:
            code = self._code_for_error(e)
            self._fail_job(job, code, self._error_detail(e, code))
            return
        try:
            resp = client.create_downloads([url],
                                           overrides=self._submit_overrides(settings))
        except AmdlError as e:
            results = e.results()
            if results:
                self._handle_submit_result(job, results[0], settings)
                return
            code = self._code_for_error(e)
            if code in (ReasonCode.APPLE_QUEUE_FULL, ReasonCode.APPLE_RATE_LIMITED):
                self._schedule_retry(job, code, e.message, e.retry_after)
                return
            self._fail_job(job, code, self._error_detail(e, code))
            return
        results = resp.get("results") if isinstance(resp, dict) else None
        if not isinstance(results, list) or not results:
            self._fail_job(job, ReasonCode.APPLE_UPSTREAM_ERROR, "响应缺少 results")
            return
        self._handle_submit_result(job, results[0], settings)

    def _handle_submit_result(self, job: dict, result: dict, settings: dict) -> None:
        pk = int(job["task_pk"])
        status = str(result.get("status") or "").strip().lower()
        resource = result.get("resource") if isinstance(result.get("resource"), dict) else {}
        rkind = self._norm_kind(resource.get("kind"))
        rid = str(resource.get("id") or "") or None
        if status == "accepted":
            j = result.get("job") if isinstance(result.get("job"), dict) else {}
            job_id = str(j.get("id") or "") or None
            fields = {"state": "running" if (job_id or rid) else "submitted",
                      "amdl_job_id": job_id, "resource_kind": rkind,
                      "resource_id": rid, "last_error": ""}
            self._attempts.pop(pk, None)
            self._update_job(pk, **fields)
            if not job_id and not rid:
                self._retry_at[pk] = time.time() + 5.0
            return
        if status == "pending":
            self._attempts.pop(pk, None)
            self._update_job(pk, state="pending",
                             resource_kind=rkind, resource_id=rid,
                             amdl_job_id=None, last_error="")
            return
        if status == "already_downloaded":
            if rid and rkind:
                # 防御分支：记录已存在，交给轮询查缓存/补搬运或重置
                self._update_job(pk, state="running", resource_kind=rkind,
                                 resource_id=rid, last_error="")
            else:
                self._fail_job(job, ReasonCode.APPLE_ALREADY_DOWNLOADED)
            return
        if status == "duplicate_active":
            existing = str(result.get("existing_job_id") or "") or None
            self._update_job(pk, state="running", amdl_job_id=existing,
                             resource_kind=rkind, resource_id=rid,
                             last_error="")
            return
        if status in ("invalid", "duplicate_in_request"):
            err = result.get("error") if isinstance(result.get("error"), dict) else {}
            ecode = str(err.get("code") or "")
            details = err.get("details") if isinstance(err.get("details"), dict) else {}
            if ecode in ("invalid_url", "unsupported_input"):
                self._fail_job(job, ReasonCode.APPLE_INVALID_URL)
            elif ecode == "decryptor_unavailable":
                supported = details.get("supported_storefronts")
                sf = str(job.get("storefront") or "").strip().lower()
                if isinstance(supported, list) and supported and sf and sf not in [str(x).lower() for x in supported]:
                    self._fail_job(job, ReasonCode.APPLE_REGION_MISMATCH, sf)
                else:
                    self._fail_job(job, ReasonCode.APPLE_ACCOUNT_MISSING)
            elif ecode in ("queue_full",):
                self._schedule_retry(job, ReasonCode.APPLE_QUEUE_FULL, "队列已满")
            elif ecode in ("store_error", "internal_error"):
                self._schedule_retry(job, ReasonCode.APPLE_UPSTREAM_ERROR, ecode)
            else:
                self._fail_job(job, ReasonCode.APPLE_UPSTREAM_ERROR,
                               str(err.get("message") or ecode or status))
            return
        if status == "queue_full":
            self._schedule_retry(job, ReasonCode.APPLE_QUEUE_FULL)
            return
        if status == "error":
            err = result.get("error") if isinstance(result.get("error"), dict) else {}
            self._schedule_retry(job, ReasonCode.APPLE_UPSTREAM_ERROR,
                                 str(err.get("code") or "error"))
            return
        self._fail_job(job, ReasonCode.APPLE_UPSTREAM_ERROR, status or "unknown")

    @staticmethod
    def _code_for_error(e: AmdlError, *, twofa: bool = False) -> str:
        hit = classify_apple_auth(e.code, e.message, twofa=twofa)
        if hit is not None:
            return hit[0]
        c = e.code
        if c in ("connection_error", "unreachable"):
            return ReasonCode.APPLE_UNREACHABLE
        if c in ("upstream_timeout",) or e.status == 504:
            return ReasonCode.APPLE_UPSTREAM_TIMEOUT
        if c in ("upstream_rate_limited",) or e.status == 429:
            return ReasonCode.APPLE_RATE_LIMITED
        if c in ("catalog_not_found", "resource_not_found") or e.status == 404:
            return ReasonCode.APPLE_CATALOG_NOT_FOUND
        if c in ("queue_full",):
            return ReasonCode.APPLE_QUEUE_FULL
        if c in ("decryptor_unavailable", "wrapper_unavailable",
                 "wrapper_unauthorized", "account_not_found"):
            return ReasonCode.APPLE_ACCOUNT_MISSING
        if c in ("invalid_url", "unsupported_input", "invalid_request"):
            return ReasonCode.APPLE_INVALID_URL
        if c in ("pending_failed",):
            return ReasonCode.APPLE_PENDING_FAILED
        if c in ("item_failed",):
            return ReasonCode.APPLE_ITEM_FAILED
        if c in ("move_failed",):
            return ReasonCode.APPLE_MOVE_FAILED
        return ReasonCode.APPLE_UPSTREAM_ERROR

    @staticmethod
    def _error_detail(e: AmdlError, code: str, *, twofa: bool = False) -> dict:
        """原因码对应的模板细节：认证类用分类器 detail，{msg} 类传 message。"""
        hit = classify_apple_auth(e.code, e.message, twofa=twofa)
        if hit is not None and hit[0] == code:
            return dict(hit[1] or {})
        if code in (
            ReasonCode.APPLE_UNREACHABLE, ReasonCode.APPLE_REGION_MISMATCH,
            ReasonCode.APPLE_UPSTREAM_ERROR, ReasonCode.APPLE_ITEM_FAILED,
            ReasonCode.APPLE_MOVE_FAILED, ReasonCode.APPLE_PENDING_FAILED,
        ):
            return {"msg": e.message}
        return {}

    # ------------------------------------------------------------------
    # 轮询
    # ------------------------------------------------------------------
    def process_once(self) -> None:
        """同步推进一轮：处理待提交队列 + 轮询全部非终态任务（测试可直接调用）。"""
        while True:
            try:
                pk = self._submit_queue.get_nowait()
            except queue.Empty:
                break
            try:
                self._process_submit(pk)
            except Exception:
                logger.exception("Apple 提交任务 %s 异常", pk)
            finally:
                self._submit_queue.task_done()
        jobs = models.list_apple_jobs(states=_APPLE_ACTIVE_JOB_STATES)
        for job in jobs:
            if self._stop_event.is_set():
                break
            try:
                self._poll_job(job)
            except Exception:
                logger.exception("Apple 轮询任务 %s 异常", job.get("task_pk"))
        # 每日缓存 GC（不阻塞正常轮询）
        now = time.time()
        if now - self._last_gc >= _GC_INTERVAL_SECONDS:
            self._last_gc = now
            try:
                self.gc_cache()
            except Exception:
                logger.exception("Apple 缓存清理未完成")

    def _poll_job(self, job: dict) -> None:
        state = str(job.get("state") or "")
        if state == "submitted":
            self._process_submit(job["task_pk"])
        elif state == "pending":
            self._poll_pending(job)
        elif state in ("running", "moving"):
            self._poll_running(job)

    def _match_pending(self, job: dict, items: list | None) -> dict | None:
        """在 pending 列表中匹配本任务条目（纯函数，不访问网络）"""
        if not items:
            return None
        target_pid = job.get("pending_id")
        sid = str(job.get("song_id") or "")
        for it in items:
            if not isinstance(it, dict):
                continue
            if target_pid is not None and _to_int(it.get("id"), -1) == _to_int(target_pid, -2):
                return it
        for it in items:
            if not isinstance(it, dict):
                continue
            if str(it.get("catalog_id") or "") == sid:
                return it
        return None

    def _poll_pending(self, job: dict) -> None:
        pk = int(job["task_pk"])
        task = models.get_task(pk)
        if not task:
            with models.db_conn(write=True) as conn:
                models.delete_apple_job(conn, pk)
            self._forget_pending(pk)
            return
        if task.status == "paused":
            return
        now = time.time()
        self._pending_since.setdefault(pk, now)

        # 1) 客户端：失败不提前返回，仍走超时判定
        client = None
        try:
            client = self._client()
        except AmdlError as e:
            logger.debug("读取 pending 客户端不可用: %s", e)

        if client is not None:
            items = None
            try:
                items = client.library_pending()
            except AmdlError as e:
                logger.debug("读取 pending 列表未完成: %s", e)
            item = self._match_pending(job, items) if items is not None else None

            if item is not None:
                if str(item.get("state") or "").strip().lower() == "failed":
                    self._fail_job(job, ReasonCode.APPLE_PENDING_FAILED,
                                   str(item.get("last_error") or "解析未完成"))
                    return
                pid = item.get("id")
                if pid is not None and job.get("pending_id") != pid:
                    self._update_job(pk, pending_id=pid)
                    job = dict(job, pending_id=pid)
                hint = str(item.get("album_hint") or "").strip()
                if hint and self._bind_record(pk, "album", hint, client):
                    return
            elif items is not None:
                # pending 条目已消失：按退避重提交原 URL，换取 AMDL 权威 resource
                if now >= self._pending_probe_at.get(pk, 0.0):
                    self._probe_resubmit(job, client, now)
                    cur = models.get_apple_job(pk)
                    if cur is None or str(cur.get("state") or "") != "pending":
                        return

        # 2) 超时兜底：AMDL 正常/报错/不可用/持续 pending 一律收敛
        started = self._pending_since.get(pk)
        if started is not None and self._pending_timeout > 0 \
                and now - started >= self._pending_timeout:
            self._fail_job(job, ReasonCode.APPLE_PENDING_FAILED,
                           f"解析定位超时 {int(self._pending_timeout)}s")

    def _bind_record(self, pk: int, kind: str, rid: str, client: AmdlClient) -> bool:
        """记录已存在才绑定；不存在/偶发错误留待下轮。"""
        try:
            client.library_record(kind, str(rid))
        except AmdlError as e:
            if e.status != 404:
                logger.debug("探测记录 %s/%s 未完成: %s", kind, rid, e)
            return False
        self._update_job(pk, state="running", resource_kind=kind,
                         resource_id=str(rid), last_error="")
        return True

    def _probe_resubmit(self, job: dict, client: AmdlClient, now: float) -> None:
        """pending 消失后按退避重提交原 URL；AMDL 幂等 upsert。"""
        pk = int(job["task_pk"])
        settings = _apple_settings()
        url = str(job.get("url") or "").strip()
        n = self._pending_probe_count.get(pk, 0) + 1
        self._pending_probe_count[pk] = n
        delay = min(_PENDING_PROBE_MAX_SECONDS,
                    _PENDING_PROBE_BASE_SECONDS * (2 ** (n - 1)))
        # D-4：首个探测按 pk 错峰，避免批量任务同时 POST
        jitter = (pk % _PENDING_PROBE_JITTER_SLOTS) * _PENDING_PROBE_JITTER_STEP if n == 1 else 0.0
        self._pending_probe_at[pk] = now + delay + jitter
        if not url:
            return
        result = None
        try:
            resp = client.create_downloads(
                [url], overrides=self._submit_overrides(settings))
            results = resp.get("results") if isinstance(resp, dict) else None
            if isinstance(results, list) and results:
                result = results[0]
        except AmdlError as e:
            results = e.results()
            if results:
                result = results[0]
            else:
                logger.debug("pending 重提交探测未完成(pk=%s): %s", pk, e)
                return
        if not isinstance(result, dict):
            return
        if str(result.get("status") or "").strip().lower() == "pending":
            logger.debug("pending 重提交仍为 pending(pk=%s, 第 %d 次)", pk, n)
            return
        logger.info("Apple 任务 %s pending 经重提交定位（第 %d 次，status=%s）",
                    pk, n, result.get("status"))
        self._handle_submit_result(job, result, settings)

    def _poll_running(self, job: dict) -> None:
        pk = int(job["task_pk"])
        task = models.get_task(pk)
        if not task:
            with models.db_conn(write=True) as conn:
                models.delete_apple_job(conn, pk)
            return
        if task.status == "paused":
            return
        try:
            client = self._client()
        except AmdlError as e:
            logger.debug("Apple 客户端不可用: %s", e)
            return
        kind = self._norm_kind(job.get("resource_kind"))
        rid = str(job.get("resource_id") or "") or None
        if (not kind or not rid) and job.get("amdl_job_id"):
            try:
                detail = client.get_download(job["amdl_job_id"])
                res = detail.get("resource")
                if not isinstance(res, dict):
                    res = (detail.get("job") or {}).get("resource") if isinstance(detail.get("job"), dict) else None
                if isinstance(res, dict):
                    nk = self._norm_kind(res.get("kind"))
                    nrid = str(res.get("id") or "") or None
                    if nk and nrid:
                        kind, rid = nk, nrid
                        self._update_job(pk, resource_kind=kind, resource_id=rid)
            except AmdlError as e:
                logger.debug("读取作业 resource 未完成: %s", e)
        if not kind or not rid:
            # 尚未解析出记录：尝试 pending 路径
            if job.get("pending_id") is not None:
                self._poll_pending(dict(job, state="pending"))
            return
        try:
            record = client.library_record(kind, rid)
        except AmdlError as e:
            if e.status == 404:
                if job.get("pending_id") is not None:
                    self._poll_pending(dict(job, state="pending"))
                else:
                    self._fail_job(job, ReasonCode.APPLE_CATALOG_NOT_FOUND)
                return
            logger.debug("读取记录 %s/%s 未完成: %s", kind, rid, e)
            return

        cat = str(record.get("catalog_state") or "").strip().lower()
        if cat and cat != "ok":
            self._fail_job(job, ReasonCode.APPLE_CATALOG_NOT_FOUND)
            return
        if record.get("paused") and task.status != "paused":
            # 记录在 AMDL 侧被暂停：镜像为 Deen paused，避免继续轮询覆盖
            with models.db_conn(write=True) as conn:
                models.update_task(conn, pk, status="paused", error_msg="")
                models.update_apple_job(conn, pk, state="cancelled")
            logger.info("Apple 任务 %s 对应 AMDL 记录已暂停，已同步为暂停状态", pk)
            return

        tracks = record.get("tracks") if isinstance(record.get("tracks"), list) else []
        track = None
        sid = str(job.get("song_id") or "")
        for t in tracks:
            if isinstance(t, dict) and str(t.get("song_id") or "") == sid:
                track = t
                break
        if track is None:
            if record.get("active_job_id"):
                self._mark_downloading(pk, None, 5)
                return
            self._fail_job(job, ReasonCode.APPLE_ITEM_FAILED, "记录中未找到该曲目")
            return

        files = track.get("files") if isinstance(track.get("files"), list) else []
        main = None
        for f in files:
            if isinstance(f, dict) and str(f.get("slot") or "") == "main":
                main = f
                break
        if main is None:
            for f in files:
                if isinstance(f, dict):
                    main = f
                    break
        for f in files:
            if not isinstance(f, dict):
                continue
            st = str(f.get("audio_state") or "").strip().lower()
            if st in ("failed", "given_up", "unavailable"):
                self._fail_job(job, ReasonCode.APPLE_ITEM_FAILED,
                               str(f.get("last_error") or st))
                return
        if main is not None:
            st = str(main.get("audio_state") or "").strip().lower()
            if st == "done":
                cache_path = str(main.get("path") or "").strip()
                if cache_path and Path(cache_path).is_file():
                    self._move_and_finalize(job, task, record, track, main, kind, rid)
                    return
                song = models.get_success_song(sid, "apple")
                if song and song.file_path and Path(song.file_path).is_file():
                    with models.db_conn(write=True) as conn:
                        models.update_task(conn, pk, status="done",
                                           progress=100, error_msg="")
                        models.update_apple_job(conn, pk, state="done",
                                                last_error="")
                    self._maybe_delete_record(kind, rid)
                    return
                self._fail_job(job, ReasonCode.APPLE_MOVE_FAILED, "缓存文件不存在")
                return
        # 仍在进行：更新进度（条件更新不覆盖用户暂停）
        progress = None
        if job.get("amdl_job_id"):
            try:
                d = client.get_download(job["amdl_job_id"])
                pv = (d.get("job") or {}).get("progress") if isinstance(d.get("job"), dict) else None
                if isinstance(pv, (int, float)):
                    progress = int(float(pv) * 100)
            except AmdlError:
                pass
        self._mark_downloading(pk, None, progress if progress is not None else
                               (50 if record.get("active_job_id") else 10))

    def _mark_downloading(self, pk: int, _unused, progress: int) -> None:
        pct = max(0, min(99, int(progress)))
        with models.db_conn(write=True) as conn:
            conn.execute(
                "UPDATE download_tasks SET status = 'downloading', progress = ?, "
                "updated_at = ? WHERE pk = ? AND status IN ('pending', 'downloading')",
                (pct, models._dt_to_str(datetime.now()), pk),
            )
            models.update_apple_job(conn, pk, state="running")

    # ------------------------------------------------------------------
    # 搬运 / 终态
    # ------------------------------------------------------------------
    def _move_and_finalize(self, job: dict, task, record: dict, track: dict,
                           main_slot: dict, kind: str, rid: str) -> None:
        pk = int(job["task_pk"])
        self._update_job(pk, state="moving")
        settings = _apple_settings()
        cache_path = str(main_slot.get("path") or "").strip()
        title = str(task.song_name or "")
        artists = str(task.artists or "")
        album = str(track.get("album_name") or "")
        album_name = str(track.get("name") or "") or title
        if not album_name and not track.get("album_name"):
            album_name = title
        artist_name = str(track.get("artist_name") or "") or artists
        if not title:
            title = str(track.get("name") or "")
        if not artists:
            artists = artist_name
        if not album and kind == "album":
            album = str(record.get("name") or "")
        output_dir = _resolve_output_dir(settings, create_default=True)
        overwrite = str(settings.get("overwrite_existing") or "").lower() == "true"
        include_album = str(settings.get("filename_include_album") or "true").lower() != "false"
        fsize = main_slot.get("file_size")
        try:
            outcome = move_to_deen(
                cache_path, output_dir,
                title=title or album_name, artists=artists,
                album=album, file_size=_to_int(fsize, 0) or None,
                include_album=include_album, overwrite=overwrite,
                path_template=str(settings.get("path_template") or "{artist}"),
                playlist_name=task.playlist_name or "",
                filename_template=str(settings.get("filename_template") or ""),
            )
        except MoveError as e:
            self._fail_job(job, ReasonCode.APPLE_MOVE_FAILED, str(e))
            return

        cache_root = resolve_cache_dir(settings)
        try:
            self._cleanup_empty_dirs(cache_root, Path(cache_path).parent)
        except OSError:
            pass

        if outcome.skipped_existing:
            with models.db_conn(write=True) as conn:
                row = conn.execute("SELECT 1 FROM download_tasks WHERE pk = ?", (pk,)).fetchone()
                if row is not None:
                    models.update_task(conn, pk, status="skipped", progress=100, error_msg="")
                models.update_apple_job(conn, pk, state="done", last_error="")
            self._maybe_delete_record(kind, rid)
            logger.info("Apple 任务 %s 命中既有文件，已跳过并删除缓存", pk)
            return

        dest = outcome.path
        try:
            dest_size = dest.stat().st_size
        except OSError:
            dest_size = _to_int(fsize, 0)
        codec = str(main_slot.get("codec") or "").strip() or str(
            settings.get("apple_lossless_format") or "alac")
        with models.db_conn(write=True) as conn:
            row = conn.execute("SELECT 1 FROM download_tasks WHERE pk = ?", (pk,)).fetchone()
            if row is None:
                if outcome.produced:
                    try:
                        dest.unlink(missing_ok=True)
                    except OSError:
                        pass
                models.update_apple_job(conn, pk, state="cancelled", last_error="")
                return
            models.delete_failed_song(conn, str(job.get("song_id") or ""), "apple")
            song = models.Song(
                id=str(job.get("song_id") or ""),
                platform="apple",
                name=title or album_name or str(job.get("song_id") or ""),
                artists=artists,
                album=album or "",
                duration_ms=_to_int(track.get("duration_ms"), 0),
                quality=codec[:20],
                file_path=str(dest),
                file_size=dest_size,
                playlist_id=task.playlist_id,
                downloaded_at=datetime.now(),
                status="success",
                error_msg="",
                source_name=task.playlist_name or "",
                account_id=None,
            )
            models.upsert_song_success(conn, song)
            models.update_task(conn, pk, status="done", progress=100, error_msg="")
            models.update_apple_job(conn, pk, state="done", last_error="")
        self._maybe_delete_record(kind, rid)
        logger.info("Apple 任务完成: %s - %s -> %s", artists, title, dest)

    @staticmethod
    def _cleanup_empty_dirs(cache_root: Path, start: Path) -> None:
        root = cache_root.resolve()
        cur = Path(start).resolve()
        while cur != root and root in cur.parents:
            try:
                cur.rmdir()
            except OSError:
                break
            cur = cur.parent

    def _fail_job(self, job: dict, code: str, detail="") -> None:
        pk = int(job["task_pk"])
        self._forget_pending(pk)
        if isinstance(detail, dict):
            detail = dict(detail)
        elif detail:
            detail = {"msg": detail}
        else:
            detail = {}
        reason = render(code, detail)
        kind = self._norm_kind(job.get("resource_kind"))
        rid = str(job.get("resource_id") or "") or None
        with models.db_conn(write=True) as conn:
            row = conn.execute("SELECT status FROM download_tasks WHERE pk = ?", (pk,)).fetchone()
            if row is None:
                models.update_apple_job(conn, pk, state="failed", last_error=reason)
                return
            if row["status"] == "paused":
                logger.info("Apple 任务 %s 已暂停，跳过终态标记（%s）", pk, reason)
                models.update_apple_job(conn, pk, state="cancelled", last_error="")
                return
            t = models.get_task(pk)
            sid = str(job.get("song_id") or "")
            song = models.Song(
                id=sid,
                platform="apple",
                name=(t.song_name if t else "") or "",
                artists=(t.artists if t else "") or "",
                album="",
                duration_ms=0,
                quality="",
                file_path="",
                file_size=0,
                playlist_id=t.playlist_id if t else None,
                downloaded_at=datetime.now(),
                status="failed",
                error_msg=reason,
                source_name=(t.playlist_name if t else "") or "",
                account_id=None,
            )
            models.write_failed_song(conn, song)
            models.update_task(conn, pk, status="failed", error_msg=reason)
            models.update_apple_job(conn, pk, state="failed", last_error=reason)
        logger.warning("Apple 任务失败 pk=%s: %s", pk, reason)
        if kind and rid:
            self._maybe_delete_record(kind, rid)

    def _maybe_delete_record(self, kind: str, rid: str) -> None:
        """记录下所有 Deen 任务均终态时删除 AMDL 记录（文件保留）。"""
        kind = self._norm_kind(kind)
        if not kind or not rid:
            return
        active = models.list_apple_jobs(states=_APPLE_ACTIVE_JOB_STATES,
                                        resource_kind=kind, resource_id=rid)
        if active:
            return
        try:
            client = self._client()
        except AmdlError as e:
            logger.debug("清理 AMDL 记录时客户端不可用: %s", e)
            return
        try:
            client.delete_library_record(kind, rid)
            return
        except AmdlError as e:
            if e.status == 404:
                return
            if e.status == 409 and e.code in ("run_active", "job_active"):
                try:
                    rec = client.library_record(kind, rid)
                    aj = str(rec.get("active_job_id") or "")
                    if aj:
                        client.cancel_download(aj)
                    client.delete_library_record(kind, rid)
                    return
                except AmdlError as e2:
                    logger.warning("清理 AMDL 记录 %s/%s 未完成: %s", kind, rid, e2)
                    return
            logger.warning("清理 AMDL 记录 %s/%s 未完成: %s", kind, rid, e)

    # ------------------------------------------------------------------
    # 任务控制映射
    # ------------------------------------------------------------------
    def pause_task(self, pk: int) -> None:
        job = models.get_apple_job(pk)
        if not job:
            return
        try:
            client = self._client()
        except AmdlError:
            client = None
        if client is not None:
            jid = job.get("amdl_job_id")
            if jid:
                try:
                    client.cancel_download(jid)
                except AmdlError as e:
                    logger.debug("取消 AMDL 作业未完成(%s): %s", jid, e)
            elif job.get("resource_kind") and job.get("resource_id"):
                try:
                    client.pause_library_record(job["resource_kind"], job["resource_id"])
                except AmdlError as e:
                    logger.debug("暂停 AMDL 记录未完成: %s", e)
        self._retry_at.pop(int(pk), None)
        self._update_job(int(pk), state="cancelled")

    def resume_task(self, pk: int) -> None:
        job = models.get_apple_job(pk)
        if not job:
            return
        pk = int(pk)
        try:
            client = self._client()
        except AmdlError as e:
            logger.warning("继续 Apple 任务时客户端不可用: %s", e)
            self._retry_at[pk] = time.time() + 5.0
            self._update_job(pk, state="submitted")
            self._submit_queue.put(pk)
            return
        jid = job.get("amdl_job_id")
        resumed = False
        if jid:
            try:
                res = client.retry_download(jid)
                status = str(res.get("status") or "")
                if status == "already_downloaded":
                    self._update_job(pk, state="running", amdl_job_id=None, last_error="")
                    resumed = True
                elif isinstance(res.get("job"), dict) and res["job"].get("id"):
                    self._update_job(pk, state="running",
                                     amdl_job_id=str(res["job"]["id"]), last_error="")
                    resumed = True
                elif status in ("queued", "waiting"):
                    self._update_job(pk, state="running", last_error="")
                    resumed = True
            except AmdlError as e:
                logger.debug("重试 AMDL 作业未完成(%s): %s", jid, e)
        if not resumed and job.get("resource_kind") and job.get("resource_id"):
            try:
                client.resume_library_record(job["resource_kind"], job["resource_id"])
                self._update_job(pk, state="running", last_error="")
                resumed = True
            except AmdlError as e:
                logger.debug("恢复 AMDL 记录未完成: %s", e)
        if not resumed:
            # 兜底：按原 URL 重新提交（记录已随终态清理或作业不可重试）
            self._retry_at[pk] = time.time()
            self._update_job(pk, state="submitted", amdl_job_id=None,
                             pending_id=None, resource_kind=None,
                             resource_id=None, last_error="")
            self._submit_queue.put(pk)

    def delete_task(self, pk: int) -> None:
        job = models.get_apple_job(pk)
        if not job:
            return
        pk = int(pk)
        kind = self._norm_kind(job.get("resource_kind"))
        rid = str(job.get("resource_id") or "") or None
        try:
            client = self._client()
        except AmdlError:
            client = None
        if client is not None:
            jid = job.get("amdl_job_id")
            if jid:
                try:
                    client.cancel_download(jid)
                except AmdlError:
                    pass
            others = [j for j in models.list_apple_jobs(
                states=_APPLE_ACTIVE_JOB_STATES, resource_kind=kind,
                resource_id=rid) if int(j.get("task_pk") or 0) != pk]
            if kind and rid and not others:
                try:
                    client.delete_library_record(kind, rid)
                except AmdlError as e:
                    if e.status == 409:
                        try:
                            client.cancel_download(jid or "")
                            client.delete_library_record(kind, rid)
                        except AmdlError:
                            pass
        with models.db_conn(write=True) as conn:
            models.delete_apple_job(conn, pk)
        self._forget_pending(pk)
        self._retry_at.pop(pk, None)
        self._attempts.pop(pk, None)

    # ------------------------------------------------------------------
    # 启动对账 / 缓存 GC
    # ------------------------------------------------------------------
    def recover_jobs(self) -> None:
        """启动对账：非终态 apple_jobs 重新入队/继续轮询；缺失登记的任务标失败。"""
        for job in models.list_apple_jobs(states=_APPLE_ACTIVE_JOB_STATES):
            pk = int(job["task_pk"])
            task = models.get_task(pk)
            if task is None:
                with models.db_conn(write=True) as conn:
                    models.delete_apple_job(conn, pk)
                continue
            if job.get("state") == "submitted":
                self._submit_queue.put(pk)
        # 遗留 apple 平台在途任务但无 apple_jobs 行：无法恢复 URL，标记失败
        for t in models.list_tasks(models.RUNNABLE_TASK_STATUSES):
            if (t.platform or "") != "apple":
                continue
            if models.get_apple_job(t.pk) is None:
                self._fail_job({"task_pk": t.pk, "song_id": t.song_id,
                                "resource_kind": None, "resource_id": None},
                               ReasonCode.APPLE_INVALID_URL, "缺少登记信息")

    def gc_cache(self, days: int = 7, now: float | None = None) -> int:
        """清理缓存目录中 mtime 超过 days 天且未被引用的残留文件。

        在途任务可能正持有缓存文件且未落盘到记录，保守起见存在任何非终态
        apple_jobs 时跳过本轮清理。
        """
        if models.list_apple_jobs(states=_APPLE_ACTIVE_JOB_STATES):
            logger.debug("存在在途 Apple 任务，跳过缓存清理")
            return 0
        settings = _apple_settings()
        cache_dir = resolve_cache_dir(settings)
        if not cache_dir.is_dir():
            return 0
        cutoff = (now if now is not None else time.time()) - days * 86400
        removed = 0
        for p in cache_dir.rglob("*"):
            if not p.is_file():
                continue
            try:
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except OSError:
                continue
        # 顺手清理空目录
        for d in sorted([x for x in cache_dir.rglob("*") if x.is_dir()],
                        key=lambda x: len(str(x)), reverse=True):
            try:
                d.rmdir()
            except OSError:
                pass
        if removed:
            logger.info("Apple 缓存清理完成：删除 %d 个过期文件", removed)
        return removed
