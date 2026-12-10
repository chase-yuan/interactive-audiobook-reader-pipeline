"""Independent quality checks for compiled readers and human semantic review."""

import argparse
import os
import json
import re
import subprocess
from pathlib import Path
from dynamic_aligner import decode_audio_to_pcm, detect_voice_onset


REQUIRED_IDS = (
    "chapterSelectBtn",
    "chapterDropdown",
    "audioTrack",
    "drawerToggleBtn",
    "controlDrawer",
    "chineseLockBtn",
    "repeatBtn",
    "focusModeBtn",
    "typingModeBtn",
    "marginaliaNote",
    "bottomControlDock",
)
REQUIRED_FUNCTIONS = (
    "switchChapter",
    "handleSentenceClick",
    "toggleGlobalPlay",
    "syncPlayback",
    "cycleFocusFontSize",
    "setShadowRepetitions",
    "toggleFocusMode",
    "cycleMainRepeat",
    "toggleChineseLock",
    "toggleTypingMode",
)


def _check_temporal_integrity(content: str) -> list:
    """Audit compiled HTML for sentence timeline overlaps, excessive unreconciled voids, and duplicate word timestamps."""
    errors = []
    chapter_blocks = re.findall(r'<section\b([^>]*class="chapter-section[^>]*)>(.*?)</section>', content, re.DOTALL)
    word_re = re.compile(r'<span class="w"[^>]*?data-s="([^"]+)"[^>]*?data-e="([^"]+)"[^>]*?(?:data-timing-source="([^"]+)")?[^>]*?>([^<]*)</span>')
    sent_re = re.compile(r'<(?:div|span)\b[^>]*class="sentence-unit(?:\s[^"]*)?"[^>]*?id="([^"]+)"[^>]*?data-start="([^"]+)"[^>]*?data-end="([^"]+)"[^>]*?data-matched="([^"]+)"', re.DOTALL)

    for tag_attrs, ch_content in chapter_blocks:
        m_ch = re.search(r'data-ch="(\d+)"', tag_attrs)
        ch_num = m_ch.group(1) if m_ch else "1"
        m_skips = re.search(r'data-skip-ranges="([^"]+)"', tag_attrs)
        ch_skips = []
        if m_skips:
            try:
                import html as html_lib
                ch_skips = json.loads(html_lib.unescape(m_skips.group(1)))
            except Exception:
                pass

        units = re.split(r'(?=<(?:div|span)\b[^>]*class="sentence-unit(?:\s[^"]*)?")', ch_content)
        prev_end = None
        first_unit_checked = False
        for u in units[1:]:
            m = sent_re.search(u[:500])
            if not m:
                continue
            uid, s_str, e_str, matched_str = m.group(1), m.group(2), m.group(3), m.group(4)
            if matched_str != "1" or s_str == "null" or e_str == "null":
                continue
            try:
                start = float(s_str)
                end = float(e_str)
            except ValueError:
                continue
            if end < start:
                errors.append(f"Ch {ch_num} {uid}: end {end:.2f}s precedes start {start:.2f}s")
            
            # Shift-Left Gate: Guard against unhandled leading acoustic void before first sentence
            if not first_unit_checked:
                first_unit_checked = True
                leading_threshold = 30.0 if str(ch_num) == "1" else 4.0
                if start > leading_threshold:
                    is_covered = any(
                        float(r.get("start", 0)) <= 1.0 and float(r.get("end", 0)) >= (start - 1.0)
                        for r in ch_skips
                    )
                    if not is_covered:
                        errors.append(f"Ch {ch_num} {uid}: unhandled leading void of {start:.2f}s before first sentence without skip-range reconciliation (potential missing intro/speech)")

            unit_skips = list(ch_skips)
            m_unit_skips = re.search(r'data-skip-ranges="([^"]+)"', u[:500])
            if m_unit_skips:
                try:
                    import html as html_lib
                    unit_skips.extend(json.loads(html_lib.unescape(m_unit_skips.group(1))))
                except Exception:
                    pass

            is_reordered = 'data-reorder="1"' in u[:500] or 'data-epigraph="1"' in u[:500]
            if prev_end is not None and start < (prev_end - 0.05):
                if not is_reordered:
                    errors.append(f"Ch {ch_num} {uid}: sentence overlap (starts at {start:.2f}s before previous ended at {prev_end:.2f}s)")
            elif prev_end is not None and (start - prev_end) > 6.0:
                is_covered = any(
                    float(r.get("start", 0)) <= (start + 2.0) and float(r.get("end", 0)) >= (prev_end - 2.0)
                    for r in unit_skips
                )
                if not is_covered:
                    errors.append(f"Ch {ch_num} {uid}: unhandled excessive gap of {start - prev_end:.2f}s between sentences without skip-range reconciliation")
            prev_end = max(prev_end or 0.0, end)

            # Check for adjacent duplicate word timestamps on observed words
            text_part = u.split('<div class="inspect-panel"')[0]
            span_tags = re.findall(r'<span class="w"([^>]*)>([^<]*)</span>', text_part)
            prev_s = None
            prev_w = None
            prev_src = None
            for attrs, text in span_tags:
                m_s = re.search(r'data-s="([^"]+)"', attrs)
                m_src = re.search(r'data-timing-source="([^"]+)"', attrs)
                s_val = m_s.group(1) if m_s else None
                src_val = m_src.group(1) if m_src else "observed"
                is_lexical = bool(re.search(r'[a-zA-Z0-9]', text))
                prev_is_lexical = bool(re.search(r'[a-zA-Z0-9]', prev_w or ""))
                if s_val is not None and s_val != "null" and s_val == prev_s and (src_val == "observed" or prev_src == "observed") and is_lexical and prev_is_lexical:
                    errors.append(f"Ch {ch_num} {uid}: duplicate word start timestamp ({s_val}s) between '{prev_w}' and '{text}'")
                    break
                prev_s = s_val
                prev_w = text
                prev_src = src_val
    return errors


