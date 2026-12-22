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


if __name__ == "__main__":
    unittest.main()
