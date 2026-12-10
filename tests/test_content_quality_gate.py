import unittest
from quality_gate import check_content_and_alignment_integrity
from extract_epub import strip_footnote_residues, split_into_atomic_sentences
from agy_linguistic_worker import verify_analysis


class TestContentQualityGate(unittest.TestCase):
    def test_detects_all_five_defect_classes(self):
        dirty_html = """
        <section class="chapter-section" data-ch="8">
          <span class="sentence-unit s-inline" id="c8-s-1" data-start="0.0" data-end="2.0" data-matched="1" data-trans="1. 1. 这是一句测试译文。">
            <span class="w" data-s="0.0" data-e="0.5">One</span> <span class="w" data-s="0.5" data-e="1.0">two</span>
          </span>
          <span class="sentence-unit s-inline" id="c8-s-2" data-start="2.0" data-end="5.0" data-matched="1" data-trans="这是一段被整段复制粘贴到多个不同英文句子上的超长中文译文内容，用来触发连续重复译文检测和英中长度比例极度失衡检测，字数必须超过九十个汉字才能确保稳定触发红线门禁规则没有任何漏网之鱼。">
            <span class="w" data-s="2.0" data-e="2.5">Should</span> <span class="w" data-s="2.5" data-e="3.0">be</span> <span class="w" data-s="3.0" data-e="3.5">pref-</span> <span class="w" data-s="3.5" data-e="4.0">erentially</span>
          </span>
          <span class="sentence-unit s-inline" id="c8-s-3" data-start="5.0" data-end="7.0" data-matched="1" data-trans="这是一段被整段复制粘贴到多个不同英文句子上的超长中文译文内容，用来触发连续重复译文检测和英中长度比例极度失衡检测，字数必须超过九十个汉字才能确保稳定触发红线门禁规则没有任何漏网之鱼。">
            <span class="w" data-s="5.0" data-e="5.5">Another</span> <span class="w" data-s="5.5" data-e="6.0">short</span> <span class="w" data-s="6.0" data-e="6.5">line.</span>
          </span>
        </section>
        """
        res = check_content_and_alignment_integrity(dirty_html)
        self.assertEqual(res["status"], "failed")
        self.assertEqual(res["metrics"]["dup_numbering"], 1)
        self.assertEqual(res["metrics"]["consecutive_dup_zh"], 1)
        self.assertEqual(res["metrics"]["broken_ocr_hyphens"], 1)
        self.assertGreaterEqual(res["metrics"]["en_zh_ratio_outliers"], 1)

    def test_passes_clean_html_with_real_word_gaps(self):
        clean_html = """
        <section class="chapter-section" data-ch="1">
          <span class="sentence-unit s-inline" id="c1-s-1" data-start="0.0" data-end="3.2" data-matched="1" data-trans="1. 批判性思维要求我们审慎评估证据。">
            <span class="w" data-s="0.00" data-e="0.45">Critical</span>
            <span class="w" data-s="0.48" data-e="0.90">thinking</span>
            <span class="w" data-s="0.95" data-e="1.35">requires</span>
            <span class="w" data-s="1.40" data-e="1.85">careful</span>
            <span class="w" data-s="1.90" data-e="2.40">evaluation</span>
            <span class="w" data-s="2.45" data-e="3.10">always.</span>
          </span>
          <span class="sentence-unit s-inline" id="c1-s-2" data-start="3.5" data-end="5.1" data-matched="1" data-trans="它是理性决策的基础。">
            <span class="w" data-s="3.50" data-e="3.70">It</span>
            <span class="w" data-s="3.75" data-e="4.05">guides</span>
            <span class="w" data-s="4.10" data-e="5.05">decisions.</span>
          </span>
        </section>
        """
        res = check_content_and_alignment_integrity(clean_html)
        self.assertEqual(res["status"], "passed")
        self.assertEqual(res["errors"], [])

    def test_extract_epub_heals_ocr_hyphens_and_splits_footnote_asterisks(self):
        self.assertEqual(
            strip_footnote_residues("should be treated pref- erentially in Homo sapiens , self- and other-directed."),
            "should be treated preferentially in Homo sapiens, self- and other-directed."
        )
        sents = split_into_atomic_sentences("In short, he needs to think critically.* There is an unfortunate tendency.")
        self.assertEqual(len(sents), 2)
        self.assertTrue(sents[0].endswith("critically.*"))
        self.assertTrue(sents[1].startswith("There is"))

    def test_verify_analysis_dedups_numbering_and_blocks_copy_paste_trans(self):
        canonical = [
            {"id": "s-1", "text": "First short sentence here."},
            {"id": "s-2", "text": "Second completely different sentence."},
        ]
        # 1. Duplicate numbering is auto-cleaned idempotently
        ok_data = [
            {"id": "s-1", "text": canonical[0]["text"], "trans": "1. 1. 第一句短译文。", "vocab": []},
            {"id": "s-2", "text": canonical[1]["text"], "trans": "2. 2. 2. 第二句完全不同的译文。", "vocab": []},
        ]
        verify_analysis(ok_data, canonical)
        self.assertEqual(ok_data[0]["trans"], "1. 第一句短译文。")
        self.assertEqual(ok_data[1]["trans"], "2. 第二句完全不同的译文。")

        # 2. Identical copy-pasted translation across consecutive different sentences is rejected
        dup_data = [
            {"id": "s-1", "text": canonical[0]["text"], "trans": "这是一段被错误复制粘贴到两句不同英文上的相同中文译文。", "vocab": []},
            {"id": "s-2", "text": canonical[1]["text"], "trans": "这是一段被错误复制粘贴到两句不同英文上的相同中文译文。", "vocab": []},
        ]
        with self.assertRaises(RuntimeError):
            verify_analysis(dup_data, canonical)


if __name__ == "__main__":
    unittest.main()
