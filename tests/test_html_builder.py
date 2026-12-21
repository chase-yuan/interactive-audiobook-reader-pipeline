import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

from html_builder import build_master_reader
from validate_outputs import validate_for_release


def _make_release_token(tmp_path: Path):
    (tmp_path / "audio").mkdir(exist_ok=True)
    (tmp_path / "audio" / "chapter_01.mp3").write_bytes(b"fixture")
    canonical = [{"id": "s-1", "text": "A complete sentence."}]
    analysis = [{"id": "s-1", "text": "A complete sentence.", "trans": "一个完整的句子。", "vocab": []}]
    aligned = [{
        **analysis[0], "word_spans": [{"word": "A", "start": 0.0, "end": 0.2}],
        "raw_start": 0.0, "raw_end": 1.0, "has_audio_match": True,
        "fallback_used": False, "alignment_status": "validated",
        "matched_token_count": 3, "source_token_count": 3, "match_ratio": 1.0,
    }]
    for suffix, data in (("canonical_sentences", canonical), ("full_analysis", analysis), ("aligned_sentences", aligned)):
        (tmp_path / f"book_ch01_{suffix}.json").write_text(json.dumps(data), encoding="utf-8")
    report_path = tmp_path / "reader_validation_report.json"
    _, token = validate_for_release(tmp_path, report_path)
    return token, report_path


