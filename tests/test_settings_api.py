"""PUT /api/settings 最小回归（覆盖 webapp/routes/api.py）。

code/tests 原本零覆盖 routes/api.py，因此 save_settings 合并冲突导致的
「msg 未赋值 + Setting.set 缺失」缺陷（P0-①）没被拦住。本套只补最小集：

1. 单字段保存 → 200 + 回读一致；
2. 多字段含 warns（数值钳制 / 回退）→ 200 + msg 拼接正确；
3. 非法 filename_template / existing_file_policy → 400 且**不部分写入**；
4. 旧开关与新策略冲突 → 400。

安全说明：先把 code/downloads.db 复制到临时数据目录再设 APP_DATA_DIR，
仅操作临时副本——app.py 的旧库迁移逻辑会把真实库 move 走。
"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "webapp"))

TMP = Path(tempfile.mkdtemp(prefix="settings_api_"))
DATA = TMP / "data"
DATA.mkdir(parents=True)
_real_db = ROOT / "downloads.db"
if _real_db.exists():
    shutil.copy2(_real_db, DATA / "downloads.db")
os.environ["APP_DATA_DIR"] = str(DATA)

import webapp.app as A  # noqa: E402
import models  # noqa: E402

_KEYS = ("max_retries", "default_playlist_limit", "filename_template",
         "existing_file_policy", "overwrite_existing")


class SettingsApiTest(unittest.TestCase):
    def setUp(self):
        # 直接模型访问一律走 app context：同进程其他测试模块会调 models.init_db
        # 改写进程级兜底路径，只有 app context 内的 DB_PATH 才指向本套的临时副本
        self.client = A.app.test_client()
        with A.app.app_context():
            user = models.get_user_by_username("admin")
            assert user is not None, "临时库副本里应存在 admin 账号"
            uid = user.id
            self._snapshot = {k: models.Setting.get(k, "") for k in _KEYS}
        with self.client.session_transaction() as s:
            s["uid"] = uid

    def tearDown(self):
        with A.app.app_context():
            for k, v in self._snapshot.items():
                models.Setting.set(k, v)

    def _put(self, payload):
        return self.client.put("/api/settings", json=payload)

    def _get(self):
        r = self.client.get("/api/settings")
        return r.get_json()["data"]

    def test_single_field_save_persists(self):
        r = self._put({"max_retries": "5"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        body = r.get_json()
        self.assertEqual(body["code"], 0)
        self.assertIn("设置已保存", body["msg"])
        self.assertEqual(self._get()["max_retries"], "5")

    def test_numeric_clamp_and_fallback_warns(self):
        r = self._put({"max_retries": "99", "default_playlist_limit": "abc"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        msg = r.get_json()["msg"]
        self.assertIn("设置已保存", msg)
        self.assertIn("已钳制到上限 10", msg)
        self.assertIn("已回退为默认值", msg)
        data = self._get()
        self.assertEqual(data["max_retries"], "10")
        self.assertEqual(data["default_playlist_limit"], "50")

    def test_invalid_filename_template_rejected_without_partial_write(self):
        before = self._get()["max_retries"]
        r = self._put({"filename_template": "{unknown_var}", "max_retries": "7"})
        self.assertEqual(r.status_code, 400, r.get_data(as_text=True))
        self.assertEqual(self._get()["max_retries"], before)
        self.assertEqual(self._get()["filename_template"],
                         self._snapshot["filename_template"] or "")

    def test_invalid_policy_rejected_without_partial_write(self):
        before = self._get()["max_retries"]
        r = self._put({"existing_file_policy": "bogus", "max_retries": "8"})
        self.assertEqual(r.status_code, 400, r.get_data(as_text=True))
        self.assertEqual(self._get()["max_retries"], before)

    def test_legacy_switch_conflicting_with_policy_rejected(self):
        r = self._put({"overwrite_existing": "true", "existing_file_policy": "smart"})
        self.assertEqual(r.status_code, 400, r.get_data(as_text=True))
        self.assertIn("冲突", r.get_json()["msg"])
        # 冲突时不落库任何字段
        self.assertEqual(self._get()["existing_file_policy"],
                         self._snapshot["existing_file_policy"] or "smart")

    def test_legacy_switch_with_overwrite_policy_allowed(self):
        r = self._put({"overwrite_existing": "true", "existing_file_policy": "overwrite"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        data = self._get()
        self.assertEqual(data["overwrite_existing"], "true")
        self.assertEqual(data["existing_file_policy"], "overwrite")


if __name__ == "__main__":
    unittest.main()
