"""导入批次数据访问（import_batches / import_items）。

所有写操作走 ``models.db_conn(write=True)``，时间字段格式与现有表一致。
"""

import json
from datetime import datetime

import models
from models import db_conn

_BATCH_COLS = (
    "id", "name", "source_type", "source_ref", "platform", "playlist_id",
    "status", "total", "matched_count", "confirm_count", "notfound_count",
    "enqueued_count", "error_msg", "created_at", "updated_at",
)
_ITEM_COLS = (
    "id", "batch_id", "seq", "title", "artist", "album", "duration",
    "status", "score", "reason", "selected_json", "candidates_json",
    "task_pk", "error_msg", "created_at", "updated_at",
)
_BATCH_UPDATABLE = frozenset(_BATCH_COLS) - {"id", "created_at"}
_ITEM_UPDATABLE = frozenset(_ITEM_COLS) - {"id", "batch_id", "created_at"}

# 计入批次统计的条目状态
_COUNTED = ("matched", "needs_confirm", "not_found", "enqueued", "skipped", "failed")


def _now() -> str:
    return datetime.now().strftime(models._DT_FMT)


def _batch_row(row) -> dict | None:
    return dict(row) if row is not None else None


def _decode_item(row) -> dict | None:
    if row is None:
        return None
    d = dict(row)
    try:
        cands = json.loads(d.get("candidates_json") or "[]")
    except (TypeError, ValueError):
        cands = []
    d["candidates"] = cands if isinstance(cands, list) else []
    try:
        sel = json.loads(d.get("selected_json") or "null")
    except (TypeError, ValueError):
        sel = None
    d["selected"] = sel if isinstance(sel, dict) else None
    return d


def create_batch(name: str, source_type: str, source_ref: str,
                 platform: str, rows: list[dict]) -> int:
    """创建批次、虚拟歌单（type=import, enabled=0）与全部条目，返回批次 ID。"""
    now = _now()
    pl_name = f"导入：{name}"[:200]
    with db_conn(write=True) as conn:
        max_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM playlists").fetchone()[0]
        pid = int(max_id) + 1
        pl = models.Playlist(
            id=pid, platform=platform, name=pl_name, type="import",
            enabled=False, limit_count=0, track_count=0,
            created_at=datetime.now(), account_id=None,
            external_id=None, catalog_ref=None,
        )
        models.insert_playlist(conn, pl)
        cur = conn.execute(
            "INSERT INTO import_batches (name, source_type, source_ref, platform, "
            "playlist_id, status, total, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'pending', ?, ?, ?)",
            (name, source_type, str(source_ref or "")[:500], platform, pid,
             len(rows), now, now),
        )
        batch_id = cur.lastrowid
        for seq, r in enumerate(rows):
            conn.execute(
                "INSERT INTO import_items (batch_id, seq, title, artist, album, "
                "duration, status, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?)",
                (batch_id, seq, str(r.get("title") or "")[:300],
                 str(r.get("artist") or "")[:300], str(r.get("album") or "")[:300],
                 int(r.get("duration") or 0), now, now),
            )
    return batch_id


def get_batch(batch_id: int) -> dict | None:
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM import_batches WHERE id = ?", (batch_id,)).fetchone()
    return _batch_row(row)


def list_batches(limit: int = 100) -> list[dict]:
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM import_batches ORDER BY id DESC LIMIT ?", (int(limit),)
        ).fetchall()
    return [dict(r) for r in rows]


def next_pending_batch() -> dict | None:
    with db_conn() as conn:
        row = conn.execute(
            "SELECT * FROM import_batches WHERE status IN ('pending', 'matching') "
            "ORDER BY id LIMIT 1"
        ).fetchone()
    return _batch_row(row)


def update_batch(batch_id: int, **fields) -> None:
    if not fields:
        return
    cols = []
    params = []
    for k, v in fields.items():
        if k not in _BATCH_UPDATABLE:
            raise ValueError(f"import_batches 不支持更新列: {k}")
        cols.append(f'"{k}" = ?')
        params.append(v)
    cols.append('"updated_at" = ?')
    params.append(_now())
    params.append(batch_id)
    with db_conn(write=True) as conn:
        conn.execute(f"UPDATE import_batches SET {', '.join(cols)} WHERE id = ?", params)


def list_items(batch_id: int) -> list[dict]:
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM import_items WHERE batch_id = ? ORDER BY seq, id", (batch_id,)
        ).fetchall()
    return [_decode_item(r) for r in rows]


def get_item(item_id: int) -> dict | None:
    with db_conn() as conn:
        row = conn.execute("SELECT * FROM import_items WHERE id = ?", (item_id,)).fetchone()
    return _decode_item(row)


def update_item(item_id: int, **fields) -> None:
    if not fields:
        return
    cols = []
    params = []
    for k, v in fields.items():
        if k not in _ITEM_UPDATABLE:
            raise ValueError(f"import_items 不支持更新列: {k}")
        cols.append(f'"{k}" = ?')
        params.append(v)
    cols.append('"updated_at" = ?')
    params.append(_now())
    params.append(item_id)
    with db_conn(write=True) as conn:
        conn.execute(f"UPDATE import_items SET {', '.join(cols)} WHERE id = ?", params)


def recount_batch(batch_id: int) -> dict:
    """按条目状态重算批次统计并落库。"""
    with db_conn(write=True) as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM import_items WHERE batch_id = ? GROUP BY status",
            (batch_id,),
        ).fetchall()
        counts = {r["status"]: int(r["n"]) for r in rows}
        conn.execute(
            "UPDATE import_batches SET matched_count = ?, confirm_count = ?, "
            "notfound_count = ?, enqueued_count = ?, updated_at = ? WHERE id = ?",
            (counts.get("matched", 0), counts.get("needs_confirm", 0),
             counts.get("not_found", 0), counts.get("enqueued", 0), _now(), batch_id),
        )
    return counts


def delete_batch(batch_id: int) -> bool:
    """删除批次、其全部条目与对应的虚拟歌单（不动已下载歌曲记录与文件）。"""
    with db_conn(write=True) as conn:
        row = conn.execute("SELECT playlist_id FROM import_batches WHERE id = ?",
                           (batch_id,)).fetchone()
        if row is None:
            return False
        conn.execute("DELETE FROM import_items WHERE batch_id = ?", (batch_id,))
        conn.execute("DELETE FROM import_batches WHERE id = ?", (batch_id,))
        pid = row["playlist_id"]
        if pid is not None:
            conn.execute("DELETE FROM playlists WHERE id = ? AND type = 'import'", (pid,))
    return True
