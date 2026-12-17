"""Apple 歌单同步适配器：把 AMDL GET /playlists/{id} 映射为既有歌单详情形状。

输出 ``{"name","track_count","tracks":[{id,name,artists,fee:0}]}``，供
TaskManager._sync_playlist 复用既有去重/排除/入队判定顺序（不改顺序）。
"""

import logging

logger = logging.getLogger(__name__)


class ApplePlaylistAdapter:
    def __init__(self, client, external_id: str, storefront: str | None = None):
        self.client = client
        self.external_id = str(external_id or "")
        self.storefront = (storefront or None)

    def get_playlist_detail(self, playlist_id=None, limit: int | None = None) -> dict:
        pid = self.external_id or str(playlist_id or "")
        data = self.client.playlist(pid, storefront=self.storefront) or {}
        raw_tracks = data.get("tracks")
        tracks_in = raw_tracks if isinstance(raw_tracks, list) else []
        mapped = []
        for t in tracks_in:
            if not isinstance(t, dict):
                continue
            tid = t.get("id")
            mapped.append({
                "id": str(tid) if tid is not None else "",
                "name": str(t.get("name") or ""),
                "artists": str(t.get("artist_name") or ""),
                "album": str(t.get("album_name") or data.get("title") or ""),
                "url": str(t.get("url") or ""),
                "fee": 0,
            })
        if isinstance(limit, int) and limit > 0:
            mapped = mapped[:limit]
        try:
            track_count = int(data.get("track_count") or len(tracks_in))
        except (TypeError, ValueError):
            track_count = len(tracks_in)
        return {
            "name": str(data.get("title") or ""),
            "track_count": track_count,
            "tracks": mapped,
        }
