"""音频库扫描与重复分组（纯函数 + 文件读取，不依赖数据库）。

分组口径：
- 内容完全重复（exact）：文件大小相同且 SHA-1 相同，属于同一份文件的多份拷贝；
- 同曲不同版本（version）：歌名主干 + 版本标记 + 歌手一致，但文件内容不同
  （例如 320K MP3 与无损 FLAC、现场版不会与录音室版归到一组）；
- 完全重复的多个文件在版本分组里只保留一个代表参与比较。

每个分组给出推荐保留项：音质档位高者优先，其次文件更大者，再次路径更短者。
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from core import audio_identity as ai

# 回收站目录：扫描时跳过，避免把刚隔离的文件又扫成重复
RECYCLE_DIRNAME = "_recycle"


def sha1_file(path, chunk_size: int = 1024 * 1024) -> str:
    h = hashlib.sha1()
    with open(path, "rb") as f:
        while True:
            buf = f.read(chunk_size)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def iter_audio_files(root, *, skip_dirs=(RECYCLE_DIRNAME,)) -> list[Path]:
    """递归列出 root 下的音频文件（跳过回收站等内部目录）。"""
    root = Path(root)
    skip = {d.lower() for d in skip_dirs}
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d.lower() not in skip and not d.startswith(".")]
        for fn in filenames:
            p = Path(dirpath) / fn
            if p.suffix.lower() in ai.AUDIO_EXTS and not fn.endswith(".part"):
                out.append(p)
    out.sort(key=lambda x: (x.suffix.lower(), str(x).lower()))
    return out


def _public_file(info: dict) -> dict:
    return {
        "path": info.get("path", ""),
        "name": info.get("name", ""),
        "rel": info.get("rel", ""),
        "ext": info.get("ext", ""),
        "size": int(info.get("size") or 0),
        "mtime": float(info.get("mtime") or 0),
        "title": info.get("title", ""),
        "artist": info.get("artist", ""),
        "album": info.get("album", ""),
        "duration": float(info.get("duration") or 0),
        "bitrate": int(info.get("bitrate") or 0),
        "sample_rate": int(info.get("sample_rate") or 0),
        "bits": int(info.get("bits") or 0),
        "quality": info.get("quality", ""),
        "quality_label": ai.quality_label(info.get("quality")),
        "quality_rank": int(info.get("quality_rank") or 0),
        "source": info.get("source", ""),
        "sha1": info.get("sha1", ""),
        "recommended": False,
    }


def _rank_key(f: dict):
    # 音质高者优先；同档取文件更大者；再取路径更短、字典序更小者，保证结果稳定
    return (-int(f.get("quality_rank") or 0), -int(f.get("size") or 0),
            len(f.get("path") or ""), str(f.get("path") or "").lower())


def _mark_recommended(files: list[dict]) -> None:
    if not files:
        return
    ordered = sorted(files, key=_rank_key)
    for f in files:
        f["recommended"] = False
    ordered[0]["recommended"] = True


def scan_directory(root, *, probe=None, hash_fn=None, skip_dirs=(RECYCLE_DIRNAME,)) -> dict:
    """扫描目录并返回重复分组结果。

    返回：
    {
      "root": 根目录,
      "total_files": 扫描到的音频文件数,
      "total_bytes": 总大小,
      "exact_groups": [分组...],      # 内容完全重复
      "version_groups": [分组...],    # 同曲不同版本
      "unreadable": 标签与文件名都识别不出曲名的文件数,
    }
    分组结构：{"key", "kind", "title", "artist", "album", "files", "recommended_path",
              "wasted_bytes"}，files 按推荐保留顺序排列。
    """
    root = Path(root)
    probe_fn = probe or ai.probe_file
    hash_impl = hash_fn or sha1_file
    files: list[dict] = []
    for p in iter_audio_files(root, skip_dirs=skip_dirs):
        try:
            info = probe_fn(p)
        except Exception:
            info = ai.probe_file(p) if probe_fn is not ai.probe_file else {}
        if not isinstance(info, dict):
            info = {}
        info["path"] = str(p)
        info["name"] = p.name
        info["ext"] = p.suffix.lower()
        info["rel"] = p.relative_to(root).as_posix() if p.is_relative_to(root) else p.name
        files.append(info)

    # 1) 内容完全重复：先按大小分桶，只有同大小的文件才算 SHA-1（省掉大量无谓读取）
    exact_groups: list[dict] = []
    exact_member: dict[str, int] = {}
    size_buckets: dict[int, list[dict]] = {}
    for f in files:
        if int(f.get("size") or 0) > 0:
            size_buckets.setdefault(int(f["size"]), []).append(f)
    for size, bucket in size_buckets.items():
        if len(bucket) < 2:
            continue
        by_hash: dict[str, list[dict]] = {}
        for f in bucket:
            try:
                h = hash_impl(f["path"])
            except OSError:
                continue
            f["sha1"] = h
            by_hash.setdefault(h, []).append(f)
        for h, group in by_hash.items():
            if len(group) < 2:
                continue
            pub = [_public_file(x) for x in group]
            _mark_recommended(pub)
            rec = next((x["path"] for x in pub if x["recommended"]), pub[0]["path"])
            gid = len(exact_groups)
            for x in group:
                exact_member[x["path"]] = gid
            first = pub[0]
            exact_groups.append({
                "key": f"exact:{h}",
                "kind": "exact",
                "title": first.get("title") or Path(first["path"]).stem,
                "artist": first.get("artist") or "",
                "album": first.get("album") or "",
                "files": pub,
                "recommended_path": rec,
                "wasted_bytes": sum(x["size"] for x in pub if not x["recommended"]),
            })

    # 2) 同曲不同版本：按曲目身份分组；完全重复的文件只留推荐项作代表
    buckets: dict[tuple, list[dict]] = {}
    for f in files:
        if not (f.get("title") or "").strip():
            continue
        gid = exact_member.get(f["path"])
        if gid is not None:
            grp = exact_groups[gid]
            rep = grp["recommended_path"]
            if f["path"] != rep:
                continue
        # 与 same_track 共用判定：歌手缺失（无标签文件）一律不进版本分组，
        # 否则同名不同歌会被归为一组，UI 上「保留此份并合并其余」造成静默数据损失
        sig = ai.group_key_or_none(f.get("title"), f.get("artist"))
        if sig is None:
            continue
        base, tags, artists = sig
        # 同一首歌可能因歌手顺序不同分成两组：用主干 + 版本标记 + 排序后的歌手串做键
        key = (base, tuple(sorted(tags)), tuple(sorted(artists)))
        buckets.setdefault(key, []).append(f)

    version_groups: list[dict] = []
    for key, group in buckets.items():
        if len(group) < 2:
            continue
        pub = [_public_file(x) for x in group]
        _mark_recommended(pub)
        pub.sort(key=lambda x: (not x["recommended"],) + _rank_key(x))
        first = pub[0]
        version_groups.append({
            "key": "ver:" + "|".join([key[0], ",".join(key[1]), ",".join(key[2])]),
            "kind": "version",
            "title": first.get("title") or "",
            "artist": first.get("artist") or "",
            "album": first.get("album") or "",
            "files": pub,
            "recommended_path": first["path"],
            "wasted_bytes": sum(x["size"] for x in pub if not x["recommended"]),
        })

    exact_groups.sort(key=lambda g: (-g["wasted_bytes"], g["key"]))
    version_groups.sort(key=lambda g: (-g["wasted_bytes"], g["key"]))
    unreadable = sum(1 for f in files if not f.get("source"))
    return {
        "root": str(root),
        "total_files": len(files),
        "total_bytes": sum(int(f.get("size") or 0) for f in files),
        "exact_groups": exact_groups,
        "version_groups": version_groups,
        "unreadable": unreadable,
    }
