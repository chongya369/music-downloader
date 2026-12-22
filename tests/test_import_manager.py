"""导入批次匹配/入队流程测试（临时 SQLite，标准库 unittest）。"""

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

    def _enqueue(self, pk, priority=None):
        self.enqueued.append(pk)


def cand(sid, name, artists, album="", platform="qq", fee=0):
    return {"id": sid, "name": name, "artists": artists, "album": album,
            "fee": fee, "platform": platform}


class ImportManagerTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        models.init_db(None, str(Path(self.tmp.name) / "test.db"))

    def tearDown(self):
        self.tmp.cleanup()

    def _search(self, platform, keyword):
        if "晴天" in keyword:
            return [cand("1", "晴天", "周杰伦", "叶惠美", platform)]
        if "十年" in keyword:
            return [cand("2", "十年", "陈奕迅", "", platform)]
        if "Live" in keyword:
            return [cand("3", "晴天 (Live)", "周杰伦", "叶惠美", platform)]
        return []

    def test_match_and_enqueue(self):
        tm = FakeTM()
        mgr = ImportManager(task_manager=tm, search_fn=self._search,
                            sleep_fn=lambda s: None, interval=(0, 0), backoff=(0,))
        rows = [
            {"title": "晴天", "artist": "周杰伦", "album": "叶惠美", "duration": 269},
            {"title": "十年", "artist": "陈奕迅", "album": "", "duration": 0},
            {"title": "没有这首歌", "artist": "某人", "album": "", "duration": 0},
        ]
        batch_id = store.create_batch("测试清单", "text", "", "qq", rows)
        mgr._process_batch(batch_id)

        batch = store.get_batch(batch_id)
        self.assertEqual(batch["status"], "completed")
        self.assertEqual(batch["matched_count"], 2)
        self.assertEqual(batch["notfound_count"], 1)
        items = store.list_items(batch_id)
        self.assertEqual([i["status"] for i in items], ["matched", "matched", "not_found"])
        self.assertEqual(items[0]["selected"]["id"], "1")

        # 虚拟歌单：type=import 且不启用自动同步
        pl = models.get_playlist(int(batch["playlist_id"]))
        self.assertIsNotNone(pl)
        self.assertEqual(pl.type, "import")
        self.assertFalse(pl.enabled)

        # 人工选择候选（待确认 → 已匹配）
        sel = mgr.select_item(items[1]["id"], index=0)
        self.assertEqual(sel["status"], "matched")
        self.assertEqual(sel["selected"]["platform"], "qq")

        # 入队：仅已匹配（含人工确认）条目入队
        res = mgr.enqueue_batch(batch_id)
        self.assertEqual(res["enqueued"], 2)
        self.assertEqual(len(tm.enqueued), 2)
        self.assertEqual(store.get_item(items[0]["id"])["status"], "enqueued")
        self.assertEqual(store.get_item(items[2]["id"])["status"], "not_found")

        # 任务挂在导入歌单下，且可被下载历史看到
        task = models.get_task(tm.enqueued[0])
        self.assertIsNotNone(task)
        self.assertEqual(task.playlist_id, batch["playlist_id"])
        self.assertEqual(task.status, "pending")

        summary = mgr.batch_summary(batch_id)
        self.assertEqual(summary["counts"].get("pending"), 2)
        self.assertEqual(summary["counts"].get("not_enqueued"), 1)

    def test_version_mismatch_needs_confirm(self):
        mgr = ImportManager(search_fn=self._search, sleep_fn=lambda s: None,
                            interval=(0, 0), backoff=(0,))
        rows = [{"title": "晴天 (Live)", "artist": "周杰伦", "album": "叶惠美", "duration": 0}]
        batch_id = store.create_batch("版本测试", "text", "", "qq", rows)
        mgr._process_batch(batch_id)
        item = store.list_items(batch_id)[0]
        self.assertEqual(item["status"], "needs_confirm")
        self.assertLess(item["score"], 80)

    def test_consecutive_failures_pause_batch(self):
        calls = {"n": 0}

        def failing(platform, keyword):
            calls["n"] += 1
            raise RuntimeError("上游限流")

        mgr = ImportManager(search_fn=failing, sleep_fn=lambda s: None,
                            interval=(0, 0), backoff=(0, 0, 0))
        rows = [{"title": "晴天", "artist": "周杰伦", "album": "", "duration": 0},
                {"title": "十年", "artist": "陈奕迅", "album": "", "duration": 0}]
        batch_id = store.create_batch("失败测试", "text", "", "qq", rows)
        mgr._process_batch(batch_id)
        batch = store.get_batch(batch_id)
        self.assertEqual(batch["status"], "paused")
        self.assertIn("连续失败", batch["error_msg"])
        self.assertEqual(calls["n"], 3)
        # 条目保持 pending，恢复后可续跑
        self.assertTrue(all(i["status"] == "pending" for i in store.list_items(batch_id)))

    def test_research_on_other_platform_and_enqueue(self):
        def search(platform, keyword):
            if platform == "netease" and "晴天" in keyword:
                return [cand("n1", "晴天", "周杰伦", "叶惠美", "netease")]
            return []

        tm = FakeTM()
        mgr = ImportManager(task_manager=tm, search_fn=search, sleep_fn=lambda s: None,
                            interval=(0, 0), backoff=(0,))
        rows = [{"title": "晴天", "artist": "周杰伦", "album": "叶惠美", "duration": 0}]
        batch_id = store.create_batch("换平台测试", "text", "", "qq", rows)
        mgr._process_batch(batch_id)
        item = store.list_items(batch_id)[0]
        self.assertEqual(item["status"], "not_found")

        updated = mgr.research_item(item["id"], "netease")
        self.assertEqual(updated["status"], "matched")
        self.assertEqual(updated["selected"]["platform"], "netease")

        res = mgr.enqueue_batch(batch_id)
        self.assertEqual(res["enqueued"], 1)
        task = models.get_task(tm.enqueued[0])
        self.assertEqual(task.platform, "netease")
        self.assertEqual(task.song_id, "n1")

    def test_skip_item(self):
        mgr = ImportManager(search_fn=self._search, sleep_fn=lambda s: None,
                            interval=(0, 0), backoff=(0,))
        batch_id = store.create_batch("跳过测试", "text", "", "qq",
                                      [{"title": "晴天", "artist": "周杰伦", "album": ""}])
        mgr._process_batch(batch_id)
        item = store.list_items(batch_id)[0]
        skipped = mgr.select_item(item["id"], skip=True)
        self.assertEqual(skipped["status"], "skipped")
        self.assertIsNone(skipped["selected"])


if __name__ == "__main__":
    unittest.main()
