import json
import os
import tempfile
import unittest
from pathlib import Path
try:
    import numpy as np
except ImportError:
    np = None

from dynamic_aligner import (
    align_sentences_with_audio,
    AcousticDegradationError,
    are_tokens_plausible,
    detect_voice_onset,
    calibrate_aligned_sentences_pcm,
)
from quality_gate import check_acoustic_lead_silence


class AcousticAlignmentRemediationTests(unittest.TestCase):
    def test_empty_acoustic_words_raises_degradation_error(self):
        """Defect 2: Dynamic aligner must fail fast with AcousticDegradationError when words is empty."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ac_path = root / "empty_acoustic.json"
            an_path = root / "analysis.json"
            out_path = root / "aligned.json"

            ac_path.write_text(json.dumps({"words": []}), encoding="utf-8")
            an_path.write_text(json.dumps([{"id": "s-1", "text": "Hello world."}]), encoding="utf-8")

            with self.assertRaises(AcousticDegradationError):
                align_sentences_with_audio(str(ac_path), str(an_path), str(out_path))

    def test_are_tokens_plausible_phonetic_and_numeric(self):
        """Test phonetic similarity and number word substitutions."""
        self.assertTrue(are_tokens_plausible(["Bill", "Stiritz"], ["Bill", "Sturrits"]))
        self.assertTrue(are_tokens_plausible(["Nineteen"], ["19"]))
        self.assertTrue(are_tokens_plausible(["twenty", "four"], ["24"]))
        self.assertFalse(are_tokens_plausible(["completely", "unrelated"], ["apples", "bananas"]))

    def test_backward_token_inspection_recovers_prefix_word_spans(self):
        """Defect 1: Backward token inspection recovers proper noun prefix timestamps instead of 10ms squishing."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ac_path = root / "acoustic.json"
            an_path = root / "analysis.json"
            out_path = root / "aligned.json"

            # Speaker said "Bill Sturrits had arrived"
            ac_words = [
                {"word": "Bill", "start": 1.0, "end": 1.3},
                {"word": "Sturrits", "start": 1.35, "end": 1.8},
                {"word": "had", "start": 1.9, "end": 2.1},
                {"word": "arrived", "start": 2.15, "end": 2.6},
            ]
            ac_path.write_text(json.dumps({"words": ac_words}), encoding="utf-8")
            an_path.write_text(json.dumps([{"id": "s-1", "text": "Bill Stiritz had arrived."}]), encoding="utf-8")

            results = align_sentences_with_audio(str(ac_path), str(an_path), str(out_path))
            self.assertEqual(len(results), 1)
            item = results[0]

            self.assertTrue(item.get("has_audio_match"))
            spans = item.get("word_spans", [])
            self.assertEqual(len(spans), 4)

            # Bill and Stiritz must have real acoustic durations (> 0.2s), not squished into 0.02s
            bill_span = spans[0]
            stiritz_span = spans[1]
            self.assertAlmostEqual(bill_span["start"], 1.0, delta=0.05)
            self.assertAlmostEqual(bill_span["end"], 1.3, delta=0.05)
            self.assertAlmostEqual(stiritz_span["start"], 1.35, delta=0.05)
            self.assertAlmostEqual(stiritz_span["end"], 1.8, delta=0.05)

            # Sentence start must encompass prefix words
            self.assertAlmostEqual(item["start"], 1.0, delta=0.05)

    def test_backward_token_inspection_with_numeric_variant(self):
        """Defect 1: Number word variation ('Nineteen' vs '19') properly recovered."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ac_path = root / "acoustic.json"
            an_path = root / "analysis.json"
            out_path = root / "aligned.json"

            ac_words = [
                {"word": "19", "start": 3.0, "end": 3.5},
                {"word": "people", "start": 3.6, "end": 3.9},
                {"word": "attended", "start": 4.0, "end": 4.5},
            ]
            ac_path.write_text(json.dumps({"words": ac_words}), encoding="utf-8")
            an_path.write_text(json.dumps([{"id": "s-1", "text": "Nineteen people attended."}]), encoding="utf-8")

            results = align_sentences_with_audio(str(ac_path), str(an_path), str(out_path))
            item = results[0]
            spans = item.get("word_spans", [])

            self.assertEqual(spans[0]["word"], "Nineteen")
            self.assertAlmostEqual(spans[0]["start"], 3.0, delta=0.05)
            self.assertAlmostEqual(spans[0]["end"], 3.5, delta=0.05)
            self.assertAlmostEqual(item["start"], 3.0, delta=0.05)

    @unittest.skipIf(np is None, "numpy not installed in environment")
    def test_pcm_voice_onset_detection_and_calibration(self):
        """Defect 1 & 3: 16kHz PCM RMS voice onset detection accurately finds onset and calibrates sentence start."""
        sr = 16000
        # 0.5s silence + 0.5s 440Hz sine wave tone
        silence = np.zeros(int(sr * 0.5), dtype=np.int16)
        t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False)
        tone = (np.sin(2 * np.pi * 440 * t) * 15000).astype(np.int16)
        pcm = np.concatenate([silence, tone])

        onset = detect_voice_onset(pcm, 0.0, 1.0, sr=sr)
        self.assertAlmostEqual(onset, 0.50, delta=0.03)

        # Calibrate aligned sentence starting at 0.0 with onset at 0.50 -> new_st should be 0.50 - 0.06 = 0.44
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            raw_pcm_path = root / "test_audio.pcm"
            wav_path = root / "test_audio.wav"
            # Write WAV file using standard wave module
            import wave
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm.tobytes())

            sentences = [{
                "id": "s-1",
                "text": "Test tone.",
                "has_audio_match": True,
                "start": 0.0,
                "end": 1.0,
                "raw_start": 0.0,
                "raw_end": 1.0,
                "word_spans": [{"word": "Test", "start": 0.0, "end": 0.5}, {"word": "tone.", "start": 0.5, "end": 1.0}]
            }]

            calibrated = calibrate_aligned_sentences_pcm(sentences, str(wav_path), headroom=0.06)
            self.assertAlmostEqual(calibrated[0]["start"], 0.44, delta=0.04)
            self.assertAlmostEqual(calibrated[0]["word_spans"][0]["start"], 0.44, delta=0.04)

    @unittest.skipIf(np is None, "numpy not installed in environment")
    def test_quality_gate_acoustic_lead_silence_validation(self):
        """Defect 3: Quality gate rejects un-calibrated lead silence exceeding 0.10s tolerance."""
        sr = 16000
        silence = np.zeros(int(sr * 0.5), dtype=np.int16)
        t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False)
        tone = (np.sin(2 * np.pi * 440 * t) * 15000).astype(np.int16)
        pcm = np.concatenate([silence, tone])

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wav_path = root / "test_audio.wav"
            import wave
            with wave.open(str(wav_path), "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(sr)
                wf.writeframes(pcm.tobytes())

            # Un-calibrated sentence: starts at 0.0s, voice starts at 0.50s (lead = 0.50s > 0.10s) -> FAIL
            uncalibrated = [{"has_audio_match": True, "start": 0.0, "end": 1.0}]
            fail_res = check_acoustic_lead_silence(uncalibrated, str(wav_path), max_lead=0.10)
            self.assertEqual(fail_res["status"], "failed")
            self.assertGreater(fail_res["mean_lead"], 0.40)

            # Calibrated sentence: starts at 0.44s, voice starts at 0.50s (lead = 0.06s <= 0.10s) -> PASS
            calibrated = [{"has_audio_match": True, "start": 0.44, "end": 1.0}]
            pass_res = check_acoustic_lead_silence(calibrated, str(wav_path), max_lead=0.10)
            self.assertEqual(pass_res["status"], "passed")
            self.assertLessEqual(pass_res["mean_lead"], 0.10)

    def test_structural_tabular_omission_marked_not_applicable(self):
        """Pillar 3: Unnarrated table rows marked is_tabular must be marked not-applicable and exempted."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ac_path = root / "acoustic.json"
            an_path = root / "analysis.json"
            out_path = root / "aligned.json"

            # Audio only narrates the intro sentence
            ac_path.write_text(json.dumps({
                "words": [
                    {"word": "Here", "start": 1.0, "end": 1.3},
                    {"word": "is", "start": 1.35, "end": 1.5},
                    {"word": "the", "start": 1.55, "end": 1.7},
                    {"word": "intro.", "start": 1.75, "end": 2.2},
                ]
            }), encoding="utf-8")

            # Text contains intro + unread table row
            an_path.write_text(json.dumps([
                {"id": "s-0", "text": "Here is the intro."},
                {"id": "s-1", "text": "Table 1. Triad across domains.", "is_tabular": True, "tag": "td"}
            ]), encoding="utf-8")

            results = align_sentences_with_audio(str(ac_path), str(an_path), str(out_path))
            self.assertEqual(len(results), 2)
            self.assertEqual(results[0]["alignment_status"], "validated")
            self.assertEqual(results[1]["alignment_status"], "not-applicable")
            self.assertEqual(results[1]["alignment_reason"], "structural_tabular_omitted_by_narrator")
            self.assertFalse(results[1]["has_audio_match"])
            self.assertTrue(results[1]["is_tabular"])

    def test_roman_numeral_conversion_up_to_fifty(self):
        """Test Roman numeral expansion up to 50 (I through L) for heading normalization."""
        from dynamic_aligner import tokenize_clean
        self.assertEqual(tokenize_clean("Chapter XVI."), ["chapter", "16"])
        self.assertEqual(tokenize_clean("Chapter XXI."), ["chapter", "21"])
        self.assertEqual(tokenize_clean("Chapter XXXIV."), ["chapter", "34"])
        self.assertEqual(tokenize_clean("Chapter L."), ["chapter", "50"])

    def test_repeated_vocal_chant_narrated_as_validated(self):
        """Chants/refrains repeated verbatim in text and audio must all be validated, not marked not-applicable."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ac_path = root / "acoustic.json"
            an_path = root / "analysis.json"
            out_path = root / "aligned.json"

            ac_words = [
                {"word": "He", "start": 1.0, "end": 1.3},
                {"word": "shouted.", "start": 1.4, "end": 1.8},
                {"word": "Four", "start": 2.0, "end": 2.4},
                {"word": "legs", "start": 2.4, "end": 2.7},
                {"word": "good,", "start": 2.7, "end": 3.0},
                {"word": "two", "start": 3.2, "end": 3.5},
                {"word": "legs", "start": 3.5, "end": 3.8},
                {"word": "better!", "start": 3.8, "end": 4.2},
                {"word": "Four", "start": 5.0, "end": 5.4},
                {"word": "legs", "start": 5.4, "end": 5.7},
                {"word": "good,", "start": 5.7, "end": 6.0},
                {"word": "two", "start": 6.2, "end": 6.5},
                {"word": "legs", "start": 6.5, "end": 6.8},
                {"word": "better!", "start": 6.8, "end": 7.2},
                {"word": "And", "start": 8.0, "end": 8.2},
                {"word": "stopped.", "start": 8.3, "end": 8.7},
            ]
            ac_path.write_text(json.dumps({"words": ac_words}), encoding="utf-8")
            an_path.write_text(json.dumps([
                {"id": "s-0", "text": "He shouted."},
                {"id": "s-1", "text": "Four legs good, two legs better!"},
                {"id": "s-2", "text": "Four legs good, two legs better!"},
                {"id": "s-3", "text": "And stopped."},
            ]), encoding="utf-8")

            results = align_sentences_with_audio(str(ac_path), str(an_path), str(out_path))
            self.assertEqual(len(results), 4)
            self.assertEqual(results[1]["alignment_status"], "validated")
            self.assertEqual(results[2]["alignment_status"], "validated")
            self.assertTrue(results[1]["has_audio_match"])
            self.assertTrue(results[2]["has_audio_match"])
            self.assertAlmostEqual(results[1]["start"], 2.0, delta=0.1)
            self.assertAlmostEqual(results[2]["start"], 5.0, delta=0.1)

    def test_tightly_bounded_window_single_word_recovery(self):
        """Isolated sentence in narrow acoustic gap (<= 6.0s) matching any acoustic token is narrated."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ac_path = root / "acoustic.json"
            an_path = root / "analysis.json"
            out_path = root / "aligned.json"

            ac_words = [
                {"word": "Gentlemen", "start": 10.0, "end": 10.5},
                {"word": "concluded", "start": 10.5, "end": 11.0},
                {"word": "Napoleon", "start": 11.0, "end": 11.5},
                {"word": "toast", "start": 11.5, "end": 12.0},
                {"word": "brim.", "start": 13.0, "end": 13.5},
                {"word": "Gentlemen", "start": 14.0, "end": 14.5},
                {"word": "here", "start": 14.5, "end": 15.0},
                {"word": "is", "start": 15.0, "end": 15.3},
                {"word": "toast", "start": 15.3, "end": 15.8},
            ]
            ac_path.write_text(json.dumps({"words": ac_words}), encoding="utf-8")
            an_path.write_text(json.dumps([
                {"id": "s-0", "text": "Gentlemen concluded Napoleon toast."},
                {"id": "s-1", "text": "Fill your glasses to the brim."},
                {"id": "s-2", "text": "Gentlemen here is toast."},
            ]), encoding="utf-8")

            results = align_sentences_with_audio(str(ac_path), str(an_path), str(out_path))
            self.assertEqual(len(results), 3)
            self.assertEqual(results[1]["alignment_status"], "validated")
            self.assertTrue(results[1]["has_audio_match"])
            self.assertAlmostEqual(results[1]["start"], 13.0, delta=1.5)

    def test_studio_retake_reconciliation_shifts_to_valid_take(self):
        """Studio Retake Invariant: When audio contains an unedited false start followed by a retake,
        sentences must shift to the final take and generate a skip range for the abandoned take."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ac_path = root / "acoustic.json"
            an_path = root / "analysis.json"
            out_path = root / "aligned.json"

            # Speaker records S0, then flubs S1 (Take 1 at 10.0s), then re-records S1 (Take 2 at 25.0s),
            # then smoothly continues into S2 at 35.0s.
            take1_words = [
                {"word": "Let", "start": 10.0, "end": 10.3},
                {"word": "us", "start": 10.3, "end": 10.5},
                {"word": "consider", "start": 10.5, "end": 11.0},
                {"word": "the", "start": 11.0, "end": 11.2},
                {"word": "null", "start": 11.2, "end": 11.6},
                {"word": "hypothesis", "start": 11.6, "end": 12.5},
                {"word": "deeply", "start": 12.5, "end": 13.0},
                {"word": "today", "start": 13.0, "end": 13.5},
                {"word": "and", "start": 13.5, "end": 13.8},
                {"word": "tomorrow", "start": 13.8, "end": 14.5},
                {"word": "in", "start": 14.5, "end": 14.8},
                {"word": "detail", "start": 14.8, "end": 15.5},
            ]
            take2_words = [
                {"word": "Let", "start": 25.0, "end": 25.3},
                {"word": "us", "start": 25.3, "end": 25.5},
                {"word": "consider", "start": 25.5, "end": 26.0},
                {"word": "the", "start": 26.0, "end": 26.2},
                {"word": "null", "start": 26.2, "end": 26.6},
                {"word": "hypothesis", "start": 26.6, "end": 27.5},
                {"word": "deeply", "start": 27.5, "end": 28.0},
                {"word": "today", "start": 28.0, "end": 28.5},
                {"word": "and", "start": 28.5, "end": 28.8},
                {"word": "tomorrow", "start": 28.8, "end": 29.5},
                {"word": "in", "start": 29.5, "end": 29.8},
                {"word": "detail", "start": 29.8, "end": 30.5},
            ]
            s2_words = [
                {"word": "Only", "start": 31.0, "end": 31.4},
                {"word": "now", "start": 31.4, "end": 31.8},
                {"word": "we", "start": 31.8, "end": 32.1},
                {"word": "proceed", "start": 32.1, "end": 32.8},
                {"word": "forward", "start": 32.8, "end": 33.5},
            ]
            ac_words = [
                {"word": "Beginning", "start": 0.0, "end": 0.8},
                {"word": "intro", "start": 0.8, "end": 1.5},
            ] + take1_words + take2_words + s2_words

            ac_path.write_text(json.dumps({"words": ac_words}), encoding="utf-8")
            an_path.write_text(json.dumps([
                {"id": "s-0", "text": "Beginning intro."},
                {"id": "s-1", "text": "Let us consider the null hypothesis deeply today and tomorrow in detail."},
                {"id": "s-2", "text": "Only now we proceed forward."},
            ]), encoding="utf-8")

            results = align_sentences_with_audio(str(ac_path), str(an_path), str(out_path))
            self.assertEqual(len(results), 3)
            # S1 must be shifted to Take 2 (starting at 25.0s, ending around 30.5s)
            self.assertAlmostEqual(results[1]["start"], 25.0, delta=0.5)
            self.assertAlmostEqual(results[1]["end"], 30.5, delta=0.5)
            # S2 starts smoothly at 31.0s (gap < 1.0s, not 16s!)
            self.assertAlmostEqual(results[2]["start"], 31.0, delta=0.5)
            # Retake skip range must be recorded for Take 1 (10.0s to 25.0s)
            skips = results[0].get("retake_skip_ranges")
            self.assertTrue(skips, "Expected retake_skip_ranges in alignment results")
            self.assertAlmostEqual(skips[0]["start"], 10.0, delta=0.5)
            self.assertAlmostEqual(skips[0]["end"], 25.0, delta=0.5)

            manifest = root / "aligned_retake_manifest.json"
            self.assertTrue(manifest.exists())

    def test_load_book_asr_variants_decoupling(self):
        """High 2: Ensure monograph variants are decoupled and loadable from audio_content_profile.json."""
        from dynamic_aligner import (
            UNIVERSAL_PHRASE_VARIANTS,
            UNIVERSAL_TOKEN_VARIANTS,
            load_book_asr_variants,
        )
        # Default without book_dir has base variants
        phrases, tokens, audio_phrases = load_book_asr_variants(None)
        self.assertIn(("twenty percent", "20 percent"), phrases)
        self.assertEqual(tokens.get("1"), "one")

        # Custom profile in book_dir merges custom variants
        with tempfile.TemporaryDirectory() as td:
            b_dir = Path(td)
            profile_path = b_dir / "audio_content_profile.json"
            profile_path.write_text(json.dumps({
                "schema_version": 1,
                "audio_content_mode": "complete",
                "asr_phrase_variants": [["custom phrase", "custom canonical"]],
                "asr_token_variants": {"customtok": "canonicaltok"},
                "asr_audio_phrase_variants": [["audio phrase", "audio canonical"]],
            }), encoding="utf-8")

            c_phrases, c_tokens, c_audio = load_book_asr_variants(b_dir)
            self.assertIn(("custom phrase", "custom canonical"), c_phrases)
            self.assertEqual(c_tokens.get("customtok"), "canonicaltok")
            self.assertIn(("audio phrase", "audio canonical"), c_audio)
            # Universal variants are preserved
            self.assertIn(("twenty percent", "20 percent"), c_phrases)


if __name__ == "__main__":
    unittest.main()
