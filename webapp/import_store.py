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
    "task_pk", "error_msg", "prev_status", "created_at", "updated_at",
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
        # 虚拟歌单主键走「基线 + 冲突循环」，不再用 MAX(id)+1，避免与真实歌单
        # 抢占号段及并发创建批次时撞主键
        pid = models.allocate_import_playlist_id(conn)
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


def list_pending_ids(batch_id: int) -> list[int]:
    """只取待匹配条目的 id（不读 JSON 列），供后台匹配循环每轮扫描用。

    匹配循环随后会逐条 ``get_item`` 重读完整行；此处若用 ``list_items`` 会
    每轮全量读 + 逐行解码 candidates_json / selected_json，5000 条批次时
    额外产生 5000×(1+N) 次 JSON 解析。
    """
    with db_conn() as conn:
        rows = conn.execute(
            "SELECT id FROM import_items WHERE batch_id = ? AND status = 'pending' "
            "ORDER BY seq, id",
            (batch_id,),
        ).fetchall()
    return [int(r["id"]) for r in rows]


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


def batch_stats(batch_ids: list[int]) -> dict[int, dict]:
    """按批次汇总：各匹配状态计数与已下载（无损/非无损）、失败、进行中数量。"""
    from core import audio_identity
    out: dict[int, dict] = {
        int(bid): {"pending": 0, "needs_confirm": 0, "matched": 0, "not_found": 0,
                   "skipped": 0, "enqueued": 0, "lossless": 0, "lossy": 0,
                   "missing": 0, "failed": 0, "active": 0}
        for bid in batch_ids
    }
    if not batch_ids:
        return out
    # 必须按 batch_id 过滤：否则 LEFT JOIN 会扫全表
    # import_items × download_tasks × songs 后再在 Python 里按批次筛
    rows = []
    ids = [int(b) for b in batch_ids]
    with db_conn() as conn:
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            marks = ", ".join("?" * len(chunk))
            rows.extend(conn.execute(
                "SELECT i.batch_id, i.status AS item_status, t.status AS task_status, "
                "s.quality AS quality FROM import_items i "
                "LEFT JOIN download_tasks t ON t.pk = i.task_pk "
                "LEFT JOIN songs s ON s.id = t.song_id AND s.platform = t.platform "
                " AND s.status = 'success' "
                f"WHERE i.batch_id IN ({marks})",
                chunk,
            ).fetchall())
    for r in rows:
        bid = int(r["batch_id"])
        st = out.get(bid)
        if st is None:
            continue
        ist = str(r["item_status"] or "")
        if ist in st:
            st[ist] += 1
        tst = str(r["task_status"] or "")
        if tst == "done":
            if r["quality"] is None:
                # 任务完成但 songs 表里已没有对应成功记录
                st["missing"] += 1
            elif audio_identity.is_lossless(r["quality"]):
                st["lossless"] += 1
            else:
                st["lossy"] += 1
        elif tst == "failed":
            st["failed"] += 1
        elif tst in models.ACTIVE_TASK_STATUSES:
            st["active"] += 1
    return out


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
