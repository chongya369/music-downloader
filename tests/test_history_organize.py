"""历史文件整理测试：判定纯函数（core）+ 真实改名/移动执行（webapp，临时目录 + 临时 SQLite）。"""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

import models  # noqa: E402
from core import history_organize as hc  # noqa: E402


def rec(fp, *, sid="1", platform="qq", name="晴天", artists="周杰伦", album="叶惠美",
        quality="lossless", source_name="", size=100, status="success"):
    return {
        "id": sid, "platform": platform, "name": name, "artists": artists,
        "album": album, "quality": quality, "file_path": str(fp),
        "file_size": size, "source_name": source_name, "status": status,
    }


def fake_fs(files: dict):
    """files: {path_str: size}；返回 fs_exists / fs_size 回调（大小写归一查找）。"""
    norm = {os.path.normcase(os.path.abspath(k)): v for k, v in files.items()}

    def _key(p):
        return os.path.normcase(os.path.abspath(str(p)))

    def fs_exists(p):
        return _key(p) in norm

    def fs_size(p):
        k = _key(p)
        if k not in norm:
            raise OSError("not found")
        return norm[k]

    return fs_exists, fs_size


class BuildPlanTest(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.gettempdir()) / "ho_base"

    def _plan(self, records, files, **kw):
        fs_exists, fs_size = fake_fs(files)
        opts = dict(path_template="{artist}", filename_template="",
                    include_album=True, rename=True, move=True,
                    fs_exists=fs_exists, fs_size=fs_size)
        opts.update(kw)
        return hc.build_plan(records, self.base, **opts)

    def test_ok_move_and_rename_with_template(self):
        old = self.base / "old.mp3"
        plan = self._plan([rec(old)],
                          {str(old): 100},
                          filename_template="{title}-{artists}-{album}")
        item = plan["items"][0]
        self.assertEqual(item["result"], "ok")
        self.assertEqual(item["label"], "可整理")
        self.assertEqual(Path(item["new_path"]),
                         self.base / "周杰伦" / "晴天-周杰伦-叶惠美.mp3")
        self.assertEqual(plan["summary"], {"ok": 1})
        self.assertEqual(plan["warnings"], [])

    def test_flat_path_template(self):
        old = self.base / "周杰伦" / "x.mp3"
        plan = self._plan([rec(old)], {str(old): 100},
                          path_template="__flat__",
                          filename_template="{artists}-{title}")
        item = plan["items"][0]
        self.assertEqual(item["result"], "ok")
        self.assertEqual(Path(item["new_path"]), self.base / "周杰伦-晴天.mp3")

    def test_unchanged_when_already_in_place(self):
        old = self.base / "周杰伦" / "周杰伦 - 晴天 [叶惠美].mp3"
        plan = self._plan([rec(old)], {str(old): 100})
        self.assertEqual(plan["items"][0]["result"], "unchanged")

    def test_empty_template_falls_back_to_old_naming(self):
        old = self.base / "old.mp3"
        plan = self._plan([rec(old)], {str(old): 100},
                          path_template="__flat__", filename_template="")
        self.assertEqual(Path(plan["items"][0]["new_path"]),
                         self.base / "周杰伦 - 晴天 [叶惠美].mp3")
        plan2 = self._plan([rec(old)], {str(old): 100},
                           path_template="__flat__", filename_template="",
                           include_album=False)
        self.assertEqual(Path(plan2["items"][0]["new_path"]),
                         self.base / "周杰伦 - 晴天.mp3")

    def test_missing_file(self):
        old = self.base / "nope.mp3"
        plan = self._plan([rec(old)], {})
        self.assertEqual(plan["items"][0]["result"], "missing")

    def test_size_unverified_for_zero_record_and_needs_confirm(self):
        old = self.base / "old.mp3"
        plan = self._plan([rec(old, size=0)], {str(old): 100})
        item = plan["items"][0]
        self.assertEqual(item["result"], "size_unverified")
        self.assertTrue(item["needs_confirm"])
        self.assertEqual(item["disk_size"], 100)
        self.assertEqual(item["recorded_size"], 0)

    def test_size_mismatch(self):
        old = self.base / "old.mp3"
        plan = self._plan([rec(old, size=100)], {str(old): 99})
        self.assertEqual(plan["items"][0]["result"], "size_mismatch")

    def test_target_exists_not_overwritten(self):
        old = self.base / "old.mp3"
        target = self.base / "周杰伦" / "周杰伦 - 晴天 [叶惠美].mp3"
        plan = self._plan([rec(old)], {str(old): 100, str(target): 100})
        self.assertEqual(plan["items"][0]["result"], "target_exists")

    def test_case_only_rename_is_ok_even_if_target_exists(self):
        old = self.base / "a-b.mp3"
        target = self.base / "A-B.mp3"
        plan = self._plan([rec(old, artists="A", name="B", album="")],
                          {str(old): 100, str(target): 100},
                          path_template="__flat__",
                          filename_template="{artists}-{title}")
        self.assertEqual(Path(plan["items"][0]["new_path"]), target)
        self.assertEqual(plan["items"][0]["result"], "ok")

    def test_active_task_blocks(self):
        old = self.base / "old.mp3"
        plan = self._plan([rec(old)], {str(old): 100},
                          active_check=lambda r: True)
        self.assertEqual(plan["items"][0]["result"], "active_task")

    def test_outside_output_dir(self):
        old = Path(tempfile.gettempdir()) / "elsewhere" / "old.mp3"
        plan = self._plan([rec(old)], {str(old): 100})
        self.assertEqual(plan["items"][0]["result"], "outside_output")

    def test_duplicate_records_same_path_conflict(self):
        old = self.base / "old.mp3"
        r1 = rec(old, sid="1", artists="周杰伦")
        r2 = rec(old, sid="2", artists="陈奕迅")
        plan = self._plan([r1, r2], {str(old): 100})
        self.assertEqual(len(plan["items"]), 1)
        self.assertEqual(plan["items"][0]["result"], "conflict")
        self.assertEqual(sorted(plan["items"][0]["song_ids"]), [["1", "qq"], ["2", "qq"]])

    def test_year_warning_and_blank_year_removed(self):
        old = self.base / "old.mp3"
        plan = self._plan([rec(old)], {str(old): 100},
                          path_template="{artist}/{year}",
                          filename_template="{title}-{year}")
        item = plan["items"][0]
        self.assertEqual(item["result"], "ok")
        # 路径段 {year} 为空 → 跳过；文件名中空值留下的分隔符收敛
        self.assertEqual(Path(item["new_path"]), self.base / "周杰伦" / "晴天.mp3")
        self.assertEqual(len(plan["warnings"]), 2)
        self.assertTrue(any("{year}" in w for w in plan["warnings"]))

    def test_manual_file_without_record_not_in_plan(self):
        old = self.base / "old.mp3"
        manual = self.base / "周杰伦" / "手动拷入.mp3"
        plan = self._plan([rec(old)], {str(old): 100, str(manual): 500})
        paths = [it["old_path"] for it in plan["items"]]
        self.assertEqual(paths, [str(old)])
        self.assertNotIn(str(manual), paths)


class WebappApplyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.tmpdir = Path(self.tmp.name)
        models.init_db(None, str(self.tmpdir / "test.db"))
        self.base = (self.tmpdir / "downloads").resolve()
        self.base.mkdir(parents=True, exist_ok=True)
        import history_organize as ho
        self.ho = ho
        ho.Setting.set("output_dir", str(self.base))
        ho.Setting.set("path_template", "{artist}")
        ho.Setting.set("filename_template", "{title}-{artists}-{album}")
        ho.Setting.set("filename_include_album", "true")

    def tearDown(self):
        self.tmp.cleanup()

    def _write(self, rel, data=b"x" * 100):
        p = self.base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def _add_song(self, fp, *, sid="1", platform="qq", name="晴天",
                  artists="周杰伦", album="叶惠美", size=100, status="success"):
        with models.db_conn(write=True) as conn:
            conn.execute(
                "INSERT INTO songs (id, platform, name, artists, album, quality, "
                "file_path, file_size, status, source_name) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (sid, platform, name, artists, album, "lossless",
                 str(fp), size, status, ""),
            )

    def _db_path(self, sid="1", platform="qq"):
        with models.db_conn() as conn:
            row = conn.execute(
                "SELECT file_path FROM songs WHERE id = ? AND platform = ?",
                (sid, platform)).fetchone()
        return row["file_path"] if row else None

    def test_apply_rename_and_move_updates_db(self):
        old = self._write("old.mp3")
        self._add_song(old)
        plan = self.ho.preview(rename=True, move=True)
        item = plan["items"][0]
        self.assertEqual(item["result"], "ok")
        res = self.ho.apply(True, True, [item["key"]])
        self.assertEqual(res["done"], 1)
        self.assertEqual(res["failed"], 0)
        new = self.base / "周杰伦" / "晴天-周杰伦-叶惠美.mp3"
        self.assertFalse(old.exists())
        self.assertTrue(new.is_file())
        self.assertEqual(self._db_path(), str(new))

    def test_size_unverified_requires_explicit_flag(self):
        old = self._write("old.mp3")
        self._add_song(old, size=0)
        plan = self.ho.preview(rename=True, move=True)
        item = plan["items"][0]
        self.assertEqual(item["result"], "size_unverified")
        res = self.ho.apply(True, True, [item["key"]], include_unverified=False)
        self.assertEqual(res["done"], 0)
        self.assertEqual(res["results"][0]["status"], "skipped")
        self.assertTrue(old.exists())
        self.assertEqual(self._db_path(), str(old))

        res2 = self.ho.apply(True, True, [item["key"]], include_unverified=True)
        self.assertEqual(res2["done"], 1)
        self.assertFalse(old.exists())
        self.assertEqual(self._db_path(), str(self.base / "周杰伦" / "晴天-周杰伦-叶惠美.mp3"))

    def test_target_exists_refused_and_not_overwritten(self):
        old = self._write("old.mp3", b"old")
        target = self._write("周杰伦/晴天-周杰伦-叶惠美.mp3", b"target")
        self._add_song(old, size=3)
        plan = self.ho.preview(rename=True, move=True)
        item = plan["items"][0]
        self.assertEqual(item["result"], "target_exists")
        res = self.ho.apply(True, True, [item["key"]], include_unverified=True)
        self.assertEqual(res["done"], 0)
        self.assertEqual(res["results"][0]["status"], "skipped")
        self.assertEqual(target.read_bytes(), b"target")
        self.assertEqual(old.read_bytes(), b"old")
        self.assertEqual(self._db_path(), str(old))

    def test_case_only_rename(self):
        self.ho.Setting.set("path_template", "__flat__")
        self.ho.Setting.set("filename_template", "{artists}-{title}")
        old = self._write("a-b.mp3")
        self._add_song(old, artists="A", name="B", album="")
        plan = self.ho.preview(rename=True, move=False)
        item = plan["items"][0]
        self.assertEqual(item["result"], "ok")
        self.assertEqual(Path(item["new_path"]), self.base / "A-B.mp3")
        res = self.ho.apply(True, False, [item["key"]])
        self.assertEqual(res["done"], 1)
        names = os.listdir(self.base)
        self.assertIn("A-B.mp3", names)
        self.assertNotIn("a-b.mp3", names)
        self.assertEqual(self._db_path(), str(self.base / "A-B.mp3"))

    def test_manual_file_untouched_and_non_success_ignored(self):
        old = self._write("old.mp3")
        manual = self._write("周杰伦/手动拷入.mp3", b"m" * 50)
        self._add_song(old)
        self._add_song(self._write("failed.mp3"), sid="9", status="failed")
        plan = self.ho.preview(rename=True, move=True)
        self.assertEqual([it["old_path"] for it in plan["items"]], [str(old)])
        res = self.ho.apply(True, True, [it["key"] for it in plan["items"]])
        self.assertEqual(res["done"], 1)
        self.assertTrue(manual.is_file())
        self.assertEqual(manual.read_bytes(), b"m" * 50)

    def test_failure_does_not_stop_remaining_items(self):
        """失败后继续处理其余已选项（0.11.3 有意变更）。

        旧行为首条失败即 break，前端只看到 done/failed 计数，会误以为全部处理完。
        """
        old1 = self._write("one.mp3")
        old2 = self._write("two.mp3")
        self._add_song(old1, sid="1", name="晴天")
        self._add_song(old2, sid="2", name="十年")
        plan = self.ho.preview(rename=True, move=True)
        keys = [it["key"] for it in plan["items"]]
        self.assertEqual(len(keys), 2)
        calls = []

        def boom(item, base):
            calls.append(item["key"])
            raise RuntimeError("模拟磁盘错误")

        with mock.patch.object(self.ho, "_execute", side_effect=boom):
            res = self.ho.apply(True, True, keys)
        self.assertEqual(len(calls), 2)          # 两条都尝试过
        self.assertEqual(res["done"], 0)
        self.assertEqual(res["failed"], 2)
        self.assertEqual(len(res["results"]), 2)
        self.assertTrue(old1.exists() and old2.exists())

    def test_db_failure_rolls_back_file(self):
        old = self._write("old.mp3")
        self._add_song(old)
        plan = self.ho.preview(rename=True, move=True)
        item = plan["items"][0]
        new = Path(item["new_path"])
        with mock.patch.object(self.ho, "db_conn", side_effect=RuntimeError("db down")):
            with self.assertRaises(RuntimeError):
                self.ho._execute(item, self.base)
        self.assertTrue(old.is_file())
        self.assertFalse(new.exists())

    def test_apply_rejects_paths_outside_output(self):
        outside = (self.tmpdir / "outside.mp3")
        outside.write_bytes(b"x" * 100)
        self._add_song(outside)
        plan = self.ho.preview(rename=True, move=True)
        item = plan["items"][0]
        self.assertEqual(item["result"], "outside_output")
        res = self.ho.apply(True, True, [item["key"]], include_unverified=True)
        self.assertEqual(res["done"], 0)
        self.assertTrue(outside.is_file())


if __name__ == "__main__":
    unittest.main()