def check_content_and_alignment_integrity(content: str) -> dict:
    """
    Hard content-level red-team gate catching OCR/EPUB/LLM/alignment defects:
    1. Duplicate numbering in Chinese translations (e.g. '1. 1.', '2. 2. 2.')
    2. Consecutive different English sentences sharing identical Chinese translation
    3. Broken PDF/OCR line-wrap hyphens inside English words (e.g. 'pref- erentially')
    4. Extreme EN-vs-ZH length mismatch (e.g. 5 English words mapped to 235 Chinese chars)
    5. Synthetic uniform character-interpolated word timing (all gaps == 0.0)
    """
    import html as html_lib

    errors = []
    metrics = {
        "sentences_inspected": 0,
        "dup_numbering": 0,
        "consecutive_dup_zh": 0,
        "broken_ocr_hyphens": 0,
        "en_zh_ratio_outliers": 0,
        "uniform_timing_chapters": 0,
    }
    chapter_blocks = re.findall(r'<section\b([^>]*class="chapter-section[^>]*)>(.*?)</section>', content, re.DOTALL)
    if not chapter_blocks:
        chapter_blocks = [('data-ch="0"', content)]

    unit_split_re = re.compile(r'(?=<(?:div|span)\b[^>]*class="sentence-unit(?:\s[^"]*)?")')
    word_re = re.compile(r'<span class="w"[^>]*?data-s="([^"]*)"[^>]*?data-e="([^"]*)"[^>]*?>([^<]*)</span>')

    for tag_attrs, ch_content in chapter_blocks:
        m_ch = re.search(r'data-ch="(\d+)"', tag_attrs)
        ch_num = m_ch.group(1) if m_ch else "?"
        units = unit_split_re.split(ch_content)[1:]

        prev_zh = ""
        prev_en = ""
        ch_dup_num = []
        ch_dup_zh = []
        ch_hyphens = []
        ch_outliers = []
        multi_word_sents = 0
        zero_gap_sents = 0

        for u in units:
            head = u[:900]
            m_id = re.search(r'\bid="([^"]+)"', head)
            sid = m_id.group(1) if m_id else "?"
            m_tr = re.search(r'\bdata-trans="([^"]*)"', head)
            zh = html_lib.unescape(m_tr.group(1)).strip() if m_tr else ""

            words = word_re.findall(u)
            en_tokens = [html_lib.unescape(w[2]) for w in words]
            en = " ".join(en_tokens).strip()
            metrics["sentences_inspected"] += 1

            # 1. Duplicate numbering in ZH
            if zh and re.search(r'(\b\d+\.\s*)\1', zh):
                metrics["dup_numbering"] += 1
                if len(ch_dup_num) < 5:
                    ch_dup_num.append(sid)

            # 2. Consecutive different EN sharing identical ZH
            if zh and len(zh) >= 12 and zh == prev_zh and en and en != prev_en:
                metrics["consecutive_dup_zh"] += 1
                if len(ch_dup_zh) < 5:
                    ch_dup_zh.append(sid)
            prev_zh = zh
            prev_en = en

            # 3. Broken PDF/OCR line-wrap hyphens (e.g. 'pref- erentially', 'Command- ments')
            if en and re.search(r'\b[a-zA-Z]{3,}-\s+[a-z]{2,}\b', en):
                # Exclude legitimate compound forms like 'self- and other-'
                for hm in re.finditer(r'\b([a-zA-Z]{3,})-\s+([a-z]{2,})\b', en):
                    if hm.group(2) not in {"and", "or", "to", "of", "in", "on", "for", "with", "as", "by", "at"}:
                        metrics["broken_ocr_hyphens"] += 1
                        if len(ch_hyphens) < 5:
                            ch_hyphens.append(f"{sid}({hm.group(0)})")
                        break

            # 4. Extreme EN-vs-ZH length ratio (tiny EN mapped to giant pasted ZH)
            n_words = len(en_tokens)
            n_zh = len(zh)
            if n_words >= 3 and n_zh > max(90, n_words * 11):
                metrics["en_zh_ratio_outliers"] += 1
                if len(ch_outliers) < 5:
                    ch_outliers.append(f"{sid}({n_words}w/{n_zh}c)")

            # 5. Synthetic uniform zero-gap word timing detector
            if len(words) >= 6:
                try:
                    pairs = [(float(w[0]), float(w[1])) for w in words if w[0] not in ("", "null") and w[1] not in ("", "null")]
                    if len(pairs) >= 6:
                        multi_word_sents += 1
                        gaps = [abs(pairs[i + 1][0] - pairs[i][1]) for i in range(len(pairs) - 1)]
                        if all(g < 0.002 for g in gaps):
                            zero_gap_sents += 1
                except ValueError:
                    pass

        if ch_dup_num:
            errors.append(f"Ch {ch_num}: duplicate numbering in translation (e.g. {', '.join(ch_dup_num)})")
        if ch_dup_zh:
            errors.append(f"Ch {ch_num}: consecutive different sentences share identical translation (e.g. {', '.join(ch_dup_zh)})")
        if ch_hyphens:
            errors.append(f"Ch {ch_num}: broken OCR line-wrap hyphenation (e.g. {', '.join(ch_hyphens)})")
        if ch_outliers:
            errors.append(f"Ch {ch_num}: extreme EN-vs-ZH length mismatch (e.g. {', '.join(ch_outliers)})")
        if multi_word_sents >= 10 and (zero_gap_sents / multi_word_sents) >= 0.90:
            metrics["uniform_timing_chapters"] += 1
            errors.append(f"Ch {ch_num}: synthetic uniform zero-gap word timing detected ({zero_gap_sents}/{multi_word_sents} sentences have 0.0s inter-word gaps; requires real acoustic forced alignment)")

    return {"status": "passed" if not errors else "failed", "errors": errors, "metrics": metrics}


