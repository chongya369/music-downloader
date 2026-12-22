"""导入清单解析与匹配打分单元测试（标准库 unittest）。"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import import_list as il  # noqa: E402


class DecodeAndFormatTest(unittest.TestCase):
    def test_decode_utf8_bom_and_gbk(self):
        self.assertEqual(il.decode_bytes("\ufeff歌名,歌手\n晴天,周杰伦".encode("utf-8")), "歌名,歌手\n晴天,周杰伦")
        self.assertEqual(il.decode_bytes("歌名,歌手\n晴天,周杰伦".encode("gbk")), "歌名,歌手\n晴天,周杰伦")

    def test_detect_format(self):
        self.assertEqual(il.detect_format("a.csv", ""), "csv")
        self.assertEqual(il.detect_format("a.m3u8", ""), "m3u8")
        self.assertEqual(il.detect_format("a.m3u", ""), "m3u8")
        self.assertEqual(il.detect_format("a.txt", ""), "txt")
        self.assertEqual(il.detect_format("", "#EXTM3U\n#EXTINF:1,A - B\nB.flac"), "m3u8")
        self.assertEqual(il.detect_format("", "歌名,歌手,专辑\n晴天,周杰伦,叶惠美"), "csv")


class ParseTest(unittest.TestCase):
    def test_csv_with_header(self):
        text = "歌名,歌手,专辑,时长(秒)\n晴天,周杰伦,叶惠美,269\n十年,陈奕迅,,\n\n,无歌名,,\n"
        rows = il.parse_csv(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], {"title": "晴天", "artist": "周杰伦", "album": "叶惠美", "duration": 269})
        self.assertEqual(rows[1]["duration"], 0)

    def test_csv_no_header_positional(self):
        rows = il.parse_csv("晴天,周杰伦,叶惠美,269\n十年,陈奕迅,,")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["title"], "晴天")

    def test_csv_tab_delimited(self):
        rows = il.parse_csv("歌名\t歌手\t专辑\n晴天\t周杰伦\t叶惠美")
        self.assertEqual(rows[0]["artist"], "周杰伦")

    def test_csv_gbk_bytes(self):
        data = "歌名,歌手,专辑\n晴天,周杰伦,叶惠美\n".encode("gbk")
        rows = il.parse_file("list.csv", data)
        self.assertEqual(rows[0]["title"], "晴天")

    def test_m3u8(self):
        text = (
            "#EXTM3U\n"
            "#EXTINF:269,周杰伦 - 晴天\n"
            "#EXTALB:叶惠美\n"
            "晴天.flac\n"
            "#EXTINF:-1,陈奕迅 - 十年\n"
            "十年.flac\n"
        )
        rows = il.parse_m3u(text)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0], {"title": "晴天", "artist": "周杰伦", "album": "叶惠美", "duration": 269})
        self.assertEqual(rows[1]["artist"], "陈奕迅")
        self.assertEqual(rows[1]["album"], "")
        self.assertEqual(rows[1]["duration"], 0)

    def test_txt_tab_and_comma(self):
        rows = il.parse_txt("# 注释\n晴天\t周杰伦\t叶惠美\t269\n十年,陈奕迅\n")
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["album"], "叶惠美")
        self.assertEqual(rows[1]["artist"], "陈奕迅")

    def test_dedupe(self):
        rows = il.parse_text("歌名,歌手\n晴天,周杰伦\n晴天,周杰伦\n十年,陈奕迅")
        self.assertEqual(len(rows), 2)


class ScoreTest(unittest.TestCase):
    ROW = {"title": "晴天", "artist": "周杰伦", "album": "叶惠美"}

    def cand(self, name="晴天", artists="周杰伦", album="叶惠美", platform="qq"):
        return {"id": "1", "name": name, "artists": artists, "album": album, "fee": 0, "platform": platform}

    def test_exact_match(self):
        r = il.match_row(self.ROW, [self.cand()])
        self.assertEqual(r["status"], "matched")
        self.assertEqual(r["score"], 100)
        self.assertEqual(r["selected"]["id"], "1")

    def test_live_version_penalized(self):
        r = il.match_row(self.ROW, [self.cand(name="晴天 (Live)")])
        self.assertLess(r["score"], 80)
        self.assertIn(r["status"], ("needs_confirm", "not_found"))

    def test_title_mismatch_not_found(self):
        r = il.match_row(self.ROW, [self.cand(name="七里香")])
        self.assertEqual(r["status"], "not_found")
        self.assertLess(r["score"], 50)

    def test_close_candidates_need_confirm(self):
        cands = [self.cand(), self.cand(album="叶惠美 (特别版)")]
        # 两个候选分数相差 ≤5（专辑仅差 10 分以内时）：构造同分候选
        cands = [self.cand(), dict(self.cand(), id="2", album="叶惠美")]
        r = il.match_row(self.ROW, cands)
        self.assertEqual(r["status"], "needs_confirm")
        self.assertIn("接近", r["reason"])

    def test_album_mismatch_still_matched(self):
        r = il.match_row(self.ROW, [self.cand(album="其他专辑")])
        self.assertEqual(r["status"], "matched")
        self.assertEqual(r["score"], 90)

    def test_artist_missing_lowers_score(self):
        r = il.match_row({"title": "晴天", "artist": "", "album": ""}, [self.cand()])
        self.assertEqual(r["score"], 60)
        self.assertEqual(r["status"], "needs_confirm")

    def test_keyword(self):
        self.assertEqual(il.build_search_keyword({"title": "晴天", "artist": "周杰伦"}), "晴天 周杰伦")
        self.assertEqual(il.build_search_keyword({"title": "晴天", "artist": ""}), "晴天")


class TemplateTest(unittest.TestCase):
    def test_templates_present(self):
        for key in ("csv", "m3u8", "txt"):
            self.assertIn(key, il.TEMPLATES)
        self.assertIn("歌名,歌手,专辑,时长(秒)", il.TEMPLATE_CSV)
        self.assertTrue(il.TEMPLATE_M3U8.startswith("#EXTM3U"))
        self.assertTrue(il.AI_GUIDE)


if __name__ == "__main__":
    unittest.main()
