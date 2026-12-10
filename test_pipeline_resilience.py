import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from validate_outputs import validate_canonical_sentences, auto_heal_canonical_quotes
from dynamic_aligner import bridge_anchored_short_gaps
from universal_runner import auto_trim_commercial_intro_bumper


class TestPipelineResilience(unittest.TestCase):
    def test_chicago_style_multi_paragraph_quotes_pass(self):
        """Standard English multi-paragraph speech quotes open each continuing paragraph with “ without closing the previous one."""
        items = [
            {"id": "s-0", "elem_idx": 1, "tag": "p", "text": "He said: “Here is the first paragraph of my speech."},
            {"id": "s-1", "elem_idx": 1, "tag": "p", "text": "It continues with a second sentence."},
            {"id": "s-2", "elem_idx": 2, "tag": "p", "text": "“And here is the second paragraph continuing the same speaker."},
            {"id": "s-3", "elem_idx": 3, "tag": "p", "text": "“Finally, the third paragraph closes the quote.”"},
            {"id": "s-4", "elem_idx": 4, "tag": "blockquote", "text": "READY PLAYER ONE", "is_heading": True},
        ]
        errors = validate_canonical_sentences(items)
        self.assertEqual(errors, [], f"Multi-paragraph quotes should pass cleanly, got: {errors}")

    def test_genuine_unclosed_quote_still_caught_and_healed_cleanly(self):
        items = [
            {"id": "s-0", "elem_idx": 1, "tag": "p", "text": "She whispered, “Never look back."},
            {"id": "s-1", "elem_idx": 2, "tag": "p", "text": "The room fell completely silent."},
        ]
        errors = validate_canonical_sentences(items)
        self.assertTrue(any("Unclosed quote" in e for e in errors))

        healed = auto_heal_canonical_quotes([dict(x) for x in items])
        self.assertTrue(healed[0]["text"].endswith("”"))
        self.assertNotIn("””", healed[-1]["text"])
        self.assertEqual(validate_canonical_sentences(healed), [])

    def test_anchored_neighbor_bridge_repairs_short_words_only_with_acoustic_evidence(self):
        acoustic_words = [
            {"word": "Hello", "start": 1.0, "end": 1.4},
            {"word": "Artemis", "start": 2.0, "end": 2.6},
            {"word": "welcome", "start": 3.2, "end": 3.8},
            # Gap between 5.0 and 12.2 with numeric tail "105,000"
            {"word": "105,000", "start": 9.8, "end": 11.4},
            {"word": "Next", "start": 12.2, "end": 12.6},
        ]
        aligned = [
            {"id": "s-0", "text": "Hello.", "has_audio_match": True, "start": 1.0, "end": 1.4, "alignment_status": "validated", "word_spans": [{"word": "Hello.", "start": 1.0, "end": 1.4}]},
            {"id": "s-1", "text": "Art3mis?", "has_audio_match": False, "start": None, "end": None, "alignment_status": "not-applicable", "word_spans": [{"word": "Art3mis?", "start": None, "end": None}]},
            {"id": "s-2", "text": "Welcome.", "has_audio_match": True, "start": 3.2, "end": 3.8, "alignment_status": "validated", "word_spans": [{"word": "Welcome.", "start": 3.2, "end": 3.8}]},
            # No acoustic words between 3.8 and 4.5 -> should NOT be fabricated
            {"id": "s-3", "text": "Skipped line.", "has_audio_match": False, "start": None, "end": None, "alignment_status": "not-applicable", "word_spans": [{"word": "Skipped", "start": None, "end": None}, {"word": "line.", "start": None, "end": None}]},
            {"id": "s-4", "text": "10. IOI-637330", "has_audio_match": True, "start": 4.5, "end": 5.0, "alignment_status": "validated", "word_spans": [{"word": "10.", "start": 4.5, "end": 4.7}, {"word": "IOI-637330", "start": 4.7, "end": 5.0}]},
            {"id": "s-5", "text": "Next sentence.", "has_audio_match": True, "start": 12.2, "end": 12.6, "alignment_status": "validated", "word_spans": [{"word": "Next", "start": 12.2, "end": 12.4}, {"word": "sentence.", "start": 12.4, "end": 12.6}]},
        ]

        count = bridge_anchored_short_gaps(acoustic_words, aligned)
        self.assertEqual(count, 2)
        # s-1 bridged to real acoustic word "Artemis"
        self.assertTrue(aligned[1]["has_audio_match"])
        self.assertEqual(aligned[1]["alignment_status"], "validated")
        self.assertAlmostEqual(aligned[1]["start"], 2.0, places=2)
        self.assertAlmostEqual(aligned[1]["end"], 2.6, places=2)
        # s-3 has zero acoustic words in window -> must remain unmatched
        self.assertFalse(aligned[3]["has_audio_match"])
        # s-4 extended across spoken "105,000" so gap to s-5 drops below 6.0s
        self.assertAlmostEqual(aligned[4]["end"], 11.4, places=2)
        self.assertLess(aligned[5]["start"] - aligned[4]["end"], 6.0)

    def test_auto_trim_commercial_intro_bumper_preserves_original_and_shifts_words(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src_mp3 = tmp_dir / "original_001.mp3"
            # Generate 20s silent test MP3 via ffmpeg
            subprocess.run(
                ["ffmpeg", "-y", "-f", "lavfi", "-i", "anullsrc=r=22050:cl=mono", "-t", "20", "-c:a", "libmp3lame", "-b:a", "64k", str(src_mp3)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=True,
            )
            orig_size = src_mp3.stat().st_size

            dest_mp3 = tmp_dir / "chapter_01.mp3"
            os.symlink(src_mp3, dest_mp3)

            ac_path = tmp_dir / "ch01_acoustic_words.json"
            ac_words = [
                {"word": "This", "start": 0.5, "end": 0.8},
                {"word": "is", "start": 0.8, "end": 1.1},
                {"word": "Audible.", "start": 1.1, "end": 1.6},
                {"word": "Random", "start": 2.0, "end": 2.4},
                {"word": "House", "start": 2.4, "end": 2.8},
                {"word": "Audio", "start": 2.8, "end": 3.2},
                {"word": "presents", "start": 3.2, "end": 3.8},
                {"word": "Everyone", "start": 12.8, "end": 13.2},
                {"word": "my", "start": 13.2, "end": 13.5},
                {"word": "age", "start": 13.5, "end": 13.9},
                {"word": "remembers", "start": 13.9, "end": 14.5},
            ]
            ac_path.write_text(json.dumps({"words": ac_words}), encoding="utf-8")

            ana_path = tmp_dir / "ch01_analysis.json"
            ana_path.write_text(json.dumps([{"id": "s-0", "text": "Everyone my age remembers where they were."}]), encoding="utf-8")

            trimmed = auto_trim_commercial_intro_bumper(dest_mp3, ac_path, ana_path)
            self.assertAlmostEqual(trimmed, 12.0, places=1)
            self.assertFalse(dest_mp3.is_symlink())
            self.assertEqual(src_mp3.stat().st_size, orig_size, "Original source MP3 must never be mutated")

            shifted = json.loads(ac_path.read_text(encoding="utf-8"))["words"]
            self.assertEqual(shifted[0]["word"], "Everyone")
            self.assertAlmostEqual(shifted[0]["start"], 0.8, places=1)


if __name__ == "__main__":
    unittest.main()