def check_acoustic_lead_silence(units_or_html, audio_path, max_lead=0.10, sample_size=15):
    """
    Validate that speech onset occurs with natural acoustic headroom (mean lead <= 0.10s).
    Rejects builds with Whisper silence absorption / dead air lag.
    """
    if not audio_path or not os.path.exists(str(audio_path)):
        return {"status": "skipped", "reason": "audio file not found"}
    pcm = decode_audio_to_pcm(str(audio_path))
    if pcm is None:
        return {"status": "skipped", "reason": "pcm decoding unavailable"}
    
    sr = 16000
    audio_dur = len(pcm) / sr
    
    # Extract timestamps from aligned dicts or HTML
    candidates = []
    if isinstance(units_or_html, list):
        for item in units_or_html:
            if item.get("has_audio_match") and isinstance(item.get("start"), (int, float)) and isinstance(item.get("end"), (int, float)):
                candidates.append((float(item["start"]), float(item["end"])))
    elif isinstance(units_or_html, (str, Path)):
        content = Path(units_or_html).read_text(encoding="utf-8") if isinstance(units_or_html, Path) or os.path.exists(str(units_or_html)) else str(units_or_html)
        matches = re.findall(r'class="sentence-unit"[^>]*\bdata-start="([0-9.]+)"\s+data-end="([0-9.]+)"', content)
        for s_str, e_str in matches:
            candidates.append((float(s_str), float(e_str)))
            
    if not candidates:
        return {"status": "skipped", "reason": "no audio-matched sentence units"}

    # Track Preamble Integrity: Earliest spoken sentence must start within 4.0s of physical audio onset
    first_st = min(c[0] for c in candidates)
    if first_st > 4.0:
        return {
            "status": "failed",
            "first_onset": round(first_st, 3),
            "max_lead_tolerance": 4.0,
            "error": f"Initial track speech onset ({first_st:.2f}s) exceeds maximum allowed lead (4.0s); untrimmed platform bumper detected"
        }
        
    step = max(1, len(candidates) // sample_size)
    sampled = candidates[::step][:sample_size]
    if candidates[0] not in sampled:
        sampled.insert(0, candidates[0])
    if candidates[-1] not in sampled:
        sampled.append(candidates[-1])
    
    leads = []
    for st, et in sampled:
        search_start = max(0.0, st - 0.08)
        search_end = min(audio_dur, min(et, st + 2.0))
        if search_end <= search_start + 0.05:
            search_end = min(audio_dur, st + 1.0)
        onset_t = detect_voice_onset(pcm, search_start, search_end, sr)
        lead = onset_t - st
        leads.append(lead)
        
    if not leads:
        return {"status": "skipped", "reason": "no valid samples"}
        
    mean_lead = float(sum(leads) / len(leads))
    if mean_lead > max_lead:
        return {
            "status": "failed",
            "mean_lead": round(mean_lead, 3),
            "max_lead_tolerance": max_lead,
            "error": f"Acoustic lead silence ({mean_lead:.3f}s) exceeds gate tolerance ({max_lead:.2f}s)"
        }
    return {
        "status": "passed",
        "mean_lead": round(mean_lead, 3),
        "sample_count": len(leads)
    }


def check_audio_physical_integrity(
    audio_path: Path,
    expected_duration: float,
    max_duration_delta: float = 0.25,
    max_silence_ratio: float = 0.35,
) -> dict:
    """Validate that audio file duration matches sentence timeline and is not a silent dummy."""
    audio_path = Path(audio_path)
    if not audio_path.is_file():
        return {"status": "failed", "error": f"audio file not found: {audio_path}"}
    pcm = decode_audio_to_pcm(str(audio_path), sr=16000)
    if pcm is None or len(pcm) == 0:
        return {"status": "failed", "error": f"cannot decode PCM from {audio_path}"}

    audio_dur = len(pcm) / 16000.0
    delta = abs(audio_dur - expected_duration)
    if delta > max_duration_delta:
        return {
            "status": "failed",
            "error": f"Audio duration ({audio_dur:.2f}s) deviates from timeline end ({expected_duration:.2f}s) by {delta:.2f}s (max allowed {max_duration_delta:.2f}s)",
            "audio_duration": round(audio_dur, 3),
            "expected_duration": round(expected_duration, 3),
            "delta": round(delta, 3),
        }

    frame_len = int(16000 * 0.05)
    total_frames = len(pcm) // frame_len
    if total_frames > 0:
        try:
            import numpy as np
            trimmed = pcm[:total_frames * frame_len].reshape(-1, frame_len).astype(np.float32)
            rms = np.sqrt(np.mean(trimmed ** 2, axis=1))
            # Calibrated dBFS relative to full scale: 20 * log10(rms / 32768.0)
            rms_db = 20.0 * np.log10(np.maximum(rms, 1e-5) / 32768.0)
            silent_count = int(np.sum(rms_db < -45.0))
            silence_ratio = silent_count / total_frames
        except Exception:
            silence_ratio = 0.0

        if silence_ratio > max_silence_ratio:
            return {
                "status": "failed",
                "error": f"Audio silence ratio ({silence_ratio:.1%}) exceeds maximum threshold ({max_silence_ratio:.0%})",
                "silence_ratio": round(silence_ratio, 3),
            }
    else:
        silence_ratio = 0.0

    return {
        "status": "passed",
        "audio_duration": round(audio_dur, 3),
        "expected_duration": round(expected_duration, 3),
        "delta": round(delta, 3),
        "silence_ratio": round(silence_ratio, 3),
    }


def smoke_check_html(html_path: Path, expected_chapters=None, audio_path=None):
    """Check the static reader contract without pretending to be a real browser."""
    html_path = Path(html_path)
    errors = []
    try:
        content = html_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        return {"status": "failed", "errors": [f"cannot read HTML: {exc}"]}
    if not content.lstrip().startswith("<!DOCTYPE html>"):
        errors.append("missing HTML5 doctype")
    if not re.search(r'<html\b[^>]*\blang="[a-z]{2}', content, re.IGNORECASE):
        errors.append("missing two-letter html lang attribute")
    if 'name="viewport"' not in content:
        errors.append("missing responsive viewport metadata")
    for element_id in REQUIRED_IDS:
        if f'id="{element_id}"' not in content:
            errors.append(f"missing required element id: {element_id}")
    for function_name in REQUIRED_FUNCTIONS:
        func_pattern = rf"(?:function\s+{re.escape(function_name)}\s*\(|(?:window\.)?{re.escape(function_name)}\s*=\s*function\s*\()"
        if not re.search(func_pattern, content):
            errors.append(f"missing required JavaScript function: {function_name}")

    # Validate JavaScript AST syntax in script blocks
    script_blocks = re.findall(r'<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>', content, re.DOTALL)
    for idx, script_content in enumerate(script_blocks, 1):
        if not script_content.strip():
            continue
        try:
            proc = subprocess.run(
                ["node", "-e", "const fs = require('fs'); new Function(fs.readFileSync(0, 'utf8'));"],
                input=script_content,
                capture_output=True,
                text=True,
                timeout=10,
            )
            if proc.returncode != 0:
                err_msg = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else "syntax error"
                errors.append(f"script block {idx} has invalid JavaScript syntax: {err_msg}")
        except FileNotFoundError:
            pass
        except subprocess.TimeoutExpired:
            errors.append(f"script block {idx} timed out during syntax validation")

    # Guard against dangling exported window assignments without declaration
    JS_LITERALS = {"true", "false", "null", "undefined", "NaN", "Infinity", "this", "window", "document"}
    window_exports = re.findall(r'\bwindow\.([a-zA-Z0-9_]+)\s*=\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*;', content)
    for exp_prop, orig_var in window_exports:
        if orig_var not in JS_LITERALS and not re.search(rf"\b(?:function|const|let|var|class)\s+{re.escape(orig_var)}\b", content):
            errors.append(f"exported variable '{orig_var}' (window.{exp_prop}) is not defined in script")

    # Guard against dangling inline onclick event handlers without declaration
    onclick_calls = re.findall(r'\bonclick=["\']\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\(', content)
    for fn_name in set(onclick_calls):
        if fn_name in {"closeDropdowns", "event", "if", "return"}:
            continue
        if not re.search(rf"\b(?:function\s+{re.escape(fn_name)}\s*\(|(?:const|let|var)\s+{re.escape(fn_name)}\s*=\s*(?:function|\([^)]*\)\s*=>)|window\.{re.escape(fn_name)}\s*=)", content):
            errors.append(f"inline onclick references undefined function: {fn_name}()")
    chapters = re.findall(r'<section\b[^>]*class="chapter-section[^>]*\bdata-ch="(\d+)"', content)
    if expected_chapters is not None and len(chapters) != expected_chapters:
        errors.append(f"expected {expected_chapters} chapter sections, found {len(chapters)}")
    if not re.search(r'<audio\b[^>]*\bid="audioTrack"[^>]*\bsrc="[^"]+"', content):
        errors.append("audioTrack has no source")
    if re.search(r'<h1 class="book-title">\s*([^<\n]+)\s*<br>\s*\1\s*</h1>', content, re.IGNORECASE):
        errors.append("found duplicate chapter title heading (e.g. TITLE<br>Title)")
    style_blocks = re.findall(r"<style[^>]*>(.*?)</style>", content, re.DOTALL)
    for idx, css in enumerate(style_blocks, 1):
        if css.count("{") != css.count("}"):
            errors.append(f"style block {idx} has unbalanced braces (open={css.count('{')}, close={css.count('}')})")
    errors.extend(_check_temporal_integrity(content))
    content_res = check_content_and_alignment_integrity(content)
    errors.extend(content_res["errors"])
    if audio_path:
        lead_res = check_acoustic_lead_silence(html_path, audio_path)
        if lead_res.get("status") == "failed":
            errors.append(lead_res["error"])
    return {
        "status": "passed" if not errors else "failed",
        "errors": errors,
        "chapter_count": len(chapters),
        "content_metrics": content_res["metrics"],
    }


def validate_semantic_review(review_path: Path, required_chapters=None):
    """Validate a human review record; semantic correctness is not auto-inferred."""
    errors = []
    try:
        data = json.loads(Path(review_path).read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError) as exc:
        return {"status": "failed", "errors": [f"invalid semantic review JSON: {exc}"]}
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        errors.append("semantic review schema_version must be 1")
    if data.get("status") != "approved":
        errors.append("semantic review status must be approved")
    for key in ("reviewer", "reviewed_at", "method"):
        if not isinstance(data.get(key), str) or not data[key].strip():
            errors.append(f"semantic review missing {key}")
    samples = data.get("samples")
    if not isinstance(samples, list) or not samples:
        errors.append("semantic review needs at least one sampled chapter")
        samples = []
    seen_chapters = set()
    required_checks = ("translation_accuracy", "alignment_semantics", "vocabulary_quality")
    for sample in samples:
        if not isinstance(sample, dict) or not isinstance(sample.get("chapter"), int):
            errors.append("semantic review sample has invalid chapter")
            continue
        chapter = sample["chapter"]
        seen_chapters.add(chapter)
        if not isinstance(sample.get("sentence_ids"), list) or not sample["sentence_ids"]:
            errors.append(f"chapter {chapter}: semantic review has no sentence samples")
        checks = sample.get("checks")
        if not isinstance(checks, dict) or any(checks.get(key) is not True for key in required_checks):
            errors.append(f"chapter {chapter}: all semantic checks must be explicitly true")
    if required_chapters is not None and not set(required_chapters).issubset(seen_chapters):
        missing = sorted(set(required_chapters) - seen_chapters)
        errors.append(f"missing semantic review samples for chapters: {missing}")
    return {"status": "passed" if not errors else "failed", "errors": errors, "sample_count": len(samples)}


def main():
    parser = argparse.ArgumentParser(description="Check reader quality contracts")
    parser.add_argument("html", type=Path)
    parser.add_argument("--semantic-review", type=Path)
    args = parser.parse_args()
    smoke = smoke_check_html(args.html)
    print(json.dumps({"smoke": smoke}, ensure_ascii=False, indent=2))
    if args.semantic_review:
        semantic = validate_semantic_review(args.semantic_review)
        print(json.dumps({"semantic": semantic}, ensure_ascii=False, indent=2))
        return 0 if smoke["status"] == semantic["status"] == "passed" else 1
    return 0 if smoke["status"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
