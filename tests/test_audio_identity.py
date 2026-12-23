"""本地音频身份识别与同名文件判定测试（core/audio_identity）。"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import audio_identity as ai  # noqa: E402


def probe(title="", artist="", quality="", quality_rank=0, size=100, source="tag"):
    def _fn(path):
        return {
            "path": str(path), "title": title, "artist": artist,
            "quality": quality, "quality_rank": quality_rank, "size": size,
            "source": source,
        }
    return _fn


class QualityTest(unittest.TestCase):
    def test_infer_lossless_and_hires(self):
        self.assertEqual(ai.infer_quality(".flac", 900000, 44100, 16), "lossless")
        self.assertEqual(ai.infer_quality(".flac", 2000000, 96000, 24), "hires")
        self.assertEqual(ai.infer_quality(".wav", 0, 48000, 24), "hires")
        self.assertEqual(ai.infer_quality(".ape", 0, 44100, 16), "lossless")

    def test_infer_lossy_by_bitrate(self):
        # mutagen 的 bitrate 为 bps，函数内部自动折算
        self.assertEqual(ai.infer_quality(".mp3", 320000, 44100, 0), "exhigh")
        self.assertEqual(ai.infer_quality(".mp3", 192000, 44100, 0), "higher")
        self.assertEqual(ai.infer_quality(".m4a", 128000, 44100, 0), "standard")
        self.assertEqual(ai.infer_quality(".mp3", 0, 44100, 0), "")

    def test_rank_and_lossless(self):
        self.assertGreater(ai.quality_rank("lossless"), ai.quality_rank("exhigh"))
        self.assertGreater(ai.quality_rank("hires"), ai.quality_rank("lossless"))
        self.assertFalse(ai.is_lossless("FLAC"))  # 档位键才是合法值，格式名不算
        self.assertTrue(ai.is_lossless("lossless"))
        self.assertFalse(ai.is_lossless("exhigh"))
        self.assertEqual(ai.quality_rank("unknown"), 0)


class SameTrackTest(unittest.TestCase):
    def test_same_title_artist(self):
        self.assertTrue(ai.same_track("晴天", "周杰伦", "晴天", "周杰伦"))

    def test_live_is_different_version(self):
        self.assertFalse(ai.same_track("晴天 (Live)", "周杰伦", "晴天", "周杰伦"))
        self.assertTrue(ai.same_track("晴天(Live)", "周杰伦", "晴天 (live)", "周杰伦"))

    def test_different_song_or_artist(self):
        self.assertFalse(ai.same_track("晴天", "周杰伦", "七里香", "周杰伦"))
        self.assertFalse(ai.same_track("晴天", "周杰伦", "晴天", "某翻唱"))
        self.assertTrue(ai.same_track("珊瑚海", "周杰伦/Lara", "珊瑚海", "Lara"))

    def test_missing_artists_never_same_track(self):
        # 双方歌手都为空时集合相等，也不得判为同曲
        self.assertFalse(ai.same_track("晴天", "", "晴天", ""))
        self.assertFalse(ai.same_track("晴天", "", "晴天", "周杰伦"))
        self.assertFalse(ai.same_track("晴天", "周杰伦", "晴天", ""))


class ClassifyTest(unittest.TestCase):
    def test_same_track_higher_or_equal_quality_is_adopt(self):
        res = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", target_quality="exhigh",
            probe=probe("晴天", "周杰伦", "lossless", 4))
        self.assertEqual(res["action"], "adopt")
        self.assertTrue(res["same"])
        self.assertIn("跳过下载", res["reason"])

    def test_same_track_lower_quality_overwrites(self):
        res = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", target_quality="lossless",
            probe=probe("晴天", "周杰伦", "exhigh", 3))
        self.assertEqual(res["action"], "overwrite")
        self.assertTrue(res["same"])

    def test_same_track_unknown_quality_is_adopt(self):
        res = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", target_quality="lossless",
            probe=probe("晴天", "周杰伦", "", 0))
        self.assertEqual(res["action"], "adopt")

    def test_require_quality_blocks_unknown_quality_adopt(self):
        """升级替换任务（require_quality=True）：音质不可识别不得 adopt。

        否则任务判成功、按空音质入库、旧文件随后被删除——用户以为升到了无损，
        实际保留的仍是原来那份。
        """
        res = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", target_quality="lossless",
            probe=probe("晴天", "周杰伦", "", 0), require_quality=True)
        self.assertEqual(res["action"], "conflict")
        self.assertIn("音质无法识别", res["reason"])

    def test_require_quality_still_allows_known_quality(self):
        # 音质可识别时不受影响：已达目标 → adopt，低于目标 → overwrite
        res = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", target_quality="lossless",
            probe=probe("晴天", "周杰伦", "lossless", 4), require_quality=True)
        self.assertEqual(res["action"], "adopt")
        res2 = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", target_quality="lossless",
            probe=probe("晴天", "周杰伦", "exhigh", 3), require_quality=True)
        self.assertEqual(res2["action"], "overwrite")

    def test_different_track_is_conflict(self):
        res = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", target_quality="lossless",
            probe=probe("七里香", "周杰伦", "lossless", 4))
        self.assertEqual(res["action"], "conflict")
        self.assertFalse(res["same"])
        self.assertIn("其他歌曲", res["reason"])

    def test_policy_overwrite_always_overwrites(self):
        res = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", target_quality="lossless",
            policy="overwrite", probe=probe("七里香", "周杰伦", "lossless", 4))
        self.assertEqual(res["action"], "overwrite")

    def test_policy_stop_always_conflicts(self):
        res = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", target_quality="lossless",
            policy="stop", probe=probe("晴天", "周杰伦", "lossless", 4))
        self.assertEqual(res["action"], "conflict")
        self.assertIn("停下", res["reason"])

    def test_unreadable_matches_by_expected_size(self):
        res = ai.classify_existing(
            "x.mp3", title="晴天", artists="周杰伦", target_quality="exhigh",
            expected_size=5000, probe=probe("", "", "", 0, size=5200, source=""))
        self.assertEqual(res["action"], "adopt")

    def test_unreadable_without_size_is_conflict(self):
        res = ai.classify_existing(
            "x.mp3", title="晴天", artists="周杰伦", target_quality="exhigh",
            probe=probe("", "", "", 0, size=0, source=""))
        self.assertEqual(res["action"], "conflict")

    def test_filename_album_suffix_is_not_version_tag(self):
        # 无标签文件按默认命名「周杰伦 - 晴天 [叶惠美].flac」解析：末尾方括号是专辑
        res = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", album="叶惠美",
            target_quality="lossless",
            probe=probe("晴天 [叶惠美]", "周杰伦", "exhigh", 3, source="filename"))
        self.assertEqual(res["action"], "overwrite")
        self.assertTrue(res["same"])

    def test_filename_square_bracket_version_tag_kept(self):
        # 括号内容不是候选专辑名时保留为版本标记，不误判为同曲
        res = ai.classify_existing(
            "x.flac", title="晴天", artists="周杰伦", album="叶惠美",
            target_quality="lossless",
            probe=probe("晴天 [Live]", "周杰伦", "lossless", 4, source="filename"))
        self.assertEqual(res["action"], "conflict")
        self.assertFalse(res["same"])


if __name__ == "__main__":
    unittest.main()
