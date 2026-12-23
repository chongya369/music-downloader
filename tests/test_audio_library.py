"""音频库扫描分组与回收站操作测试（core/audio_library + webapp/library）。"""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import models  # noqa: E402
from core import audio_library as al  # noqa: E402


def make_probe(table: dict):
    """table: {文件名: (title, artist, quality, rank)}"""
    def _probe(p: Path):
        p = Path(p)
        t, a, q, r = table.get(p.name, ("", "", "", 0))
        return {
            "path": str(p), "name": p.name, "ext": p.suffix.lower(),
            "size": p.stat().st_size, "mtime": p.stat().st_mtime,
            "title": t, "artist": a, "album": "", "duration": 1.0,
            "bitrate": 0, "sample_rate": 0, "bits": 0,
            "quality": q, "quality_rank": r,
            "source": "tag" if t else "",
        }
    return _probe


class ScanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        (self.base / "a").mkdir()
        (self.base / "b").mkdir()
        (self.base / al.RECYCLE_DIRNAME / "20260101-000000").mkdir(parents=True)
        # a/晴天.flac 与 b/晴天(副本).flac 内容完全相同
        (self.base / "a" / "晴天.flac").write_bytes(b"FLACDATA-1")
        (self.base / "b" / "晴天(副本).flac").write_bytes(b"FLACDATA-1")
        # 同曲 320K mp3，内容不同
        (self.base / "a" / "晴天.mp3").write_bytes(b"MP3DATA-320")
        # 不同歌曲，但内容与 mp3 相同大小、不同内容
        (self.base / "b" / "七里香.mp3").write_bytes(b"OTHER-320")
        # 回收站内的文件应被忽略
        (self.base / al.RECYCLE_DIRNAME / "20260101-000000" / "x.flac").write_bytes(b"FLACDATA-1")
        self.table = {
            "晴天.flac": ("晴天", "周杰伦", "lossless", 4),
            "晴天(副本).flac": ("晴天", "周杰伦", "lossless", 4),
            "晴天.mp3": ("晴天", "周杰伦", "exhigh", 3),
            "七里香.mp3": ("七里香", "周杰伦", "exhigh", 3),
        }

    def tearDown(self):
        self.tmp.cleanup()

    def test_exact_and_version_groups(self):
        res = al.scan_directory(self.base, probe=make_probe(self.table))
        self.assertEqual(res["total_files"], 4)  # 回收站里的不算
        self.assertEqual(len(res["exact_groups"]), 1)
        exact = res["exact_groups"][0]
        self.assertEqual(len(exact["files"]), 2)
        self.assertEqual(sum(1 for f in exact["files"] if f["recommended"]), 1)
        self.assertEqual(exact["wasted_bytes"], len(b"FLACDATA-1"))
        # 同曲不同版本：flac 与 mp3 一组，保留 flac；七里香不进来
        self.assertEqual(len(res["version_groups"]), 1)
        grp = res["version_groups"][0]
        names = sorted(Path(f["path"]).name for f in grp["files"])
        self.assertEqual(names, ["晴天.flac", "晴天.mp3"])
        keep = Path(grp["recommended_path"]).name
        self.assertEqual(keep, "晴天.flac")
        self.assertFalse(any(f["recommended"] for f in grp["files"] if f["name"] == "晴天.mp3"))

    def test_live_version_not_grouped_with_studio(self):
        self.table["晴天 (Live).flac"] = ("晴天 (Live)", "周杰伦", "lossless", 4)
        (self.base / "b" / "晴天 (Live).flac").write_bytes(b"LIVEFLAC")
        res = al.scan_directory(self.base, probe=make_probe(self.table))
        ver = res["version_groups"][0]
        names = sorted(Path(f["path"]).name for f in ver["files"])
        self.assertEqual(names, ["晴天.flac", "晴天.mp3"])

    def test_no_artist_files_not_grouped(self):
        """同名、均无歌手标签、内容不同的两个文件不得进入 version_groups

        与 same_track 口径对齐：歌手缺失即无法确认归属，UI 上「保留此份并合并
        其余」会把其中一份移入回收站，属静默数据损失。
        """
        (self.base / "a" / "无名.mp3").write_bytes(b"AAA-1")
        (self.base / "b" / "无名.mp3").write_bytes(b"BBB-2-DIFFERENT")
        self.table["无名.mp3"] = ("无名", "", "exhigh", 3)
        res = al.scan_directory(self.base, probe=make_probe(self.table))
        for g in res["version_groups"]:
            names = {Path(f["path"]).name for f in g["files"]}
            self.assertNotIn("无名.mp3", names)
        # 内容不同，也不应被当成完全重复
        for g in res["exact_groups"]:
            names = {Path(f["path"]).name for f in g["files"]}
            self.assertNotIn("无名.mp3", names)


class LibraryOpsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        models.init_db(None, str(self.tmpdir / "test.db"))
        self.base = (self.tmpdir / "downloads").resolve()
        self.base.mkdir(parents=True, exist_ok=True)
        import library as lib
        self.lib = lib
        models.Setting.set("output_dir", str(self.base))

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, rel, data=b"x" * 100):
        p = self.base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def _song(self, sid, path, size=100, quality="exhigh"):
        with models.db_conn(write=True) as conn:
            conn.execute(
                "INSERT INTO songs (id, platform, name, artists, quality, file_path, file_size, status) "
                "VALUES (?, 'qq', '晴天', '周杰伦', ?, ?, ?, 'success')",
                (sid, quality, str(path), size),
            )

    def _song_path(self, sid):
        with models.db_conn() as conn:
            row = conn.execute("SELECT file_path FROM songs WHERE id = ?", (sid,)).fetchone()
        return row["file_path"] if row else None

    def test_quarantine_moves_file_and_keeps_record_valid(self):
        f = self._write("a.flac", b"A" * 10)
        self._song("1", f, 10, "lossless")
        res = self.lib.quarantine([str(f)])
        self.assertEqual(len(res["moved"]), 1)
        self.assertEqual(res["records_updated"], 1)
        self.assertFalse(f.exists())
        new_path = self._song_path("1")
        self.assertTrue(Path(new_path).exists())
        self.assertIn("_recycle", new_path.replace("\\", "/"))
        # 回收站还原回原位置，记录同步改回
        r = self.lib.restore([new_path])
        self.assertEqual(len(r["restored"]), 1)
        self.assertTrue(f.exists())
        self.assertEqual(Path(self._song_path("1")).resolve(), f.resolve())

    def test_merge_points_records_to_keeper(self):
        keep = self._write("a/晴天.flac", b"F" * 20)
        dup = self._write("b/晴天.mp3", b"M" * 10)
        self._song("2", dup, 10, "exhigh")
        res = self.lib.quarantine([str(dup), str(keep)], keeper=str(keep))
        # keep 自身不应被移动
        self.assertTrue(keep.exists())
        self.assertEqual(len(res["moved"]), 1)
        self.assertEqual(Path(self._song_path("2")).resolve(), keep.resolve())
        with models.db_conn() as conn:
            row = conn.execute("SELECT file_size FROM songs WHERE id = '2'").fetchone()
        self.assertEqual(row["file_size"], 20)

    def test_quarantine_refuses_outside_output_dir(self):
        outside = self.tmpdir / "outside.flac"
        outside.write_bytes(b"Z" * 5)
        res = self.lib.quarantine([str(outside)])
        self.assertEqual(res["moved"], [])
        self.assertEqual(len(res["failed"]), 1)
        self.assertTrue(outside.exists())

    def test_delete_permanent_removes_file_and_record(self):
        f = self._write("a.mp3", b"1" * 8)
        self._song("3", f, 8)
        res = self.lib.delete_permanent([str(f)])
        self.assertEqual(len(res["deleted"]), 1)
        self.assertEqual(res["records_deleted"], 1)
        self.assertFalse(f.exists())
        self.assertIsNone(self._song_path("3"))

    def test_empty_trash_clears_files(self):
        f = self._write("a.flac", b"A" * 10)
        self._song("4", f, 10, "lossless")
        self.lib.quarantine([str(f)])
        trash = self.lib.list_trash()
        self.assertEqual(trash["total"], 1)
        res = self.lib.empty_trash()
        self.assertEqual(res["deleted"], 1)
        self.assertEqual(self.lib.list_trash()["total"], 0)
        self.assertIsNone(self._song_path("4"))


if __name__ == "__main__":
    unittest.main()
