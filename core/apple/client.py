"""AMDL HTTP API 客户端（纯 HTTP，不 import Flask / 数据库）。

接口契约：AMDL OpenAPI 2.3.0，统一前缀 /api/v1；错误统一为
``{"error":{"code","message","details"}}``；客户端按 ``code`` 分支。
"""

import logging
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)


class AmdlError(Exception):
    """AMDL 请求错误（HTTP 非 2xx 或连接/超时失败）。

    code        AMDL 稳定错误码（连接失败为 ``connection_error`` / ``upstream_timeout``）
    status      HTTP 状态码；连接层失败为 0
    message     人类可读说明
    details     错误信封 details（可能含 results / keys / supported_storefronts 等）
    retry_after Retry-After 秒数（429 时）
    payload     响应 JSON 原文（若可解析），用于 422/500 批量结果回读
    """

    def __init__(self, code: str, status: int = 0, message: str = "",
                 details=None, retry_after=None, payload=None):
        super().__init__(f"{code} (HTTP {status}): {message}")
        self.code = str(code or "unknown_error")
        self.status = int(status or 0)
        self.message = str(message or "")
        self.details = details
        self.retry_after = retry_after
        self.payload = payload

    def results(self) -> list:
        """批量提交失败（422/500）时回传的逐 URL 结果列表。"""
        for src in (self.details, self.payload):
            if isinstance(src, dict):
                res = src.get("results")
                if isinstance(res, list):
                    return res
        return []


