"""文件名模板单元测试（标准库 unittest）。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import filename_template as ft  # noqa: E402

CTX = {
    "artist": "周杰伦",
    "artists": "周杰伦",
    "title": "晴天",
    "album": "叶惠美",
    "year": "2003",
    "platform": "qq",
}


class ValidateTest(unittest.TestCase):
    def test_empty_is_legal(self):
        self.assertEqual(ft.validate(""), "")
        self.assertEqual(ft.validate("   "), "")

    def test_presets_legal(self):
        for tpl in (
            "{title}-{artists}-{album}",
            "{title}-{artists}",
            "{artists}-{title}-{album}",
            "{artists} - {title} [{album}]",
        ):
            self.assertEqual(ft.validate(tpl), "", tpl)

    def test_unknown_var(self):
        self.assertIn("未知文件名模板变量", ft.validate("{title}-{foo}"))

    def test_empty_var_name(self):
        self.assertTrue(ft.validate("{title}-{}"))

    def test_unbalanced_brace(self):
        self.assertTrue(ft.validate("{title"))

    def test_path_separator_rejected(self):
        self.assertTrue(ft.validate("{artists}/{title}"))
        self.assertTrue(ft.validate("{artists}\\{title}"))

    def test_no_variable_rejected(self):
        self.assertTrue(ft.validate("fixed-name"))

    def test_only_album_rejected(self):
        self.assertTrue(ft.validate("{album}-{year}"))

    def test_too_long_rejected(self):
        self.assertTrue(ft.validate("{title}" * 20))


class RenderTest(unittest.TestCase):
    def test_title_artist_album(self):
        self.assertEqual(
            ft.render("{title}-{artists}-{album}", CTX, "flac"),
            "晴天-周杰伦-叶惠美.flac",
        )

    def test_missing_album_drops_trailing_separator(self):
        ctx = dict(CTX, album="")
        self.assertEqual(
            ft.render("{title}-{artists}-{album}", ctx, "flac"),
            "晴天-周杰伦.flac",
        )

    def test_bracket_group_dropped_when_album_blank(self):
        ctx = dict(CTX, album="")
        self.assertEqual(
            ft.render("{artists} - {title} [{album}]", ctx, "mp3"),
            "周杰伦 - 晴天.mp3",
        )

    def test_bracket_group_kept_when_album_present(self):
        self.assertEqual(
            ft.render("{artists} - {title} [{album}]", CTX, "flac"),
            "周杰伦 - 晴天 [叶惠美].flac",
        )

    def test_empty_middle_variable_collapses_separator(self):
        ctx = dict(CTX, album="")
        self.assertEqual(
            ft.render("{title} - {album} - {artists}", ctx, "flac"),
            "晴天 - 周杰伦.flac",
        )

    def test_empty_artist_drops_leading_separator(self):
        ctx = dict(CTX, artists="", artist="")
        self.assertEqual(
            ft.render("{artists}-{title}", ctx, "flac"),
            "晴天.flac",
        )

    def test_illegal_chars_sanitized(self):
        ctx = dict(CTX, title='A/B:C*D?"E"<F>|G')
        out = ft.render("{title}-{artists}", ctx, "flac")
        for ch in '/:*?"<>|':
            self.assertNotIn(ch, out)

    def test_windows_reserved_name(self):
        ctx = dict(CTX, title="CON")
        self.assertEqual(ft.render("{title}", ctx, "mp3"), "_CON.mp3")

    def test_long_name_truncated(self):
        ctx = dict(CTX, title="长" * 100)
        out = ft.render("{title}-{artists}", ctx, "flac")
        self.assertTrue(out.endswith(".flac"))
        self.assertLessEqual(len(out[:-5]), 80)

    def test_empty_template_returns_empty(self):
        self.assertEqual(ft.render("", CTX, "flac"), "")

    def test_invalid_template_returns_empty(self):
        self.assertEqual(ft.render("{title}/{artists}", CTX, "flac"), "")

    def test_year_and_platform(self):
        self.assertEqual(
            ft.render("{artist}-{year}-{platform}-{title}", CTX, "flac"),
            "周杰伦-2003-qq-晴天.flac",
        )

    def test_no_extension(self):
        self.assertEqual(ft.render_base("{title}-{artists}", CTX), "晴天-周杰伦")


if __name__ == "__main__":
    unittest.main()
