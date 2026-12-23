"""全库音质体检与批量升级入队测试（临时 SQLite）。"""

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import models  # noqa: E402
import library as lib  # noqa: E402


class FakeTM:
    def __init__(self):
        self.enqueued = []

    def _enqueue(self, pk, priority=None):
        self.enqueued.append(pk)

    def create_task_and_enqueue(self, task, *, sid, platform):
        """与 TaskManager 同名公开方法等价（校验在途 + 落库 + 记录入队）。"""
        with models.db_conn(write=True) as conn:
            if models.find_active_task(sid, platform, conn=conn):
                return None
            pk = models.insert_task(conn, task)
        self._enqueue(pk)
        return pk


class QualityUpgradeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        models.init_db(None, str(self.tmpdir / "test.db"))
        self.out = (self.tmpdir / "downloads").resolve()
        self.out.mkdir(parents=True, exist_ok=True)
        models.Setting.set("output_dir", str(self.out))
        models.Setting.set("level_qq", "lossless")
        models.Setting.set("level_netease", "lossless")
        models.Setting.set("level", "lossless")
        self.tm = FakeTM()

    def tearDown(self):
        self.tmp.cleanup()

    def _song(self, sid, platform, quality, size=100):
        p = self.out / f"{platform}-{sid}.flac"
        p.write_bytes(b"x" * size)
        with models.db_conn(write=True) as conn:
            conn.execute(
                "INSERT INTO songs (id, platform, name, artists, quality, file_path, file_size, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'success')",
                (sid, platform, f"歌{sid}", "歌手", quality, str(p), size),
            )
        return p

    def test_report_lists_only_non_lossless(self):
        self._song("s1", "qq", "exhigh")
        self._song("s2", "qq", "lossless")
        self._song("s3", "netease", "standard")
        self._song("s4", "netease", "")
        rep = lib.quality_report()
        self.assertEqual(rep["summary"]["total"], 4)
        self.assertEqual(rep["summary"]["lossless"], 1)
        self.assertEqual(rep["summary"]["lossy"], 3)
        ids = {x["id"] for x in rep["items"]}
        self.assertEqual(ids, {"s1", "s3", "s4"})
        self.assertEqual(rep["summary"]["by_platform"]["qq"]["target_quality"], "lossless")
        # 非无损项的 quality_label 可读，未知音质显示「未知」
        by_id = {x["id"]: x for x in rep["items"]}
        self.assertEqual(by_id["s4"]["quality_label"], "未知")
        self.assertTrue(by_id["s1"]["file_exists"])

    def test_upgrade_enqueues_replace_tasks_and_skips(self):
        p1 = self._song("s1", "qq", "exhigh", size=120)
        self._song("s2", "qq", "lossless")
        p3 = self._song("s3", "netease", "standard", size=80)
        self._song("s4", "qq", "exhigh")
        # s4 已有进行中任务
        active = models.DownloadTask(platform="qq", song_id="s4", song_name="歌s4",
                                     artists="歌手", status="pending")
        with models.db_conn(write=True) as conn:
            models.insert_task(conn, active)
        res = lib.upgrade_songs([
            {"id": "s1", "platform": "qq"},
            {"id": "s2", "platform": "qq"},
            {"id": "s3", "platform": "netease"},
            {"id": "s4", "platform": "qq"},
        ], self.tm, delete_old=True)
        self.assertEqual(res["enqueued"], 2)
        self.assertEqual(len(self.tm.enqueued), 2)
        reasons = {x["id"]: x["reason"] for x in res["skipped"]}
        self.assertIn("已是无损", reasons["s2"])
        self.assertIn("已有进行中任务", reasons["s4"])
        t1 = models.get_task(self.tm.enqueued[0])
        self.assertEqual(Path(t1.replace_old_path).resolve(), p1.resolve())
        self.assertEqual(t1.replace_old_size, 120)
        self.assertIn("音质体检", t1.playlist_name)
        t3 = models.get_task(self.tm.enqueued[1])
        self.assertEqual(Path(t3.replace_old_path).resolve(), p3.resolve())

    def test_upgrade_without_delete_old_and_non_lossless_target_rejected(self):
        p1 = self._song("s1", "qq", "exhigh")
        res = lib.upgrade_songs([{"id": "s1", "platform": "qq"}], self.tm, delete_old=False)
        self.assertEqual(res["enqueued"], 1)
        task = models.get_task(self.tm.enqueued[0])
        # 不删旧文件仍要保留升级标记（强制不降档），由 replace_delete_old=0 控制不删
        self.assertEqual(Path(task.replace_old_path).resolve(), p1.resolve())
        self.assertEqual(task.replace_delete_old, 0)

        models.Setting.set("level_qq", "exhigh")
        res2 = lib.upgrade_songs([{"id": "s1", "platform": "qq"}], self.tm)
        self.assertEqual(res2["enqueued"], 0)
        self.assertIn("不是无损档", res2["skipped"][0]["reason"])

    def test_apple_records_blocked_from_upgrade(self):
        self._song("a1", "apple", "exhigh")
        rep = lib.quality_report()
        apple = next(x for x in rep["items"] if x["platform"] == "apple")
        self.assertFalse(apple["can_upgrade"])
        self.assertIn("Apple Music", apple["block_reason"])
        res = lib.upgrade_songs([{"id": "a1", "platform": "apple"}], self.tm)
        self.assertEqual(res["enqueued"], 0)
        self.assertIn("Apple Music", res["skipped"][0]["reason"])

    def test_missing_old_file_still_marks_upgrade(self):
        p = self._song("s1", "qq", "exhigh")
        p.unlink()
        res = lib.upgrade_songs([{"id": "s1", "platform": "qq"}], self.tm, delete_old=True)
        self.assertEqual(res["enqueued"], 1)
        task = models.get_task(self.tm.enqueued[0])
        self.assertTrue(task.replace_old_path)
        self.assertEqual(task.replace_delete_old, 1)

    def test_upgrade_empty_selection_rejected(self):
        with self.assertRaises(ValueError):
            lib.upgrade_songs([], self.tm)


