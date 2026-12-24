# -*- coding: utf-8 -*-
"""启动下载目录自愈（webapp/output_dir_sync.py）与四处直读点（D4）测试。

不 import webapp.app：每例用 models.init_db(None, 临时库) + base_dir/environ 注入。
覆盖方案《下载目录启动自愈写库-2026-12-24》§7 S1–S16 与 D4。
"""

import io
import logging
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
WEBAPP = ROOT / "webapp"
if str(WEBAPP) not in sys.path:
    sys.path.insert(0, str(WEBAPP))

import models  # noqa: E402
from core import paths as paths_mod  # noqa: E402
from core.paths import (  # noqa: E402
    default_output_dir,
    probe_writable,
    resolve_output_dir,
    runtime_root,
)
import output_dir_sync as sync_mod  # noqa: E402


@contextmanager
def _capture_logs():
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    lg = logging.getLogger("output_dir_sync")
    old_level = lg.level
    lg.addHandler(handler)
    lg.setLevel(logging.DEBUG)
    try:
        yield stream
    finally:
        lg.removeHandler(handler)
        lg.setLevel(old_level)


class OutputDirSyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp_obj = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmp_obj.name)
        models.init_db(None, str(self.tmp / "test.db"))
        self.base = self.tmp / "base"
        self.base.mkdir()
        self.target = (self.base / "downloads").resolve()
        self.gw = {"FNNAS_GATEWAY_SOCKET": str(self.tmp / "gw.sock"),
                   "APP_DATA_DIR": str(self.tmp / "appdata")}
        self.gw_target = (self.tmp / "appdata" / "downloads").resolve()

    def tearDown(self):
        self.tmp_obj.cleanup()

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    def _set_out(self, value):
        models.Setting.set("output_dir", value)

    def _out(self):
        return models.Setting.get("output_dir", "")

    def _prev(self):
        return models.Setting.get("output_dir_previous", "")

    def _has_prev(self):
        return "output_dir_previous" in models.Setting.get_all()

    def _sync(self, **kw):
        kw.setdefault("base_dir", self.base)
        kw.setdefault("retry_delay_s", 0)
        kw.setdefault("retry_times", 0)
        kw.setdefault("environ", {})
        return sync_mod.sync_startup_output_dir(**kw)

    def _assert_contract(self, res):
        self.assertEqual(set(res.keys()),
                         {"changed", "old", "new", "reason", "fallback", "error"})
        self.assertIsInstance(res["changed"], bool)
        self.assertIsInstance(res["old"], str)
        self.assertIsInstance(res["new"], str)
        self.assertIsInstance(res["reason"], str)
        self.assertIsInstance(res["fallback"], bool)
        self.assertTrue(res["error"] is None or isinstance(res["error"], str))
        if res["error"] is None:
            self.assertEqual(res["new"], self._out())
        else:
            self.assertEqual(res["new"], res["old"])

    # ------------------------------------------------------------------
    # S1–S16
    # ------------------------------------------------------------------
    def test_s1_configured_dir_exists_no_write(self):
        d = self.tmp / "existing"
        d.mkdir()
        self._set_out(str(d))
        res = self._sync()
        self._assert_contract(res)
        self.assertEqual(res, {"changed": False, "old": str(d), "new": str(d),
                               "reason": "", "fallback": False, "error": None})
        self.assertEqual(self._out(), str(d))
        self.assertFalse(self._has_prev())

    def test_s2_missing_dir_writes_target_and_second_start_noop(self):
        gone = str(self.tmp / "gone")
        self._set_out(gone)
        res = self._sync()
        self._assert_contract(res)
        self.assertTrue(res["changed"])
        self.assertEqual(res["old"], gone)
        self.assertEqual(res["new"], str(self.target))
        self.assertEqual(res["reason"], "missing")
        self.assertTrue(res["fallback"])
        self.assertIsNone(res["error"])
        self.assertEqual(self._out(), str(self.target))
        self.assertEqual(self._prev(), gone)
        self.assertTrue(self.target.is_dir())
        # 二次启动：raw 已是 target 绝对路径 → 短路，不再回退/重写
        res2 = self._sync()
        self._assert_contract(res2)
        self.assertFalse(res2["changed"])
        self.assertEqual(res2["reason"], "already_target")
        self.assertEqual(res2["old"], str(self.target))
        self.assertEqual(self._prev(), gone)

    def test_s3_gateway_default_raw_writes_appdata_target(self):
        # fpk 占位目录场景：<base>/downloads 已存在，但写库必须是数据卷 target
        self.target.mkdir(parents=True)
        self._set_out("downloads")
        res = self._sync(environ=dict(self.gw))
        self._assert_contract(res)
        self.assertTrue(res["changed"])
        self.assertEqual(res["reason"], "default_raw")
        self.assertEqual(res["new"], str(self.gw_target))
        self.assertNotEqual(res["new"], str(self.target))
        self.assertEqual(self._out(), str(self.gw_target))
        self.assertEqual(self._prev(), "downloads")
        self.assertTrue(self.gw_target.is_dir())
        self.assertTrue(self.target.is_dir())

    def test_s4_non_gateway_default_raw_variants_no_write(self):
        variants = ["", "downloads", "./downloads", "downloads/"]
        if os.name == "nt":
            variants += ["Downloads", "DOWNLOADS"]
        variants.append("~/downloads")
        cwd = self.tmp / "cwd"
        cwd.mkdir()
        old_cwd = os.getcwd()
        old_env = {k: os.environ.get(k) for k in ("HOME", "USERPROFILE")}
        os.environ["HOME"] = str(self.base)
        os.environ["USERPROFILE"] = str(self.base)
        os.chdir(str(cwd))          # N1：CWD ≠ base_dir
        try:
            for raw in variants:
                with self.subTest(raw=raw):
                    self._set_out(raw)
                    res = self._sync()
                    self._assert_contract(res)
                    self.assertFalse(res["changed"], raw)
                    self.assertEqual(res["reason"], "default_raw", raw)
                    self.assertEqual(res["old"], raw, raw)
                    self.assertEqual(self._out(), raw, raw)
                    self.assertFalse(self._has_prev(), raw)
        finally:
            os.chdir(old_cwd)
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_s5_not_dir_fallback_writes(self):
        f = self.tmp / "plain.txt"
        f.write_text("x", encoding="utf-8")
        self._set_out(str(f))
        res = self._sync()
        self._assert_contract(res)
        self.assertTrue(res["changed"])
        self.assertEqual(res["reason"], "not_dir")
        self.assertTrue(res["fallback"])
        self.assertEqual(res["new"], str(self.target))
        self.assertEqual(self._prev(), str(f))
        self.assertTrue(f.is_file())

    def test_s6_default_dir_uncreatable_no_write_error(self):
        blocked_base = self.tmp / "blocked_base"
        blocked_base.mkdir()
        (blocked_base / "downloads").write_text("not a dir", encoding="utf-8")
        gone = str(self.tmp / "gone6")
        self._set_out(gone)
        with _capture_logs() as stream:
            res = self._sync(base_dir=blocked_base)
        self._assert_contract(res)
        self.assertFalse(res["changed"])
        self.assertEqual(res["reason"], "error")
        self.assertIsNotNone(res["error"])
        self.assertEqual(res["old"], gone)
        self.assertEqual(res["new"], gone)
        self.assertEqual(self._out(), gone)
        self.assertFalse(self._has_prev())
        logs = stream.getvalue()
        self.assertIn("默认下载目录不可创建", logs)
        self.assertNotIn("默认下载目录不可写", logs)

    def test_s7_default_dir_unwritable_probe_failed(self):
        self.target.mkdir(parents=True)
        gone = str(self.tmp / "gone7")
        self._set_out(gone)
        real_mkstemp = paths_mod.tempfile.mkstemp

        def _deny(*a, **kw):
            raise PermissionError(13, "Permission denied")

        paths_mod.tempfile.mkstemp = _deny
        try:
            with _capture_logs() as stream:
                res = self._sync()
        finally:
            paths_mod.tempfile.mkstemp = real_mkstemp
        self._assert_contract(res)
        self.assertFalse(res["changed"])
        self.assertEqual(res["reason"], "probe_failed")
        self.assertTrue(res["fallback"])
        self.assertIsNotNone(res["error"])
        self.assertIn("不可写", res["error"])
        self.assertEqual(self._out(), gone)
        self.assertFalse(self._has_prev())
        logs = stream.getvalue()
        self.assertIn("默认下载目录不可写", logs)
        self.assertNotIn("默认下载目录不可创建", logs)
        self.assertFalse(list(self.target.glob(".deen_rw_*")))

    def test_s8_recheck_hit_no_write_no_archive(self):
        late = self.tmp / "late_dir"
        self._set_out(str(late))
        calls = []

        class _FakeTime:
            def sleep(self, s):
                calls.append(s)
                late.mkdir(parents=True, exist_ok=True)

        with mock.patch.object(sync_mod, "time", _FakeTime()):
            res = self._sync(retry_delay_s=0.001, retry_times=2)
        self._assert_contract(res)
        self.assertFalse(res["changed"])
        self.assertEqual(res["reason"], "recheck_hit")
        self.assertTrue(res["fallback"])
        self.assertIsNone(res["error"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(self._out(), str(late))
        self.assertFalse(self._has_prev())

    def test_s9_archive_contract_and_atomic_rollback(self):
        gone = str(self.tmp / "gone9")
        self._set_out(gone)
        res = self._sync()
        self._assert_contract(res)
        self.assertTrue(res["changed"])
        self.assertEqual(self._prev(), gone)
        self.assertNotIn("output_dir_previous", models.DEFAULT_SETTINGS)
        # 原子性：写事务第二步失败 → 两键都不落库（留档也回滚）
        gone2 = str(self.tmp / "gone9b")
        self._set_out(gone2)
        with models.db_conn(write=True) as conn:
            conn.execute('DELETE FROM setting WHERE "key" = ?',
                         ("output_dir_previous",))
        orig_upsert = models._upsert_setting

        def _boom(conn, key, value):
            if key == "output_dir":
                raise sqlite3.OperationalError("disk I/O error")
            return orig_upsert(conn, key, value)

        with mock.patch.object(models, "_upsert_setting", _boom):
            res2 = self._sync()
        self._assert_contract(res2)
        self.assertFalse(res2["changed"])
        self.assertEqual(res2["reason"], "error")
        self.assertIsNotNone(res2["error"])
        self.assertEqual(self._out(), gone2)
        self.assertFalse(self._has_prev())

    def test_s10_path_helpers_and_target_override(self):
        appdata = self.tmp / "appdata10"
        # default_output_dir：双 env 才走网关数据卷
        self.assertEqual(
            default_output_dir(
                self.base,
                {"FNNAS_GATEWAY_SOCKET": "s", "APP_DATA_DIR": str(appdata)}),
            (appdata / "downloads").resolve())
        self.assertEqual(
            default_output_dir(self.base, {"APP_DATA_DIR": str(appdata)}),
            self.target)
        self.assertEqual(
            default_output_dir(self.base, {"FNNAS_GATEWAY_SOCKET": "s"}),
            self.target)
        self.assertEqual(default_output_dir(self.base, {}), self.target)
        # environ 注入：网关默认目录为数据卷 downloads
        out = resolve_output_dir(
            "", self.base, create_default=False,
            environ={"FNNAS_GATEWAY_SOCKET": "s",
                     "APP_DATA_DIR": str(appdata)})
        self.assertEqual(out.path, (appdata / "downloads").resolve())
        self.assertFalse(out.fallback)
        self.assertEqual(out.reason, "empty")
        # 显式 default_dir 覆盖
        other = self.tmp / "other_default"
        out2 = resolve_output_dir(str(self.tmp / "nope"), self.base,
                                  create_default=True, default_dir=other,
                                  environ={})
        self.assertEqual(out2.path, other.resolve())
        self.assertTrue(other.is_dir())
        self.assertTrue(out2.fallback)
        self.assertEqual(out2.reason, "missing")
        # runtime_root：源码态 = code 根；冻结态 = exe 所在目录
        self.assertEqual(runtime_root(), ROOT)
        exe_dir = self.tmp / "bin"
        exe_dir.mkdir()
        with mock.patch.object(sys, "frozen", True, create=True), \
                mock.patch.object(sys, "executable",
                                  str(exe_dir / "deen.exe")):
            self.assertEqual(runtime_root(), exe_dir.resolve())
        # probe_writable 基本分支
        nested = self.tmp / "probe" / "nested"
        self.assertEqual(probe_writable(nested), "")
        self.assertTrue(nested.is_dir())
        self.assertEqual(probe_writable(nested), "")
        self.assertFalse(list(nested.glob(".deen_rw_*")))
        plain = self.tmp / "plain_probe.txt"
        plain.write_text("x", encoding="utf-8")
        self.assertIn("无法创建目录", probe_writable(plain))
        # configured 存在但 target 不存在：仍写库为 target（非 out.path）
        self.target.mkdir(parents=True, exist_ok=True)
        self._set_out("downloads")
        res = self._sync(environ={"FNNAS_GATEWAY_SOCKET": "s",
                                  "APP_DATA_DIR": str(appdata)})
        self._assert_contract(res)
        self.assertTrue(res["changed"])
        self.assertEqual(res["new"], str((appdata / "downloads").resolve()))
        self.assertTrue((appdata / "downloads").is_dir())

    def test_s11_short_circuit_already_target(self):
        class _NoSleep:
            def sleep(self, s):
                raise AssertionError("short-circuit 不应触发复核 sleep")

        # 非网关：raw 已是 target（目录不存在也不得复核/创建/留档）
        raw = str(self.target)
        self._set_out(raw)
        with mock.patch.object(sync_mod, "time", _NoSleep()):
            res = self._sync()
        self._assert_contract(res)
        self.assertFalse(res["changed"])
        self.assertEqual(res["reason"], "already_target")
        self.assertEqual(res["old"], raw)
        self.assertEqual(self._out(), raw)
        self.assertFalse(self._has_prev())
        self.assertFalse(self.target.exists())
        # 大小写变体（Windows 平台归一）
        if os.name == "nt":
            variant = str(self.target).upper()
            self._set_out(variant)
            with mock.patch.object(sync_mod, "time", _NoSleep()):
                res2 = self._sync()
            self._assert_contract(res2)
            self.assertFalse(res2["changed"])
            self.assertEqual(res2["reason"], "already_target")
            self.assertEqual(self._out(), variant)
        # 网关：raw 已是 appdata target（目录不存在）→ 同样短路
        self._set_out(str(self.gw_target))
        with mock.patch.object(sync_mod, "time", _NoSleep()):
            res3 = self._sync(environ=dict(self.gw))
        self.assertFalse(res3["changed"])
        self.assertEqual(res3["reason"], "already_target")
        self.assertFalse(self.gw_target.exists())
        self.assertFalse(self._has_prev())

    def test_s12_order_target_written_but_missing_dir(self):
        # 模拟旧首启段先执行：raw 已是 target 绝对路径但目录不存在
        raw = str(self.gw_target)
        self._set_out(raw)

        class _NoSleep:
            def sleep(self, s):
                raise AssertionError("不应复核阻塞")

        with mock.patch.object(sync_mod, "time", _NoSleep()):
            res = self._sync(environ=dict(self.gw))
        self._assert_contract(res)
        self.assertFalse(res["changed"])
        self.assertEqual(res["reason"], "already_target")
        self.assertFalse(self._has_prev())
        self.assertEqual(self._out(), raw)
        self.assertFalse(self.gw_target.exists())

    def test_s13_retry_switch_env_and_args(self):
        class _NoSleep:
            def sleep(self, s):
                raise AssertionError("retry 关闭时不应 sleep")

        gone = str(self.tmp / "gone13")
        self._set_out(gone)
        env = {"DEEN_OUTPUT_DIR_SYNC_RETRY_DELAY": "0",
               "DEEN_OUTPUT_DIR_SYNC_RETRY_TIMES": "0"}
        with mock.patch.object(sync_mod, "time", _NoSleep()):
            res = self._sync(environ=env, retry_delay_s=None,
                             retry_times=None)
        self._assert_contract(res)
        self.assertTrue(res["changed"])
        self.assertEqual(res["reason"], "missing")
        # 显式入参 0 同样不阻塞
        gone2 = str(self.tmp / "gone13b")
        self._set_out(gone2)
        with mock.patch.object(sync_mod, "time", _NoSleep()):
            res2 = self._sync(retry_delay_s=0, retry_times=0)
        self.assertTrue(res2["changed"])
        self.assertEqual(res2["reason"], "missing")

    def test_s14_exception_surface(self):
        gone = str(self.tmp / "gone14")
        self._set_out(gone)
        with mock.patch.object(sync_mod, "resolve_output_dir",
                               side_effect=ValueError("非法路径")):
            res = self._sync()
        self._assert_contract(res)
        self.assertFalse(res["changed"])
        self.assertEqual(res["reason"], "error")
        self.assertIn("非法路径", res["error"])
        self.assertEqual(self._out(), gone)
        # DB 读取异常：返回 error、不抛异常
        with mock.patch.object(
                models.Setting, "get",
                side_effect=sqlite3.OperationalError("database is locked")):
            res2 = self._sync()
        self.assertFalse(res2["changed"])
        self.assertEqual(res2["reason"], "error")
        self.assertIsNotNone(res2["error"])
        self.assertEqual(res2["old"], "")
        self.assertEqual(res2["new"], "")

    def test_s15_probe_consistency_with_api_checker(self):
        import routes.api as api_mod
        perm_msg = "当前设置下载目录无读写权限，请检查"
        ok_dir = self.tmp / "rw_ok"
        ok_dir.mkdir()
        self.assertEqual(probe_writable(ok_dir), "")
        self.assertEqual(api_mod._check_output_dir_writable(str(ok_dir)), "")
        self.assertFalse(list(ok_dir.glob(".deen_rw_*")))
        # 占位文件：两者均判不可用
        f = self.tmp / "rw_file.txt"
        f.write_text("x", encoding="utf-8")
        self.assertNotEqual(probe_writable(f), "")
        self.assertEqual(api_mod._check_output_dir_writable(str(f)), perm_msg)
        # 目录存在但不可写（模拟 mkstemp 失败）：两者判定一致
        ro_dir = self.tmp / "rw_ro"
        ro_dir.mkdir()
        real_mkstemp = paths_mod.tempfile.mkstemp

        def _deny(*a, **kw):
            raise PermissionError(13, "Permission denied")

        paths_mod.tempfile.mkstemp = _deny
        try:
            p_msg = probe_writable(ro_dir)
            a_msg = api_mod._check_output_dir_writable(str(ro_dir))
        finally:
            paths_mod.tempfile.mkstemp = real_mkstemp
        self.assertNotEqual(p_msg, "")
        self.assertEqual(a_msg, perm_msg)

    def test_s16_reasons_and_new_equals_db(self):
        allowed = {"", "default_raw", "already_target", "recheck_hit",
                   "missing", "not_dir", "probe_failed", "error"}
        d = self.tmp / "ok16"
        d.mkdir()
        self._set_out(str(d))
        r = self._sync()
        self._assert_contract(r)
        self.assertIn(r["reason"], allowed)
        gone = str(self.tmp / "gone16")
        self._set_out(gone)
        r = self._sync()
        self._assert_contract(r)
        self.assertIn(r["reason"], allowed)
        self.assertEqual(r["new"], str(self.target))
        self._set_out("downloads")
        r = self._sync()
        self._assert_contract(r)
        self.assertEqual(r["reason"], "default_raw")
        self.assertEqual(r["new"], "downloads")

    # ------------------------------------------------------------------
    # D4：四处直读点统一「仅有效目录」单根
    # ------------------------------------------------------------------
    def test_d4_effective_dir_single_root_boundaries(self):
        gw_keys = ("FNNAS_GATEWAY_SOCKET", "APP_DATA_DIR")
        clean_env = {k: v for k, v in os.environ.items() if k not in gw_keys}
        fake_root = self.tmp / "fake_root"
        missing_old = str(self.tmp / "old_device_music")
        old_file = self.tmp / "old_elsewhere" / "song.flac"
        old_file.parent.mkdir(parents=True)
        old_file.write_bytes(b"abc")
        self._set_out(missing_old)
        with mock.patch.dict(os.environ, clean_env, clear=True):
            import library as lib_mod
            import history_organize as ho_mod
            expected = (fake_root / "downloads").resolve()
            with mock.patch.object(lib_mod, "runtime_root",
                                   return_value=fake_root), \
                    mock.patch.object(ho_mod, "runtime_root",
                                      return_value=fake_root):
                self.assertEqual(lib_mod.output_dir(), expected)
                self.assertEqual(ho_mod._output_dir(), expected)
                self.assertFalse(expected.exists(), "只读边界不得创建默认目录")

            # import_manager.delete_batch：旧目录（有效目录之外）记录被跳过
            import import_store as store
            from import_manager import ImportManager
            bid = store.create_batch("D4", "text", "", "qq",
                                     [{"title": "晴天", "artist": "周杰伦"}])
            item = store.list_items(bid)[0]
            t = models.DownloadTask(platform="qq", song_id="d4s1",
                                    song_name="晴天", artists="周杰伦",
                                    status="done")
            with models.db_conn(write=True) as conn:
                pk = models.insert_task(conn, t)
            store.update_item(item["id"], status="enqueued", task_pk=pk)
            store.recount_batch(bid)
            with models.db_conn(write=True) as conn:
                conn.execute(
                    "INSERT INTO songs (id, platform, name, artists, quality, "
                    "file_path, file_size, status) VALUES (?,?,?,?,?,?,?, 'success')",
                    ("d4s1", "qq", "晴天", "周杰伦", "lossless",
                     str(old_file), 3),
                )
            mgr = ImportManager(task_manager=None)
            with mock.patch("import_manager.runtime_root",
                            return_value=fake_root):
                res = mgr.delete_batch(bid, delete_files=True)
            self.assertEqual(res["files_deleted"], 0)
            self.assertEqual(res["files_kept"], 1)
            self.assertTrue(old_file.exists())
            self.assertIsNotNone(models.get_success_song("d4s1", "qq"))

            # task_manager._cleanup_replaced_old_file：旧目录文件跳过不删
            import task_manager as tm_mod
            old_task_file = self.tmp / "old_task_dir" / "old.mp3"
            old_task_file.parent.mkdir(parents=True)
            old_task_file.write_bytes(b"old")
            new_file = self.tmp / "new.mp3"
            new_file.write_bytes(b"new")
            t2 = models.DownloadTask(
                platform="qq", song_id="d4s2", song_name="旧", artists="A",
                status="done", replace_old_path=str(old_task_file),
                replace_old_size=3, replace_delete_old=1)
            pk2 = models.create_task(t2)
            tm = tm_mod.TaskManager.__new__(tm_mod.TaskManager)
            with mock.patch.object(tm_mod, "runtime_root",
                                   return_value=fake_root):
                tm._cleanup_replaced_old_file(pk2, str(new_file))
            self.assertTrue(old_task_file.exists(), "旧目录文件应跳过不删")
            task = models.get_task(pk2)
            self.assertIn("下载目录之外", task.error_msg or "")


if __name__ == "__main__":
    unittest.main()