class AmdlClient:
    """AMDL REST 客户端（单实例非线程共享：requests.Session 不保证线程安全）。"""

    def __init__(self, base_url: str, timeout: float = 20.0):
        self.base_url = str(base_url or "").rstrip("/")
        self.timeout = float(timeout or 20.0)
        self.session = requests.Session()
        # 本机 127.0.0.1 直连，忽略环境代理（测试/容器代理常拦住 localhost）
        self.session.trust_env = False

    # ------------------------------------------------------------------
    # 底层请求
    # ------------------------------------------------------------------
    def _url(self, path: str) -> str:
        if path.startswith("/api/v1"):
            return self.base_url + path
        return self.base_url + "/api/v1" + path

    @staticmethod
    def _retry_after(resp) -> int | None:
        raw = resp.headers.get("Retry-After")
        if raw is None:
            return None
        try:
            return max(0, int(float(str(raw).strip())))
        except (TypeError, ValueError):
            return None

    def _request(self, method: str, path: str, *, params: dict | None = None,
                 json_body=None, timeout: float | None = None,
                 allow_status: tuple = (), raw_path: bool = False):
        url = (self.base_url + path) if raw_path else self._url(path)
        to = self.timeout if timeout is None else float(timeout)
        kwargs = {"timeout": to}
        if params:
            kwargs["params"] = {k: v for k, v in params.items() if v is not None}
        if json_body is not None:
            kwargs["json"] = json_body
        try:
            resp = self.session.request(method, url, **kwargs)
        except requests.Timeout as e:
            raise AmdlError("upstream_timeout", 0, str(e)) from e
        except requests.RequestException as e:
            raise AmdlError("connection_error", 0, str(e)) from e

        status = resp.status_code
        body = None
        if status != 204:
            try:
                body = resp.json()
            except ValueError:
                body = None

        if status >= 400 and status not in allow_status:
            err = body.get("error") if isinstance(body, dict) else None
            if isinstance(err, dict):
                code = err.get("code") or "unknown_error"
                msg = err.get("message") or resp.text or ""
                details = err.get("details")
            else:
                code = "http_error"
                msg = resp.text or f"HTTP {status}"
                details = None
            raise AmdlError(code, status, msg, details,
                            retry_after=self._retry_after(resp), payload=body)
        return status, body

    # ------------------------------------------------------------------
    # 系统 / 包装器 / 账号
    # ------------------------------------------------------------------
    def health(self) -> dict:
        """GET /health；503 返回其特殊体 status=degraded（不抛异常）。"""
        status, body = self._request("GET", "/health", timeout=min(self.timeout, 3.0),
                                     allow_status=(503,))
        if isinstance(body, dict) and body.get("status"):
            return body
        return {"status": "ok" if status == 200 else "degraded"}

    def system(self) -> dict:
        return self._request("GET", "/system")[1] or {}

    def restart(self) -> dict:
        """POST /system/restart（202，原地重启）；调用方随后轮询 /config 或 /health 等待恢复。"""
        return self._request("POST", "/system/restart")[1] or {}

    def wrapper_status(self) -> dict:
        return self._request("GET", "/wrapper/status")[1] or {}

    def accounts(self) -> list:
        body = self._request("GET", "/accounts")[1] or {}
        accounts = body.get("accounts") if isinstance(body, dict) else []
        return accounts if isinstance(accounts, list) else []

    def login(self, username: str, password: str) -> dict:
        return self._request(
            "POST", "/wrapper/login",
            json_body={"username": username, "password": password},
            timeout=max(self.timeout, 60.0),
        )[1] or {}

    def twofa(self, login_id: str, code: str) -> dict:
        lid = quote(str(login_id), safe="")
        return self._request(
            "POST", f"/wrapper/login/{lid}/2fa",
            json_body={"two_step_code": code},
            timeout=max(self.timeout, 60.0),
        )[1] or {}

    def logout(self, payload: dict) -> dict:
        return self._request("POST", "/wrapper/logout", json_body=payload)[1] or {}

    def patch_account(self, account_id, **fields) -> dict:
        """PATCH /accounts/{id}：仅 enabled / position（其余字段会被 AMDL 400 拒绝）。"""
        aid = quote(str(account_id), safe="")
        body = {k: v for k, v in fields.items() if k in ("enabled", "position")}
        if not body:
            raise ValueError("patch_account 仅支持 enabled / position")
        return self._request("PATCH", f"/accounts/{aid}", json_body=body)[1] or {}

    def delete_account(self, account_id) -> None:
        """DELETE /accounts/{id}：AMDL 登出并删除账号行（库文件与缓存清理由 AMDL 负责）。"""
        aid = quote(str(account_id), safe="")
        self._request("DELETE", f"/accounts/{aid}")

    def account_subscription(self, account_id) -> dict:
        """GET /accounts/{id}/subscription：订阅状态（active/state/expires_at）。"""
        aid = quote(str(account_id), safe="")
        return self._request("GET", f"/accounts/{aid}/subscription")[1] or {}

    # ------------------------------------------------------------------
    # 目录元数据
    # ------------------------------------------------------------------
    def search(self, term: str, types=None, storefront: str | None = None,
               limit: int = 10, offset: int = 0) -> dict:
        if isinstance(types, (list, tuple)):
            types = ",".join(str(t) for t in types if t)
        params = {
            "term": term,
            "types": types or None,
            "storefront": storefront or None,
            "limit": int(limit),
            "offset": int(offset),
        }
        return self._request("GET", "/search", params=params,
                             timeout=min(self.timeout, 10.0))[1] or {}

    def lookup(self, url: str) -> dict:
        return self._request("POST", "/lookup", json_body={"url": url})[1] or {}

    def artist_albums(self, artist_id: str, storefront: str | None = None,
                      include: str | None = None, limit: int = 25,
                      offset: int = 0) -> dict:
        aid = quote(str(artist_id), safe="")
        params = {"storefront": storefront or None, "include": include,
                  "limit": int(limit), "offset": int(offset)}
        return self._request("GET", f"/artists/{aid}/albums", params=params,
                             timeout=min(self.timeout, 10.0))[1] or {}

    def album(self, album_id: str, storefront: str | None = None) -> dict:
        aid = quote(str(album_id), safe="")
        params = {"storefront": storefront or None}
        return self._request("GET", f"/albums/{aid}", params=params)[1] or {}

    def playlist(self, playlist_id: str, storefront: str | None = None) -> dict:
        pid = quote(str(playlist_id), safe="")
        params = {"storefront": storefront or None}
        return self._request("GET", f"/playlists/{pid}", params=params)[1] or {}

    def quality(self, url: str) -> dict:
        return self._request("POST", "/quality", json_body={"url": url})[1] or {}

    # ------------------------------------------------------------------
    # 下载作业
    # ------------------------------------------------------------------
    def create_downloads(self, urls: list, overrides: dict | None = None,
                         include: str | None = None) -> dict:
        body: dict = {"urls": list(urls)}
        if overrides:
            body["overrides"] = overrides
        if include:
            body["include"] = include
        return self._request("POST", "/downloads", json_body=body)[1] or {}

    def list_downloads(self, **params) -> dict:
        return self._request("GET", "/downloads", params=params)[1] or {}

    def get_download(self, job_id: str) -> dict:
        jid = quote(str(job_id), safe="")
        return self._request("GET", f"/downloads/{jid}")[1] or {}

    def cancel_download(self, job_id: str) -> dict:
        jid = quote(str(job_id), safe="")
        return self._request("POST", f"/downloads/{jid}/cancel")[1] or {}

    def retry_download(self, job_id: str) -> dict:
        jid = quote(str(job_id), safe="")
        return self._request("POST", f"/downloads/{jid}/retry",
                             allow_status=(409,))[1] or {}

    # ------------------------------------------------------------------
    # 库记录 / pending
    # ------------------------------------------------------------------
    @staticmethod
    def _lib_kind(kind: str) -> str:
        k = str(kind or "").strip().lower()
        if k in ("album", "albums"):
            return "albums"
        if k in ("playlist", "playlists"):
            return "playlists"
        return k

    def library_record(self, kind: str, rid: str) -> dict:
        k = self._lib_kind(kind)
        return self._request("GET", f"/library/{k}/{quote(str(rid), safe='.')}")[1] or {}

    def library_list(self, kind: str, **params) -> dict:
        """GET /library/albums|playlists（可按 q / state / flag 等过滤）。"""
        k = self._lib_kind(kind)
        return self._request("GET", f"/library/{k}", params=params)[1] or {}

    def library_pending(self, state: str | None = None) -> list:
        body = self._request("GET", "/library/pending",
                             params={"state": state or None})[1] or {}
        items = body.get("items") if isinstance(body, dict) else []
        return items if isinstance(items, list) else []

    def delete_library_record(self, kind: str, rid: str) -> None:
        k = self._lib_kind(kind)
        self._request("DELETE", f"/library/{k}/{quote(str(rid), safe='.')}")

    def reset_library_record(self, kind: str, rid: str, payload: dict) -> dict:
        k = self._lib_kind(kind)
        return self._request(
            "POST", f"/library/{k}/{quote(str(rid), safe='.')}/reset",
            json_body=payload,
        )[1] or {}

    def download_library_record(self, kind: str, rid: str, payload: dict | None = None) -> dict:
        k = self._lib_kind(kind)
        return self._request(
            "POST", f"/library/{k}/{quote(str(rid), safe='.')}/download",
            json_body=payload or {},
        )[1] or {}

    def pause_library_record(self, kind: str, rid: str) -> dict:
        k = self._lib_kind(kind)
        return self._request(
            "POST", f"/library/{k}/{quote(str(rid), safe='.')}/pause")[1] or {}

    def resume_library_record(self, kind: str, rid: str) -> dict:
        k = self._lib_kind(kind)
        return self._request(
            "POST", f"/library/{k}/{quote(str(rid), safe='.')}/resume")[1] or {}

    def delete_library_pending(self, pending_id) -> None:
        self._request("DELETE", f"/library/pending/{int(pending_id)}")

    def retry_library_pending(self, pending_id) -> dict:
        return self._request(
            "POST", f"/library/pending/{int(pending_id)}/retry")[1] or {}

    def library_check(self, payload: dict | None = None) -> dict:
        return self._request("POST", "/library/check",
                             json_body=payload or {})[1] or {}

    # ------------------------------------------------------------------
    # Apple 媒体库（0.11.0 需求 3 / R3-5）
    # ------------------------------------------------------------------
    # 注意：以下方法指向**用户媒体库缓存**（/apple-library/*），
    # 与上面 library_* 系列（/library/*，下载记录库）是两套不同资源，
    # 不可互相复用（方案 R3-5 明确禁止）。
    def apple_library_status(self) -> dict:
        """GET /apple-library/status：各账号媒体库可读性、同步进度与计数

        不发起 Apple 请求（纯读缓存状态）。state 为 running 时应每 2s 轮询。
        """
        return self._request("GET", "/apple-library/status")[1] or {}

    def sync_apple_library(self, mode: str = "full",
                           account: str | None = None,
                           allow_conflict: bool = True) -> dict:
        """POST /apple-library/sync：触发媒体库缓存同步（后台执行，立即返回）

        Args:
            mode: full（默认，读全部页并移除已离开库的条目）/ incremental
            account: Account.id；None 表示默认账号
            allow_conflict: True 时把 409（同步进行中）作为可读结果返回，
                不抛异常——调用方据此给出「同步进行中」提示而非重试

        Returns:
            AppleLibraryAccountStatus 形状的 dict（含 current.id 即本次同步 id）
        """
        body: dict = {"mode": mode if mode in ("full", "incremental") else "full"}
        if account:
            body["account"] = str(account)
        status, payload = self._request(
            "POST", "/apple-library/sync", json_body=body,
            allow_status=(409,) if allow_conflict else ())
        if status == 409:
            # 冲突：上游带 details.sync_id，转换为可读结果
            err = payload.get("error") if isinstance(payload, dict) else None
            details = err.get("details") if isinstance(err, dict) else None
            return {"conflict": True,
                    "sync_id": (details or {}).get("sync_id") if isinstance(details, dict) else None,
                    "msg": (err or {}).get("message") if isinstance(err, dict) else "同步进行中"}
        return payload or {}

    def list_apple_library(self, kind: str = "playlists", **params) -> dict:
        """GET /apple-library/{kind}：列出一个媒体库种类（分页）

        kind: albums / songs / playlists / artists
        参数：sort（added/name/artist）、order（asc/desc）、q、limit（≤200）、offset

        返回 ``AppleLibraryPage``：``{kind, items, total, offset, synced_at?}``。
        首次 full sync 完成前 items 为空且无 synced_at（调用方需区分
        「尚未同步」与「同步后为空」，方案 4.3）。
        """
        k = str(kind or "playlists").strip().lower()
        if k not in ("albums", "songs", "playlists", "artists"):
            k = "playlists"
        query = {key: val for key, val in params.items() if val is not None}
        return self._request("GET", f"/apple-library/{k}", params=query)[1] or {}

    def apple_library_playlist_tracks(self, playlist_id: str) -> dict:
        """GET /apple-library/playlists/{id}/tracks：读媒体库歌单曲目（缓存）

        ``playlist_id`` 必须是媒体库侧 ``p.`` 前缀 ID（不是目录侧 ``pl.``），
        且上游对超长 ID 直接返回 400（方案 R3-6 的 64 字符上限来源）。

        返回 ``AppleLibraryTracks``：``{playlist_id, items, total, read_at?}``。
        """
        pid = quote(str(playlist_id), safe="")
        return self._request("GET", f"/apple-library/playlists/{pid}/tracks")[1] or {}

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------
    def get_config(self) -> dict:
        return self._request("GET", "/config")[1] or {}

    def put_config(self, patch: dict) -> dict:
        return self._request("PUT", "/config", json_body=patch)[1] or {}
