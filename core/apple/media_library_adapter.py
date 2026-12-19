"""Apple 媒体库歌单适配器（0.11.0 需求 3 / R3-5、R3-6）

与 ``playlist_adapter.ApplePlaylistAdapter`` 的分工：

- ``ApplePlaylistAdapter``：**目录歌单**（``pl.`` 前缀），走 ``GET /playlists/{id}``，
  用于用户添加的公开/分享歌单，已有实现不可复用；
- 本模块：**媒体库歌单**（``p.`` 前缀），走 ``GET /apple-library/playlists/{id}/tracks``，
  数据来源是桥接侧缓存，需先触发同步再读。

输出沿用既有歌单详情形状 ``{"name","track_count","tracks":[...]}``，
**额外**输出 catalog 侧标识与歌单类型标记（R3-6 必存字段），
供歌单同步链路复用既有去重 / 排除 / 入队判定顺序（判定顺序不得改动）。
"""

import logging

logger = logging.getLogger(__name__)

# ``p.`` 媒体库 ID 的长度上限（方案 R3-6）：上游
# ``/apple-library/playlists/{playlist_id}/tracks`` 对超长 ID 直接返回 400。
# 刻意不复用 ``pl.`` 分支的 200——两者是不同的上游约束。
APPLE_LIBRARY_PLAYLIST_ID_MAX = 64

# 媒体库歌单类型（上游 AppleLibraryItem.playlist_kind）
# favorites：喜爱歌曲（不可删除且无 catalog 对应物）
# own：自建歌单；editorial：编辑精选；replay：年度回顾；shared：他人分享
PLAYLIST_KINDS = ("favorites", "own", "editorial", "replay", "shared")

# 无 catalog 对应物的类型（不可下载）
NO_CATALOG_KINDS = ("favorites",)


def is_library_playlist_id(value: str) -> bool:
    """是否为媒体库歌单 ID（``p.`` 前缀 + 至少 1 位主体 + 长度合规）"""
    text = str(value or "").strip()
    if not text.startswith("p.") or text.startswith("pl."):
        return False
    if len(text) <= 2:                     # 仅 "p." 无主体
        return False
    return len(text) <= APPLE_LIBRARY_PLAYLIST_ID_MAX


def catalog_ref_of(item: dict) -> str:
    """从上游媒体库条目取 catalog 侧标识（catalog_id 优先，其次 url）

    上游注释明确：``catalog_id`` 与 ``url`` 二者存在其一即代表该项有 catalog
    对应物，``url`` 可直接提交给 ``POST /downloads`` 下载。
    """
    if not isinstance(item, dict):
        return ""
    return str(item.get("catalog_id") or item.get("url") or "").strip()


def playlist_kind_of(item: dict) -> str:
    """从上游媒体库条目取歌单类型标记（非法值归一为 ``own``）"""
    if not isinstance(item, dict):
        return "own"
    kind = str(item.get("playlist_kind") or "").strip().lower()
    return kind if kind in PLAYLIST_KINDS else "own"


def has_catalog(item: dict) -> bool:
    """该项是否有 catalog 对应物（可下载）"""
    return bool(catalog_ref_of(item))


class AppleLibraryPlaylistAdapter:
    """媒体库歌单适配器：把媒体库缓存映射为既有歌单详情形状

    与 ``ApplePlaylistAdapter`` 接口兼容（``get_playlist_detail``），
    因此可直接传给 ``TaskManager._sync_playlist``，复用既有判定顺序。
    """

    def __init__(self, client, library_playlist_id: str,
                 name: str = "", catalog_ref: str = "",
                 playlist_kind: str = "own"):
        self.client = client
        self.library_playlist_id = str(library_playlist_id or "")
        self.name = str(name or "")
        self.catalog_ref = str(catalog_ref or "")
        self.playlist_kind = playlist_kind if playlist_kind in PLAYLIST_KINDS else "own"

    # ------------------------------------------------------------------
    # R3-6 必存字段
    # ------------------------------------------------------------------
    @property
    def external_id(self) -> str:
        """媒体库侧 ``p.`` ID（playlists.external_id，「已添加」判定键）"""
        return self.library_playlist_id

    @property
    def downloadable(self) -> bool:
        """是否可下载（无 catalog 对应物的类型不可下载）"""
        return bool(self.catalog_ref) and self.playlist_kind not in NO_CATALOG_KINDS

    def get_playlist_detail(self, playlist_id=None, limit: int | None = None) -> dict:
        """读媒体库歌单曲目，映射为 ``{name, track_count, tracks}``

        曲目字段与 ``ApplePlaylistAdapter`` 对齐：``id / name / artists /
        album / url / fee``，其中 ``url`` 取曲目自身的 catalog 下载链接
        （媒体库曲目条目带 ``url`` 时可直接提交下载）。

        无 catalog 对应物的歌单（favorites 类）返回空曲目——调用方据
        ``downloadable`` 给出可区分提示，不得静默入库为可下载歌单。
        """
        if not self.downloadable:
            logger.info("媒体库歌单 %s 无 catalog 对应物（kind=%s），不读取曲目",
                        self.library_playlist_id, self.playlist_kind)
            return {"name": self.name or self.library_playlist_id,
                    "track_count": 0, "tracks": []}

        data = self.client.apple_library_playlist_tracks(self.library_playlist_id) or {}
        raw_tracks = data.get("items")
        tracks_in = raw_tracks if isinstance(raw_tracks, list) else []
        mapped = []
        for t in tracks_in:
            if not isinstance(t, dict):
                continue
            # 上游契约：catalog_id 缺失时 url 也必然缺失（"absent with
            # catalog_id"），即该曲目不在目录中、无法下载。故以 catalog_id
            # 是否存在作为唯一可下载判据——仅有 song_id（媒体库内部 ID）
            # 的曲目不能提交下载，必须跳过。
            catalog_id = str(t.get("catalog_id") or "").strip()
            url = str(t.get("url") or "")
            if not catalog_id:
                logger.warning("媒体库歌单 %s 存在无 catalog_id 的曲目，已跳过: %r",
                               self.library_playlist_id, t.get("name"))
                continue
            tid = catalog_id
            mapped.append({
                "id": tid,
                "name": str(t.get("name") or ""),
                "artists": str(t.get("artist_name") or ""),
                "album": str(t.get("album_name") or ""),
                "url": url,
                "fee": 0,
            })
        if isinstance(limit, int) and limit > 0:
            mapped = mapped[:limit]
        try:
            track_count = int(data.get("total") or len(tracks_in))
        except (TypeError, ValueError):
            track_count = len(tracks_in)
        return {
            "name": self.name or self.library_playlist_id,
            "track_count": track_count,
            "tracks": mapped,
        }
