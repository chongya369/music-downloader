"""分类路径模板单元测试（标准库 unittest，无第三方依赖）。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import path_template as pt  # noqa: E402

CTX = {
    "artist": "周杰伦",
    "artists": "周杰伦",
    "album": "叶惠美",
    "title": "晴天",
    "year": "2003",
    "platform": "qq",
    "quality": "lossless",
    "playlist": "我喜欢的音乐",
}


class FlatTemplateTest(unittest.TestCase):
    """平铺保留值 __flat__：校验放行、渲染为空目录段。"""

    def test_flat_constant(self):
        self.assertEqual(pt.FLAT, "__flat__")

    def test_validate_accepts_flat(self):
        self.assertEqual(pt.validate("__flat__"), "")
        self.assertEqual(pt.validate("  __flat__  "), "")

    def test_validate_still_rejects_empty(self):
        self.assertTrue(pt.validate(""))
        self.assertTrue(pt.validate("   "))

    def test_render_flat_returns_no_segments(self):
        self.assertEqual(pt.render("__flat__", CTX), [])
        self.assertEqual(pt.render(" __flat__ ", CTX), [])

    def test_flat_has_no_variables(self):
        self.assertEqual(pt.variables("__flat__"), set())

    def test_flat_not_confused_with_literal_dir(self):
        # 其他非保留字面值仍按普通目录名渲染
        self.assertEqual(pt.render("平铺", CTX), ["平铺"])


class RegularTemplateTest(unittest.TestCase):
    """既有行为回归。"""

    def test_default_artist(self):
        self.assertEqual(pt.render("{artist}", CTX), ["周杰伦"])

    def test_multi_level(self):
        self.assertEqual(pt.render("{artist}/{album}", CTX), ["周杰伦", "叶惠美"])

    def test_blank_segment_dropped(self):
        ctx = dict(CTX, album="")
        self.assertEqual(pt.render("{artist}/{album}", ctx), ["周杰伦"])

    def test_invalid_falls_back_to_artist(self):
        self.assertEqual(pt.render("{unknown}", CTX), ["周杰伦"])

    def test_reject_bad_templates(self):
        for tpl in ("/abs", "C:/x", "a\\b", "a//b", "{artist}/", "{artist}/{artist}/{artist}/{artist}/{artist}/{artist}/{artist}"):
            self.assertTrue(pt.validate(tpl), tpl)


if __name__ == "__main__":
    unittest.main()
