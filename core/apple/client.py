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
    # 配置
    # ------------------------------------------------------------------
    def get_config(self) -> dict:
        return self._request("GET", "/config")[1] or {}

    def put_config(self, patch: dict) -> dict:
        return self._request("PUT", "/config", json_body=patch)[1] or {}