class ReplaceOldFileCleanupTest(unittest.TestCase):
    """升级替换删除旧文件前的引用检查：必须按归一化路径判定。

    同一文件用不同写法（多一层 "." 段）写入另一条记录时，旧文件仍被引用，
    绝不能被物理删除——否则另一条 songs 记录永久悬空。
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        models.init_db(None, str(self.tmpdir / "test.db"))
        self.out = (self.tmpdir / "downloads").resolve()
        self.out.mkdir(parents=True, exist_ok=True)
        models.Setting.set("output_dir", str(self.out))
        import task_manager as TM_MOD
        self.tm = TM_MOD.TaskManager()

    def tearDown(self):
        self.tmp.cleanup()

    def _task(self, old_path, old_size):
        t = models.DownloadTask(platform="qq", song_id="s1", song_name="歌",
                                artists="歌手", status="done")
        t.replace_old_path = str(old_path)
        t.replace_old_size = int(old_size)
        t.replace_delete_old = 1
        with models.db_conn(write=True) as conn:
            return models.insert_task(conn, t)

    def test_other_record_with_different_spelling_blocks_delete(self):
        old = self.out / "old.mp3"
        old.write_bytes(b"x" * 100)
        new = self.out / "new.flac"
        new.write_bytes(b"y" * 200)
        # 同一文件的另一种写法：pathlib 会折叠 "." 段，必须用原始字符串构造
        odd = str(self.out) + "/./old.mp3"
        with models.db_conn(write=True) as conn:
            conn.execute(
                "INSERT INTO songs (id, platform, name, artists, quality, file_path, "
                "file_size, status) VALUES (?, 'qq', '歌', '歌手', 'exhigh', ?, 100, 'success')",
                ("other", odd),
            )
        pk = self._task(old, 100)
        self.tm._cleanup_replaced_old_file(pk, str(new))
        self.assertTrue(old.exists(), "旧文件仍被其他记录引用，不得删除")
        self.assertIn("仍被其他下载记录引用", models.get_task(pk).error_msg or "")

    def test_unreferenced_old_file_is_deleted(self):
        old = self.out / "old.mp3"
        old.write_bytes(b"x" * 100)
        new = self.out / "new.flac"
        new.write_bytes(b"y" * 200)
        pk = self._task(old, 100)
        self.tm._cleanup_replaced_old_file(pk, str(new))
        self.assertFalse(old.exists(), "无其他引用时应删除旧文件")


if __name__ == "__main__":
    unittest.main()