class HTMLBuilderTests(unittest.TestCase):
    def test_generated_reader_has_valid_javascript_and_bookmark_contract(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "Test Book", "A Test", "Test Author", [{
                    "num": 1,
                    "title": "Chapter One",
                    "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertNotIn('bookmarksToggleBtn', rendered)
            self.assertNotIn('selectionBookmark', rendered)
            self.assertNotIn('bookmarkList', rendered)
            for function_name in (
                "switchChapter", "handleSentenceClick",
                "toggleGlobalPlay", "syncPlayback",
            ):
                self.assertRegex(rendered, rf"function {function_name}\s*\(")
            self.assertIn("window.addEventListener('storage'", rendered)
            self.assertIn("--bg-page: #12151c", rendered)

            scripts = re.findall(r"<script(?:[^>]*)>(.*?)</script>", rendered, re.DOTALL)
            self.assertGreaterEqual(len(scripts), 2)
            js_path = tmp_path / "reader.js"
            js_path.write_text(scripts[-1], encoding="utf-8")
            result = subprocess.run(
                ["node", "--check", str(js_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_front_matter_labels_do_not_shift_printed_chapter_numbers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            aligned = str(tmp_path / "book_ch01_aligned_sentences.json")
            output = tmp_path / "reader.html"
            build_master_reader(
                "Test", "Study", "Author", [{
                    "num": 1,
                    "role": "introduction",
                    "title": "How This Book Began",
                    "audio": "./audio/chapter_01.mp3",
                    "aligned_json": aligned,
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertIn('<span class="chapter-item-tag">Introduction</span>', rendered)
            self.assertIn('INTRODUCTION<br>How This Book Began', rendered)
            self.assertNotIn('Chapter 1</span>', rendered)

    def test_estimated_word_timing_is_rendered_non_playable(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            aligned_path = tmp_path / "book_ch01_aligned_sentences.json"
            aligned = json.loads(aligned_path.read_text(encoding="utf-8"))
            aligned[0]["word_spans"] = [{"word": "A", "start": 0, "end": .2, "timing_source": "estimated"}]
            aligned_path.write_text(json.dumps(aligned), encoding="utf-8")
            output = tmp_path / "reader.html"
            build_master_reader("Test", "Study", "Author", [{
                "num": 1, "title": "Chapter One", "audio": "./audio/chapter_01.mp3", "aligned_json": str(aligned_path),
            }], str(output), release_token=token, release_report_path=report_path)
            rendered = output.read_text(encoding="utf-8")
            self.assertIn('data-matched="0"', rendered)
            self.assertIn('data-timing-source="estimated"', rendered)

    def test_internal_track_number_can_differ_from_display_chapter_number(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "Test", "Study", "Author", [{
                    "num": 1,
                    "role": "chapter",
                    "display_number": 7,
                    "title": "Unity",
                    "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertIn('<span class="chapter-item-tag">Chapter 7</span>', rendered)
            self.assertIn('CHAPTER 7<br>Unity', rendered)
            self.assertIn('id="chapter-1"', rendered)

    def test_chapter_selector_is_text_only(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "Test Book", "Study", "Author", [{
                    "num": 1,
                    "role": "chapter",
                    "display_number": 1,
                    "title": "Opening",
                    "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertIn("<span id=\"currentChapterLabel\">Ch. 1</span> · <span class=\"book-pill-title\">Test Book</span>", rendered)
            self.assertNotIn("📖", rendered)

    def test_zero_jitter_css_invariants(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            output = tmp_path / "reader.html"
            token, report_path = _make_release_token(tmp_path)

            build_master_reader(
                book_title="Test Book",
                book_subtitle="A Test",
                book_author="Test Author",
                chapters_config=[{
                    "num": 1,
                    "title": "Chapter One",
                    "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }],
                output_html_path=str(output),
                release_token=token,
                release_report_path=report_path,
            )

            rendered = output.read_text(encoding="utf-8")
            rules = re.findall(r"\.w\.active-word\s*\{(?P<body>.*?)\}", rendered, re.DOTALL)
            self.assertEqual(len(rules), 1)

            forbidden_properties = ("font-weight", "font-size", "letter-spacing", "line-height")
            self.assertFalse(any(
                re.search(rf"(?:^|;)\s*{re.escape(prop)}\s*:", rules[0])
                for prop in forbidden_properties
            ))

    def test_namespaced_storage_keys_and_default_book_id(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            output = tmp_path / "reader.html"
            token, report_path = _make_release_token(tmp_path)

            build_master_reader(
                book_title="The 48 Laws of Power: Special Edition!",
                book_subtitle="A Comprehensive Guide",
                book_author="Robert Greene",
                chapters_config=[{
                    "num": 1,
                    "title": "Chapter One",
                    "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }],
                output_html_path=str(output),
                release_token=token,
                release_report_path=report_path,
            )

            rendered = output.read_text(encoding="utf-8")
            self.assertIn('window.__BOOK_ID__ = "the_48_laws_of_power_special_edition";', rendered)
            self.assertIn("const STORAGE_PREFIX = 'reader_' + (window.__BOOK_ID__ || 'default') + '_';", rendered)

            expected_namespaced_keys = (
                "STORAGE_PREFIX + 'active_ch'",
                "STORAGE_PREFIX + 'autoscroll'",
                "STORAGE_PREFIX + 'drawer_open'",
                "STORAGE_PREFIX + 'theme'",
                "STORAGE_PREFIX + 'font_size'",
                "STORAGE_PREFIX + 'last_sentence_c'",
            )
            for key in expected_namespaced_keys:
                self.assertIn(key, rendered)

            unnamespaced_keys = (
                "'book_active_ch'",
                "'book_autoscroll'",
                "'book_drawer_open'",
                "'book_theme'",
                "'book_font_size'",
                "'book_last_sentence_c'",
            )
            for key in unnamespaced_keys:
                self.assertNotIn(key, rendered)

    def test_namespaced_storage_keys_with_custom_book_id(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            output = tmp_path / "reader.html"
            token, report_path = _make_release_token(tmp_path)

            build_master_reader(
                book_title="Any Book Title",
                book_subtitle="Subtitle",
                book_author="Author",
                chapters_config=[{
                    "num": 1,
                    "title": "Chapter One",
                    "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }],
                output_html_path=str(output),
                release_token=token,
                release_report_path=report_path,
                book_id="the-housemaid-p0",
            )

            rendered = output.read_text(encoding="utf-8")
            self.assertIn('window.__BOOK_ID__ = "the-housemaid-p0";', rendered)
            self.assertIn("const STORAGE_PREFIX = 'reader_' + (window.__BOOK_ID__ || 'default') + '_';", rendered)
            self.assertIn("STORAGE_PREFIX + 'active_ch'", rendered)
            self.assertIn("STORAGE_PREFIX + 'autoscroll'", rendered)
            self.assertIn("STORAGE_PREFIX + 'drawer_open'", rendered)
            self.assertIn("STORAGE_PREFIX + 'theme'", rendered)
            self.assertIn("STORAGE_PREFIX + 'font_size'", rendered)
            self.assertIn("STORAGE_PREFIX + 'last_sentence_c'", rendered)

    def test_html_builder_rejects_missing_release_authorization(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            aligned = tmp_path / "aligned.json"
            aligned.write_text("[]", encoding="utf-8")
            with self.assertRaises(Exception) as ctx:
                build_master_reader(
                    "Test", "Test", "Author", [], str(tmp_path / "reader.html"),
                    release_token=None, release_report_path=tmp_path / "missing.json",
                )
            self.assertIn("ReleaseToken", str(ctx.exception))

    def test_p2_reader_uses_binary_sync_and_sleeps_when_paused(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            output = tmp_path / "reader.html"
            token, report_path = _make_release_token(tmp_path)
            build_master_reader(
                "Test", "Study", "Author", [{
                    "num": 1, "title": "One", "audio": "./audio/chapter_01.mp3",
                    "public_audio": "https://cdn.example/book/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertIn("function findSentenceAt(time)", rendered)
            self.assertIn("while (low <= high)", rendered)
            self.assertNotIn("for (let u of sentenceUnits)", rendered)
            self.assertIn("cancelAnimationFrame(syncFrameId)", rendered)
            self.assertIn("document.addEventListener('visibilitychange'", rendered)
            self.assertIn("data-public-audio=\"https://cdn.example/book/chapter_01.mp3\"", rendered)

    def test_p2_reader_has_native_preserves_pitch_and_double_tap_shadowing(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            output = tmp_path / "reader.html"
            token, report_path = _make_release_token(tmp_path)
            build_master_reader(
                "Test", "Study", "Author", [{
                    "num": 1, "title": "One", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertIn("audio.preservesPitch = true", rendered)
            self.assertIn("startSentenceShadowing", rendered)
            self.assertIn("isDoubleTap", rendered)
            for state in ("'idle'", "'playing'", "'pause_buffer'", "'replaying'"):
                self.assertIn(state, rendered)

    def test_chapter_title_deduplication_and_intext_styling(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            output = tmp_path / "reader.html"
            (tmp_path / "audio").mkdir(exist_ok=True)
            (tmp_path / "audio" / "chapter_01.mp3").write_bytes(b"fixture")
            canonical = [
                {"id": "s-1", "text": "—The Dragon Codex Citation"},
                {"id": "s-2", "text": "CHAPTER ONE"},
                {"id": "s-3", "text": "First story sentence."},
            ]
            analysis = [{**item, "trans": "译文", "vocab": []} for item in canonical]
            aligned = [
                {**analysis[0], "word_spans": [], "raw_start": None, "raw_end": None, "has_audio_match": False, "alignment_status": "not-applicable", "alignment_reason": "non_narrated_content", "fallback_used": False, "matched_token_count": 0, "source_token_count": 4, "match_ratio": 0},
                {**analysis[1], "word_spans": [], "raw_start": None, "raw_end": None, "has_audio_match": False, "alignment_status": "not-applicable", "alignment_reason": "non_narrated_content", "fallback_used": False, "matched_token_count": 0, "source_token_count": 2, "match_ratio": 0},
                {**analysis[2], "word_spans": [{"word": "First", "start": 0, "end": 1}], "raw_start": 0, "raw_end": 1, "has_audio_match": True, "alignment_status": "validated", "fallback_used": False, "matched_token_count": 3, "source_token_count": 3, "match_ratio": 1},
            ]
            for suffix, data in (("canonical_sentences", canonical), ("full_analysis", analysis), ("aligned_sentences", aligned)):
                (tmp_path / f"book_ch01_{suffix}.json").write_text(json.dumps(data), encoding="utf-8")
            report_path = tmp_path / "reader_validation_report.json"
            _, token = validate_for_release(tmp_path, report_path)

            build_master_reader(
                book_title="Fourth Wing",
                book_subtitle="Bilingual Reader",
                book_author="Rebecca Yarros",
                chapters_config=[{
                    "num": 1,
                    "title": "Chapter 1",
                    "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }],
                output_html_path=str(output),
                release_token=token,
                release_report_path=report_path,
                book_id="fourth-wing",
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertIn('<h1 class="book-title">CHAPTER 1</h1>', rendered)
            self.assertNotIn('CHAPTER 1<br>Chapter 1', rendered)
            self.assertIn('class="sentence-text epigraph-citation"', rendered)
            self.assertIn('class="sentence-text chapter-intext-heading"', rendered)

    def test_chinese_lock_mode_and_arrow_keys_navigation(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "Focus Reading", "Pure Audio", "Language Coach", [{
                    "num": 1, "title": "Focus Track", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertIn('id="chineseLockBtn"', rendered)
            self.assertIn("function toggleChineseLock()", rendered)
            self.assertIn("[data-hide-chinese=\"true\"] .inspect-panel", rendered)
            self.assertIn(".sentence-unit.active:not(.card-collapsed) .inspect-panel", rendered)
            self.assertIn("targetUnit.classList.add('active', 'card-collapsed')", rendered)
            self.assertIn("STORAGE_PREFIX + 'hide_chinese'", rendered)

    def test_shortcuts_t_and_r_registered_and_documented(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "Shortcut Test", "Audiobook", "Author", [{
                    "num": 1, "title": "Chapter 1", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertIn("e.key === 't'", rendered)
            self.assertIn("e.key === 'r'", rendered)
            self.assertIn("toggleChineseLock()", rendered)
            self.assertIn("toggleShadowing()", rendered)
            self.assertIn("e.metaKey || e.ctrlKey || e.altKey", rendered)
            self.assertIn('<span class="kbd-key">T</span><span>Toggle Bilingual / English-only mode</span>', rendered)
            self.assertIn('<span class="kbd-key">R</span><span>Repeat sentence loop', rendered)
            self.assertIn('Shortcut: T', rendered)
            self.assertIn('Shortcut: R', rendered)

    def test_unaligned_footnote_without_audio_gap_remains_unmatched_without_overlap(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            # Create 3 sentences: s-1 (10-15s), s-2 (footnote, unaligned), s-3 (starts at 14.8s <= s-1 end)
            aligned_path = tmp_path / "book_ch01_aligned_sentences.json"
            sentences = [
                {"id": "s-1", "text": "First spoken sentence.", "audio_start": 10.0, "audio_end": 15.0, "has_audio_match": True, "word_spans": [{"word": "First", "start": 10.0, "end": 11.0}]},
                {"id": "s-2", "text": "Unnarrated footnote.", "audio_start": None, "audio_end": None, "has_audio_match": False, "word_spans": [], "alignment_status": "not-applicable"},
                {"id": "s-3", "text": "Next spoken sentence.", "audio_start": 14.9, "audio_end": 20.0, "has_audio_match": True, "word_spans": [{"word": "Next", "start": 14.9, "end": 16.0}]},
            ]
            aligned_path.write_text(json.dumps(sentences), encoding="utf-8")
            output = tmp_path / "reader.html"
            build_master_reader(
                "Footnote Gap Test", "Test", "Author", [{
                    "num": 1, "title": "Chapter 1", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(aligned_path),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            # Invariant: s-2 must NOT have fake timestamps extending past s-3's start
            self.assertIn('id="c1-s-2" data-start="null" data-end="null" data-audio-order="" data-epigraph="0" data-matched="0"', rendered)
            self.assertIn('id="c1-s-3" data-start="14.9" data-end="20.0"', rendered)

    def test_focus_dock_autohide_and_english_button_labels(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "UI Test", "Audiobook", "Author", [{
                    "num": 1, "title": "Chapter 1", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertIn('<button class="pill-btn active" id="chineseLockBtn" onclick="toggleChineseLock()" aria-label="Language mode (Shortcut: T)">Dual</button>', rendered)
            self.assertIn('<button class="focus-dock-btn active" id="focusTransBtn" onclick="toggleFocusTransMode(event)">Dual</button>', rendered)
            self.assertIn('<button class="focus-dock-btn" id="focusBlindBtn" onclick="toggleFocusBlindMode(event)">Audio</button>', rendered)
            self.assertIn('.focus-dock.dock-hidden', rendered)
            self.assertIn('function scheduleFocusDockHide()', rendered)
            self.assertIn('function showFocusDock()', rendered)
            self.assertIn('Focus Mode (Immersion)', rendered)
            self.assertIn('Audio mode (hide text for listening)', rendered)

    def test_ch_heading_label_escaped_against_xss(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "XSS Test", "Audiobook", "Author", [{
                    "num": 1, "title": "Injected Title", "label": "<script>alert('xss')</script>",
                    "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertNotIn("<h1 class=\"book-title\"><script>", rendered)
            self.assertNotIn("<span class=\"chapter-item-tag\"><script>", rendered)
            self.assertIn("&lt;SCRIPT&gt;ALERT(&#x27;XSS&#x27;)&lt;/SCRIPT&gt;", rendered)
            self.assertIn("<span class=\"chapter-item-tag\">&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;</span>", rendered)

    def test_media_session_seekto_and_audio_error_listeners(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "Media Test", "Audiobook", "Author", [{
                    "num": 1, "title": "Chapter 1", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            self.assertIn("navigator.mediaSession.setActionHandler('seekto'", rendered)
            self.assertIn("audio.addEventListener('error'", rendered)
            self.assertIn("audio.addEventListener('stalled'", rendered)
            self.assertIn("Select a sentence to begin immersion", rendered)

    def test_audio_engine_reliability_and_edge_preconnection(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "Stability Test", "Audiobook", "Author", [{
                    "num": 1, "title": "Chapter 1", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            # 1. Edge preconnection to audio CDN
            self.assertIn('<link rel="preconnect" href="https://audio.audiblelibrary.online" crossorigin>', rendered)
            self.assertIn('<link rel="dns-prefetch" href="https://audio.audiblelibrary.online">', rendered)
            # 2. Eager audio buffering
            self.assertIn('preload="auto"', rendered)
            self.assertNotIn('preload="metadata"', rendered)
            # 3. Audio buffering stall death spiral regression prevention
            self.assertNotIn('audioStallTimer', rendered)
            # 4. readyState seek guard and playSentenceAtTime
            self.assertIn('function playSentenceAtTime(', rendered)
            self.assertIn('audio.readyState >= 1', rendered)
            # 5. Next chapter preloader engine
            self.assertIn('function preloadNextChapterAudio(', rendered)
            # 6. Scrubber NaN / non-finite duration guards
            self.assertIn('Number.isFinite(audio.duration)', rendered)

    def test_dock_idle_auto_hide_and_english_mode_double_click(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "Dock & Mode Test", "Audiobook", "Author", [{
                    "num": 1, "title": "Chapter 1", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            # 1. Dock auto-hide engine
            self.assertIn("function scheduleMainDockHide()", rendered)
            self.assertIn("function showMainDock()", rendered)
            self.assertIn("function onUserDockActivity()", rendered)
            self.assertIn(".dock-idle-hidden", rendered)
            self.assertIn("scheduleMainDockHide();", rendered)
            self.assertIn("showMainDock();", rendered)
            # 2. English mode double-click translation peek
            self.assertIn("isDoubleTap", rendered)
            self.assertIn("showMarginaliaForSentence(el, true)", rendered)
            # 3. Speed presets & extension priority
            self.assertIn("SPEED_PRESETS = [1.0, 1.25, 1.5, 2.0]", rendered)
            self.assertIn("audio.addEventListener('ratechange'", rendered)
            # 4. Repeat loop levels
            self.assertIn("MAIN_REP_LEVELS = [1, 2, 3", rendered)
            # 5. Zero title attributes (no browser hover tooltips)
            self.assertNotIn('title="Sepia"', rendered)
            self.assertNotIn('title="Light"', rendered)
            self.assertNotIn('title="Dark"', rendered)
            self.assertNotIn('title="Night"', rendered)
            self.assertNotIn('audioSpeedBtn.setAttribute(\'title\'', rendered)
            self.assertNotIn('repBtn.setAttribute(\'title\'', rendered)
            # 6. Zero toast callers
            self.assertIn('#reader-toast {\n  display: none !important;\n}', rendered)
            # 7. Scrubber touch release safety (iOS Safari dropped change event defense)
            self.assertIn("function commitScrubberChange()", rendered)
            self.assertIn("playerScrubber.addEventListener('touchend', commitScrubberChange", rendered)
            self.assertIn("playerScrubber.addEventListener('touchcancel'", rendered)
            self.assertIn("playerScrubber.addEventListener('pointerup', commitScrubberChange", rendered)
            # 8. Silent reading idle timer (4500ms auto-hide during paused/text-only reading)
            self.assertIn("DOCK_SILENT_IDLE_DELAY = 4500", rendered)
            self.assertIn("const delay = isAudioActive ? DOCK_IDLE_DELAY : DOCK_SILENT_IDLE_DELAY;", rendered)
            self.assertIn("window.addEventListener('scroll', onUserDockActivity", rendered)
            self.assertIn("document.addEventListener('touchstart', onUserDockActivity", rendered)
            # 9. Audio recovery retry reset on user interaction (prevent bricking)
            self.assertIn("audioRecoveryRetries = 0;", rendered)
            self.assertIn("const MAX_AUDIO_RETRIES = 3;", rendered)
            # 10. Lock screen background resume immediate sentence latch
            self.assertIn("if (curSentence.id !== currentPlayingId)", rendered)
            # 11. Landscape mobile ergonomics media query
            self.assertIn("@media (max-height: 520px) and (orientation: landscape)", rendered)

    def test_extract_book_metadata_unification(self):
        from intake_reconciler import extract_book_metadata
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            # Test direct folder name splitting
            book_dir = tmp_path / "Nassim Nicholas Taleb - Antifragile"
            book_dir.mkdir()
            meta = extract_book_metadata(book_dir)
            self.assertEqual(meta["title"], "Nassim Nicholas Taleb")
            self.assertEqual(meta["author"], "Antifragile")

            # Test standard folder
            plain_dir = tmp_path / "Antifragile"
            plain_dir.mkdir()
            meta_plain = extract_book_metadata(plain_dir)
            self.assertEqual(meta_plain["title"], "Antifragile")
            self.assertEqual(meta_plain["author"], "Author")
            self.assertEqual(meta_plain["subtitle"], "Bilingual Synchronized Reader")

    def test_keyboard_nav_and_focus_repeat_dock_immunity(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "Dock Immunity Test", "Audiobook", "Author", [{
                    "num": 1, "title": "Chapter 1", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            # 1. Keyboard navigation flag & timer
            self.assertIn("let isKeyboardNavigating = false;", rendered)
            self.assertIn("function setKeyboardNavigating()", rendered)
            self.assertIn("setKeyboardNavigating();", rendered)
            # 2. Main dock suppressed on scroll and keyboard navigation
            self.assertIn("if (focusModeActive || pocketModeActive || isKeyboardNavigating) return;", rendered)
            self.assertIn("if (e.type === 'scroll')", rendered)
            self.assertIn("window.innerHeight - 72", rendered)
            # 3. Focus mode dock autohide & ergonomics
            self.assertIn("if (focusModeActive && shadowState.phase === 'idle')", rendered)
            self.assertIn("window.innerHeight - 64", rendered)
            self.assertIn("scheduleFocusDockHide(true);", rendered)
            # 4. Focus mode: single click replays without waking dock, double click exits
            self.assertIn("function handleFocusDblClick(e) {\n  if (e && e.stopPropagation) e.stopPropagation();\n  toggleFocusMode(false);\n}", rendered)
            self.assertIn("function handleFocusSentenceBoxClick(e) {", rendered)
            self.assertIn("replayCurrentShadowSentence();", rendered)
            # 5. Mobile chapter menu closes marginalia and blocks collision
            self.assertIn("function toggleChapterDropdown(event) {\n  if (event && event.stopPropagation) event.stopPropagation();\n  hideMarginalia();", rendered)
            self.assertIn("if (chapterDropdown && chapterDropdown.classList.contains('open')) return;", rendered)
            # 6. Auto-hide scheduled on initial page load
            self.assertIn("scheduleMainDockHide();\n</script>", rendered)

    def test_marginalia_anti_screen_takeover_and_escape_hatches(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            output = tmp_path / "reader.html"
            build_master_reader(
                "Marginalia Ergonomics Test", "Audiobook", "Author", [{
                    "num": 1, "title": "Chapter 1", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(tmp_path / "book_ch01_aligned_sentences.json"),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            # 1. Anti-takeover: Height clamping and scroll container
            self.assertIn("max-height: clamp(140px, 38vh, 320px);", rendered)
            self.assertIn("class=\"marginalia-content\"", rendered)
            self.assertIn("class=\"marginalia-header\"", rendered)
            # 2. Escape hatch controls: Backdrop scrim, Drag pill, Zero redundant close button (AP1/AP3)
            self.assertIn("id=\"marginaliaBackdrop\"", rendered)
            self.assertNotIn("id=\"marginaliaCloseBtn\"", rendered)
            self.assertIn("class=\"marginalia-drag-pill\"", rendered)
            # 3. Touch pull-down dismiss gesture
            self.assertIn("initMarginaliaGestures()", rendered)

    def test_translation_zero_double_escaping(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            tmp_path = Path(temp_dir)
            token, report_path = _make_release_token(tmp_path)
            aligned_file = tmp_path / "book_ch01_aligned_sentences.json"
            aligned_data = [{
                "id": "s-0",
                "text": "He said: 'Hello & Welcome'.",
                "trans": '他说：“你好 & 欢迎”。',
                "start": 0.0,
                "end": 2.0,
                "has_audio_match": True,
                "word_spans": [
                    {"word": "He", "start": 0.0, "end": 0.5, "timing_source": "observed"},
                    {"word": "said", "start": 0.5, "end": 1.0, "timing_source": "observed"},
                ]
            }]
            aligned_file.write_text(json.dumps(aligned_data), encoding="utf-8")
            output = tmp_path / "reader.html"
            build_master_reader(
                "Escaping Test", "Audiobook", "Author", [{
                    "num": 1, "title": "Chapter 1", "audio": "./audio/chapter_01.mp3",
                    "aligned_json": str(aligned_file),
                }], str(output), release_token=token, release_report_path=report_path,
            )
            rendered = output.read_text(encoding="utf-8")
            # Must NOT contain double-escaped &amp;quot; or &amp;amp;
            self.assertNotIn("&amp;amp;", rendered)
            self.assertNotIn("&amp;quot;", rendered)
            # Must properly escape into data-trans attribute
            self.assertIn('data-trans="他说：“你好 &amp; 欢迎”。"', rendered)
            # Must natively embed Mobile Eradication CSS and monotonic Focus word-cursor guard
            self.assertIn("Complete Mobile & Touch Elimination", rendered)
            self.assertIn("lastWordSyncAudioTime", rendered)
            self.assertIn("isGenuineBackwardSeek", rendered)
