"""导入列表分页筛选、批量确认/跳过/恢复、限流与节奏测试（临时 SQLite）。"""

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
from import_manager import ImportManager, MAX_IMPORT_ROWS  # noqa: E402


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


def cand(sid, name, artists, album="", platform="qq", fee=0):
    return {"id": sid, "name": name, "artists": artists, "album": album,
            "fee": fee, "platform": platform}


class ImportBatchOpsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        models.init_db(None, str(self.tmpdir / "test.db"))
        self.out = (self.tmpdir / "downloads").resolve()
        self.out.mkdir(parents=True, exist_ok=True)
        models.Setting.set("output_dir", str(self.out))
        models.Setting.set("level_qq", "lossless")
        models.Setting.set("level_netease", "lossless")
        self.tm = FakeTM()
        self.mgr = ImportManager(task_manager=self.tm, search_fn=lambda p, k: [],
                                 sleep_fn=lambda s: None, interval=(0, 0), backoff=(0,))

    def tearDown(self):
        self.tmp.cleanup()

    # ------------------------------------------------------------------
    def test_virtual_playlist_uses_high_base_and_is_excluded_from_sync(self):
        bid = store.create_batch("虚拟歌单", "text", "", "qq",
                                 [{"title": "晴天", "artist": "周杰伦"}])
        batch = store.get_batch(bid)
        pid = int(batch["playlist_id"])
        self.assertGreaterEqual(pid, models.IMPORT_PLAYLIST_ID_BASE)
        # 即使被手工改成 enabled=1，也只读列表 / 自动同步过滤掉 type='import'
        with models.db_conn(write=True) as conn:
            conn.execute("UPDATE playlists SET enabled = 1 WHERE id = ?", (pid,))
        self.assertNotIn(pid, [p.id for p in models.list_playlists(only_enabled=True)])
        self.assertEqual(models.count_playlists(only_enabled=True), 0)
        # 连续分配不撞号
        with models.db_conn(write=True) as conn:
            a = models.allocate_import_playlist_id(conn)
            models.insert_playlist(conn, models.Playlist(
                id=a, platform="qq", name=f"导入：x", type="import",
                enabled=False, limit_count=0, track_count=0,
                created_at=models.datetime.now(), account_id=None,
                external_id=None, catalog_ref=None))
            b = models.allocate_import_playlist_id(conn)
        self.assertEqual(b, a + 1)

    def test_row_limit_enforced(self):
        rows = [{"title": "歌", "artist": "A", "album": "", "duration": 0}] * (MAX_IMPORT_ROWS + 1)
        with self.assertRaises(ValueError):
            self.mgr.create_batch("超限", "text", "", "qq", rows)

    # ------------------------------------------------------------------
    def _build_list_batch(self):
        rows = [{"title": f"歌{i:02d}", "artist": ("A" if i % 2 == 0 else "B"),
                 "album": "", "duration": 0} for i in range(65)]
        bid = store.create_batch("分页批次", "text", "", "qq", rows)
        items = store.list_items(bid)
        # 0-4 待确认（分数 90 85 70 60 55）
        for i, sc in enumerate([90, 85, 70, 60, 55]):
            c = cand(f"nc{i}", f"歌{i:02d}", "A")
            store.update_item(items[i]["id"], status="needs_confirm", score=sc,
                              candidates_json=json.dumps([
                                  {"index": 0, "candidate": c, "score": sc, "reasons": ["测试"]}
                              ], ensure_ascii=False),
                              selected_json=json.dumps(c, ensure_ascii=False))
        # 5-9 已匹配待入队
        for i in range(5, 10):
            c = cand(f"rd{i}", f"歌{i:02d}", "A")
            store.update_item(items[i]["id"], status="matched", score=100,
                              candidates_json=json.dumps([{"index": 0, "candidate": c, "score": 100, "reasons": []}], ensure_ascii=False),
                              selected_json=json.dumps(c, ensure_ascii=False))
        # 10-12 已匹配但库中已有 320K → 待确认升级
        for i in range(10, 13):
            c = cand(f"up{i}", f"歌{i:02d}", "A")
            store.update_item(items[i]["id"], status="matched", score=100,
                              candidates_json=json.dumps([{"index": 0, "candidate": c, "score": 100, "reasons": []}], ensure_ascii=False),
                              selected_json=json.dumps(c, ensure_ascii=False))
            self._song(f"up{i}", "qq", "exhigh", self.out / f"up{i}.mp3")
        # 13 已入队完成（无损）、14 已入队完成（320K）
        for i, q in ((13, "lossless"), (14, "exhigh")):
            sid = f"done{i}"
            c = cand(sid, f"歌{i:02d}", "A")
            store.update_item(items[i]["id"], status="matched", score=100,
                              candidates_json=json.dumps([{"index": 0, "candidate": c, "score": 100, "reasons": []}], ensure_ascii=False),
                              selected_json=json.dumps(c, ensure_ascii=False))
            pk = self._task("done", sid, "qq")
            store.update_item(items[i]["id"], status="enqueued", task_pk=pk)
            self._song(sid, "qq", q, self.out / f"{sid}.flac")
        # 15-16 已入队失败
        for i in range(15, 17):
            sid = f"fail{i}"
            c = cand(sid, f"歌{i:02d}", "A")
            store.update_item(items[i]["id"], status="enqueued", score=100,
                              candidates_json=json.dumps([]),
                              selected_json=json.dumps(c, ensure_ascii=False),
                              task_pk=self._task("failed", sid, "qq", "上传失败"))
        # 17 已跳过（prev matched），18-19 未找到
        c17 = cand("sk17", "歌17", "B")
        store.update_item(items[17]["id"], status="skipped", prev_status="matched",
                          score=90, candidates_json=json.dumps([]),
                          selected_json=json.dumps(c17, ensure_ascii=False))
        for i in (18, 19):
            store.update_item(items[i]["id"], status="not_found", score=0,
                              candidates_json="[]", selected_json="")
        store.recount_batch(bid)
        return bid, items

    def _song(self, sid, platform, quality, path: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 10)
        with models.db_conn(write=True) as conn:
            conn.execute(
                "INSERT INTO songs (id, platform, name, artists, quality, file_path, file_size, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, 'success')",
                (sid, platform, f"歌 {sid}", "A", quality, str(path), 10),
            )

    def _task(self, status, sid, platform, error=""):
        t = models.DownloadTask(platform=platform, song_id=sid, song_name=sid,
                                artists="A", status=status, error_msg=error)
        with models.db_conn(write=True) as conn:
            return models.insert_task(conn, t)

    # ------------------------------------------------------------------
    def test_pagination_filters_and_sort(self):
        bid, items = self._build_list_batch()
        d = self.mgr.list_items_view(bid, page_size=50)
        self.assertEqual(d["total"], 65)
        self.assertEqual(d["pages"], 2)
        self.assertEqual(len(d["items"]), 50)
        self.assertEqual(d["counts"]["all"], 65)
        self.assertEqual(d["counts"]["needs_confirm"], 5)
        self.assertEqual(d["counts"]["todo"], 6)       # upgrade 3 + lossy 1 + failed 2
        self.assertEqual(d["counts"]["ready"], 5)
        self.assertEqual(d["counts"]["downloaded"], 1)  # 仅无损 1；非无损归 todo
        self.assertEqual(d["counts"]["skipped"], 1)
        self.assertEqual(d["counts"]["not_found"], 2)

        d2 = self.mgr.list_items_view(bid, page_size=50, page=2)
        self.assertEqual(len(d2["items"]), 15)

        # 默认待确认筛选：按匹配度从高到低
        nc = self.mgr.list_items_view(bid, view="needs_confirm", sort="score", order="desc")
        self.assertEqual([x["score"] for x in nc["items"]], [90, 85, 70, 60, 55])
        self.assertEqual(nc["total"], 5)

        # 待处理
        todo = self.mgr.list_items_view(bid, view="todo")
        self.assertEqual(todo["total"], 6)
        by_title = {x["title"]: x for x in todo["items"]}
        self.assertNotIn("歌13", by_title)              # 已下载无损不算待办
        self.assertEqual(by_title["歌14"]["view_status"], "lossy")
        self.assertEqual(by_title["歌14"]["actual_quality_label"], "极高（约320K）")
        self.assertEqual(by_title["歌15"]["view_status"], "failed")
        self.assertIn("上传失败", by_title["歌15"]["error_text"])
        self.assertEqual(by_title["歌10"]["view_status"], "upgrade")

        # 已下载筛选只含无损；非无损（lossy）只归 todo，不重复计数
        dl = self.mgr.list_items_view(bid, view="downloaded")
        self.assertEqual({x["title"] for x in dl["items"]}, {"歌13"})

        # 搜索歌名 / 歌手 / 专辑
        q = self.mgr.list_items_view(bid, q="歌64")
        self.assertEqual(q["total"], 1)
        self.assertEqual(q["items"][0]["title"], "歌64")
        # 排序：歌名降序
        s = self.mgr.list_items_view(bid, sort="title", order="desc")
        self.assertEqual(s["items"][0]["title"], "歌64")
        # 排序：状态升序时待处理异常在最前
        s2 = self.mgr.list_items_view(bid, sort="status", order="asc")
        self.assertEqual(s2["items"][0]["view_status"] in ("upgrade", "failed"), True)
        # 全量编号接口与筛选一致
        ids = self.mgr.list_item_ids(bid, view="needs_confirm")
        self.assertEqual(len(ids), 5)

    def test_batch_confirm_plan_and_min_score(self):
        bid, items = self._build_list_batch()
        ids = [it["id"] for it in items[:5]]
        plan = self.mgr.batch_confirm_plan(bid, ids)
        self.assertEqual(plan, {"total": 5, "ge80": 2, "lt80": 3})
        res = self.mgr.batch_items(bid, ids, "confirm", min_score=80)
        self.assertEqual(res["done"], 2)
        self.assertEqual(len(res["skipped"]), 3)
        self.assertEqual(store.get_item(items[0]["id"])["status"], "matched")
        self.assertEqual(store.get_item(items[1]["id"])["status"], "matched")
        self.assertEqual(store.get_item(items[2]["id"])["status"], "needs_confirm")
        # 剩余低分再全部确认
        res2 = self.mgr.batch_items(bid, ids, "confirm")
        self.assertEqual(res2["done"], 3)
        self.assertEqual(store.get_item(items[4]["id"])["status"], "matched")
        self.assertEqual(store.get_item(items[4]["id"])["selected"]["id"], "nc4")

    def test_batch_skip_restore_and_guards(self):
        bid, items = self._build_list_batch()
        # 跳过：组合待确认 + 待入队 + 已入队（已入队不可跳过）
        ids = [items[0]["id"], items[5]["id"], items[13]["id"]]
        res = self.mgr.batch_items(bid, ids, "skip")
        self.assertEqual(res["done"], 2)
        self.assertEqual(len(res["skipped"]), 1)
        self.assertEqual(res["skipped"][0]["item_id"], items[13]["id"])
        self.assertEqual(store.get_item(items[0]["id"])["status"], "skipped")
        self.assertEqual(store.get_item(items[0]["id"])["prev_status"], "needs_confirm")
        self.assertEqual(store.get_item(items[5]["id"])["prev_status"], "matched")
        # 恢复
        r = self.mgr.batch_items(bid, [items[0]["id"], items[5]["id"]], "restore")
        self.assertEqual(r["done"], 2)
        self.assertEqual(store.get_item(items[0]["id"])["status"], "needs_confirm")
        self.assertEqual(store.get_item(items[5]["id"])["status"], "matched")
        # 恢复非跳过条目：记入 skipped 并说明
        r2 = self.mgr.batch_items(bid, [items[5]["id"]], "restore")
        self.assertEqual(r2["done"], 0)
        self.assertEqual(len(r2["skipped"]), 1)
        # 不支持的 action
        with self.assertRaises(ValueError):
            self.mgr.batch_items(bid, ids, "delete")

    def test_research_shares_pacing_and_records_failure(self):
        sleeps = []
        calls = {"n": 0}

        def search(platform, keyword):
            calls["n"] += 1
            if calls["n"] == 2:
                raise RuntimeError("上游限流")
            return [cand("r1", "晴天", "周杰伦", "叶惠美", platform)]

        mgr = ImportManager(search_fn=search, sleep_fn=lambda s: sleeps.append(s),
                            interval=(1.5, 3.0), backoff=(0,))
        bid = store.create_batch("节奏", "text", "", "qq",
                                 [{"title": "晴天", "artist": "周杰伦", "album": "叶惠美"}])
        item = store.list_items(bid)[0]
        # 研究搜索针对已匹配/待确认/未找到等状态；pending 条目仍由后台线程匹配
        store.update_item(item["id"], status="not_found")
        # 第一次研究搜索：应等待一个 1.5~3 秒的间隔
        out = mgr.research_item(item["id"], "netease")
        self.assertEqual(out["status"], "matched")
        self.assertEqual(len(sleeps), 1)
        self.assertTrue(1.5 <= sleeps[0] <= 3.0)
        # 第二次：上游异常，记录错误并抛出
        with self.assertRaises(ValueError):
            mgr.research_item(item["id"], "qq")
        self.assertIn("搜索失败", store.get_item(item["id"])["error_msg"])
        # 间隔锁在调用前同样生效
        self.assertGreaterEqual(len(sleeps), 2)
        self.assertTrue(1.5 <= sleeps[1] <= 3.0)

    def test_progress_light_payload(self):
        bid, items = self._build_list_batch()
        p = self.mgr.progress(bid)
        self.assertEqual(p["batch_id"], bid)
        self.assertIn("counts", p)
        self.assertEqual(p["total"], 65)
        self.assertIn("eta", p)
        self.assertNotIn("items", p)


    def test_done_task_without_song_record_is_record_missing(self):
        bid = store.create_batch("缺失", "text", "", "qq", [{"title": "晴天", "artist": "周杰伦"}])
        item = store.list_items(bid)[0]
        c = cand("gone1", "晴天", "周杰伦")
        pk = self._task("done", "gone1", "qq")
        store.update_item(item["id"], status="enqueued", score=100,
                          candidates_json=json.dumps([]),
                          selected_json=json.dumps(c, ensure_ascii=False), task_pk=pk)
        store.recount_batch(bid)
        d = self.mgr.list_items_view(bid, view="todo")
        self.assertEqual(d["total"], 1)
        self.assertEqual(d["items"][0]["view_status"], "record_missing")
        self.assertIn("记录", d["items"][0]["error_text"])
        s = self.mgr.batch_summary(bid)
        self.assertEqual(s["items"][0]["status"], "record_missing")
        self.assertEqual(s["counts"].get("record_missing"), 1)
        stats = store.batch_stats([bid])[bid]
        self.assertEqual(stats["missing"], 1)
        self.assertEqual(stats["lossy"], 0)

    def test_delete_batch_keeps_files_referenced_by_other_batch(self):
        paths = []
        for name in ("A", "B"):
            bid = store.create_batch(name, "text", "", "qq", [{"title": "晴天", "artist": "周杰伦"}])
            item = store.list_items(bid)[0]
            c = cand("same1", "晴天", "周杰伦")
            task_pk = self._task("done", "same1", "qq")
            store.update_item(item["id"], status="enqueued", candidates_json="[]",
                              selected_json=json.dumps(c, ensure_ascii=False),
                              task_pk=task_pk)
            store.recount_batch(bid)
            paths.append(bid)
        song_path = self.out / "same1.flac"
        self._song("same1", "qq", "lossless", song_path)
        # 删 A：B 还有同记录已完成任务引用同一文件，文件与记录保留
        res_a = self.mgr.delete_batch(paths[0], delete_files=True)
        self.assertEqual(res_a["files_deleted"], 0)
        self.assertEqual(res_a["files_kept"], 1)
        self.assertTrue(song_path.exists())
        self.assertIsNotNone(models.get_success_song("same1", "qq"))
        # 删 B：已无其他引用，文件与记录一并删除
        res_b = self.mgr.delete_batch(paths[1], delete_files=True)
        self.assertEqual(res_b["files_deleted"], 1)
        self.assertFalse(song_path.exists())
        self.assertIsNone(models.get_success_song("same1", "qq"))

    def test_enqueued_item_rejects_research_and_skip(self):
        bid, items = self._build_list_batch()
        with self.assertRaises(ValueError):
            self.mgr.select_item(items[13]["id"], skip=True)
        with self.assertRaises(ValueError):
            self.mgr.research_item(items[13]["id"], "netease")


if __name__ == "__main__":
    unittest.main()
