"""导入入队预检、320K→无损升级替换与批次删除测试（临时 SQLite）。"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import models  # noqa: E402
import import_store as store  # noqa: E402
from import_manager import ImportManager  # noqa: E402


class FakeTM:
    def __init__(self):
        self.enqueued = []

    def _enqueue(self, pk: int, priority=None):
        self.enqueued.append(pk)

    def create_task_and_enqueue(self, task, *, sid, platform):
        """与 TaskManager 同名公开方法等价（校验在途 + 落库 + 记录入队）。"""
        with models.db_conn(write=True) as conn:
            if models.find_active_task(sid, platform, conn=conn):
                return None
            pk = models.insert_task(conn, task)
        self._enqueue(pk)
        return pk


class UpgradeFlowTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        models.init_db(None, str(self.tmpdir / "test.db"))
        self.out = (self.tmpdir / "downloads").resolve()
        self.out.mkdir(parents=True, exist_ok=True)
        models.Setting.set("output_dir", str(self.out))
        models.Setting.set("level_qq", "lossless")
        self.batch_id = store.create_batch("清单", "file", "x.csv", "qq", [
            {"title": "晴天", "artist": "周杰伦", "album": "叶惠美"},
        ])
        item = store.list_items(self.batch_id)[0]
        self.item_id = item["id"]
        store.update_item(
            self.item_id, status="matched", score=100, selected_json=json.dumps({
                "id": "qq-1", "name": "晴天", "artists": "周杰伦",
                "album": "叶惠美", "platform": "qq", "fee": 0}, ensure_ascii=False))
        self.tm = FakeTM()
        self.im = ImportManager(task_manager=self.tm, search_fn=lambda p, k: [])

    def tearDown(self):
        self.tmp.cleanup()

    def _existing_song(self, quality="exhigh", path=None, size=100):
        p = path or (self.out / "old.mp3")
        if not p.exists():
            p.write_bytes(b"O" * size)
        with models.db_conn(write=True) as conn:
            conn.execute(
                "INSERT INTO songs (id, platform, name, artists, quality, file_path, file_size, status) "
                "VALUES ('qq-1', 'qq', '晴天', '周杰伦', ?, ?, ?, 'success')",
                (quality, str(p), size),
            )
        return p

    def test_preview_upgrade_group(self):
        self._existing_song("exhigh")
        pv = self.im.enqueue_preview(self.batch_id)
        self.assertEqual(pv["counts"]["upgrade"], 1)
        self.assertEqual(pv["counts"]["ready"], 0)
        self.assertEqual(pv["upgrade"][0]["existing_quality"], "exhigh")

    def test_preview_ready_when_nothing_existing(self):
        pv = self.im.enqueue_preview(self.batch_id)
        self.assertEqual(pv["counts"]["ready"], 1)

    def test_enqueue_later_keeps_item_pending_upgrade(self):
        self._existing_song("exhigh")
        res = self.im.enqueue_batch(self.batch_id, upgrade="later")
        self.assertEqual(res["enqueued"], 0)
        self.assertEqual(res["upgrade_pending"], 1)
        item = store.get_item(self.item_id)
        self.assertEqual(item["status"], "matched")
        self.assertIn("待确认升级", item["error_msg"])

    def test_enqueue_keep_marks_skipped(self):
        self._existing_song("exhigh")
        res = self.im.enqueue_batch(self.batch_id, upgrade="keep")
        self.assertEqual(res["skipped"], 1)
        item = store.get_item(self.item_id)
        self.assertEqual(item["status"], "skipped")
        self.assertIn("保留已有版本", item["error_msg"])

    def test_enqueue_replace_sets_old_file_info(self):
        old = self._existing_song("exhigh")
        res = self.im.enqueue_batch(self.batch_id, upgrade="replace", delete_old=True)
        self.assertEqual(res["enqueued"], 1)
        self.assertEqual(len(self.tm.enqueued), 1)
        task = models.get_task(self.tm.enqueued[0])
        self.assertEqual(Path(task.replace_old_path).resolve(), old.resolve())
        self.assertEqual(task.replace_old_size, 100)
        self.assertEqual(task.replace_delete_old, 1)

    def test_enqueue_replace_without_delete_old_still_marks_upgrade(self):
        self._existing_song("exhigh")
        self.im.enqueue_batch(self.batch_id, upgrade="replace", delete_old=False)
        task = models.get_task(self.tm.enqueued[0])
        # 仍写入旧路径作为升级标记（强制不降档），但 replace_delete_old=0 不删旧文件
        self.assertTrue(task.replace_old_path)
        self.assertEqual(task.replace_delete_old, 0)

    def test_existing_lossless_is_skipped(self):
        self._existing_song("lossless")
        pv = self.im.enqueue_preview(self.batch_id)
        self.assertEqual(pv["counts"]["existing"], 1)
        self.assertEqual(pv["counts"]["upgrade"], 0)
        res = self.im.enqueue_batch(self.batch_id)
        self.assertEqual(res["enqueued"], 0)
        self.assertEqual(res["skipped"], 1)

    def test_target_lossy_and_existing_lossy_is_skipped_not_upgrade(self):
        models.Setting.set("level_qq", "exhigh")
        self._existing_song("standard")
        pv = self.im.enqueue_preview(self.batch_id)
        self.assertEqual(pv["counts"]["existing"], 1)
        self.assertEqual(pv["counts"]["upgrade"], 0)

    def test_delete_batch_without_files_keeps_files_and_records(self):
        old = self._existing_song("exhigh")
        res = self.im.delete_batch(self.batch_id, delete_files=False)
        self.assertEqual(res["files_deleted"], 0)
        self.assertTrue(old.exists())
        self.assertIsNotNone(models.get_success_song("qq-1", "qq"))
        self.assertIsNone(store.get_batch(self.batch_id))
        self.assertEqual(store.list_items(self.batch_id), [])

    def test_delete_batch_with_files_removes_files_and_records(self):
        old = self._existing_song("exhigh")
        task = models.DownloadTask(platform="qq", song_id="qq-1", song_name="晴天",
                                   artists="周杰伦", status="done")
        with models.db_conn(write=True) as conn:
            pk = models.insert_task(conn, task)
        store.update_item(self.item_id, status="enqueued", task_pk=pk)
        res = self.im.delete_batch(self.batch_id, delete_files=True)
        self.assertEqual(res["files_deleted"], 1)
        self.assertFalse(old.exists())
        self.assertIsNone(models.get_success_song("qq-1", "qq"))
        self.assertIsNone(store.get_batch(self.batch_id))


if __name__ == "__main__":
    unittest.main()
