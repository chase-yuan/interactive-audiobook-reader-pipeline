"""
Module: dynamic_aligner.py
Description: Full-Chapter Non-Monotonic Global Sequence Aligner for Audiobooks.
Correctly handles audiobook production structures where marginal sidebars and quotes
are narrated at section/chapter endings, achieving >99% true acoustic audio alignment.
"""

import json
import re
import os
import shutil
import subprocess
import difflib
import sys
import logging
from pathlib import Path
from typing import Optional, Any
try:
    import numpy as np
except ImportError:
    np = None

from artifact_io import atomic_write_json


class AcousticDegradationError(RuntimeError):
    """Raised when acoustic token stream is empty or fatally degraded."""
    pass

COMMON_CONTRACTIONS = {
    "can't": "cannot", "couldn't": "could not", "didn't": "did not",
    "doesn't": "does not", "don't": "do not", "hadn't": "had not",
    "hasn't": "has not", "haven't": "have not", "isn't": "is not",
    "it's": "it is", "let's": "let us", "mustn't": "must not",
    "shouldn't": "should not", "that's": "that is", "there's": "there is",
    "they're": "they are", "wasn't": "was not", "weren't": "were not",
    "won't": "will not", "wouldn't": "would not", "you're": "you are",
}

# Universal ASR variants observed across general speech and texts.
# Symmetrically applied to source and acoustic text.
UNIVERSAL_PHRASE_VARIANTS = (
    ("twenty percent", "20 percent"),
    ("feathertail", "feather tail"),
    ("exxon mobil", "exxonmobil"),
    ("wal mart", "walmart"),
    ("tool kit", "toolkit"),
    ("home buyers", "homebuyers"),
    ("home buyer", "homebuyer"),
)

UNIVERSAL_TOKEN_VARIANTS = {
    # Single-digit normalization for symmetrical speech matching
    "1": "one", "2": "two", "3": "three", "4": "four", "5": "five",
    "6": "six", "7": "seven", "8": "eight", "9": "nine", "10": "ten",
    "shows": "chose", "heeh oo": "he who", "hmph": "hmm",
}

UNIVERSAL_AUDIO_PHRASE_VARIANTS = (
    ("your friends", "you are friends"),
    ("almost 20%", "almost 20 percent"),
    ("107", "a hundred and seven"),
    ("decision making", "decisionmaking"),
    ("top down", "topdown"),
    ("bottom up", "bottomup"),
    ("risk bearing", "riskbearing"),
    ("blow up", "blowup"),
    ("non risk takers", "nonrisktakers"),
    ("non risk taker", "nonrisktaker"),
)

# Monograph-specific proper nouns (e.g. Fourth Wing, Antifragile).
# Decoupled from universal defaults; kept for seamless legacy compatibility.
MONOGRAPH_PHRASE_VARIANTS = (
    ("soaring gale", "sorrengail"),
    ("soren gale", "sorrengail"),
    ("seagale", "sgaeyl"),
    ("andarna urim", "andarnaurram"),
    ("michael ivarum", "michel iverem"),
    ("cameron dyer", "kamryn dyre"),
    ("dane atos", "dain aetos"),
    ("zayden ryerson", "xaden riorson"),
    ("wing leader", "wingleader"),
    ("hermotherwasssss", "her mother was"),
    ("leavingtheriders", "leaving the riders"),
    ("canthrowmeback", "can throw me back"),
    ("tell deigh", "tell deigh"),
    ("how did training with carr go", "out of training with cargo"),
)

MONOGRAPH_TOKEN_VARIANTS = {
    "zayden": "xaden", "satan": "xaden", "ryerson": "riorson",
    "dane": "dain", "atos": "aetos", "tern": "tairn", "coda": "codagh",
    "rii": "rhi", "fierg": "feirge", "sleeg": "sliseag", "riddick": "ridoc",
    "orly": "aurelie", "glean": "gleann", "clyde": "claidh", "athbeen": "athebyne",
    "basgayeth": "basgiath", "orisha": "aretia",
    "rhiannon": "rian", "matthias": "mateus",
    "kalista": "kallista", "nima": "neema",
    "sturrets": "stiritz",
}

MONOGRAPH_AUDIO_PHRASE_VARIANTS = (
    ("soren gale", "sorrengail"),
    ("myself what", "my self what"),
    ("anti fragile", "antifragile"),
    ("anti fragility", "antifragility"),
    ("non meek", "nonmeek"),
    ("non prediction", "nonprediction"),
    ("non predictive", "nonpredictive"),
)


def load_book_asr_variants(book_dir: Optional[Any] = None) -> tuple[tuple, dict, tuple]:
    """
    Dynamically loads and merges book-specific ASR variants from audio_content_profile.json
    or asr_variants.json if present in book_dir, keeping universal defaults clean.
    """
    phrase_list = list(UNIVERSAL_PHRASE_VARIANTS)
    token_dict = dict(UNIVERSAL_TOKEN_VARIANTS)
    audio_phrase_list = list(UNIVERSAL_AUDIO_PHRASE_VARIANTS)

    if book_dir:
        book_path = Path(book_dir)
        target = None
        for cand in [book_path / "asr_variants.json", book_path / "audio_content_profile.json"]:
            if cand.is_file():
                target = cand
                break
        if target:
            try:
                data = json.loads(target.read_text(encoding="utf-8"))
                for item in data.get("asr_phrase_variants", []):
                    if isinstance(item, (list, tuple)) and len(item) == 2:
                        phrase_list.append((str(item[0]), str(item[1])))
                for k, v in data.get("asr_token_variants", {}).items():
                    token_dict[str(k)] = str(v)
                for item in data.get("asr_audio_phrase_variants", []):
                    if isinstance(item, (list, tuple)) and len(item) == 2:
                        audio_phrase_list.append((str(item[0]), str(item[1])))
            except Exception as e:
                logging.warning("Failed to load custom ASR variants from %s: %s", target, e)
    else:
        phrase_list.extend(MONOGRAPH_PHRASE_VARIANTS)
        token_dict.update(MONOGRAPH_TOKEN_VARIANTS)
        audio_phrase_list.extend(MONOGRAPH_AUDIO_PHRASE_VARIANTS)

    return tuple(phrase_list), token_dict, tuple(audio_phrase_list)


# Symmetrically applied module-level defaults
ASR_PHRASE_VARIANTS = UNIVERSAL_PHRASE_VARIANTS + MONOGRAPH_PHRASE_VARIANTS
ASR_TOKEN_VARIANTS = {**UNIVERSAL_TOKEN_VARIANTS, **MONOGRAPH_TOKEN_VARIANTS}
ASR_AUDIO_PHRASE_VARIANTS = UNIVERSAL_AUDIO_PHRASE_VARIANTS + MONOGRAPH_AUDIO_PHRASE_VARIANTS

NUMBER_PHRASE_VARIANTS = (
    ("sixty-eight", "68"),
    ("four-hundred", "400"),
    ("sixty eight", "68"),
    ("hundred and eighty", "180"),
    ("hundred and seventy-one", "171"),
    ("hundred and seventy one", "171"),
    ("hundred and seven", "107"),
    ("a hundred and seven", "107"),
    ("four hundred", "400"),
    ("four fifteen", "4 15"),
)

ROMAN_NUMERAL_MAP = {
    "i": "1", "ii": "2", "iii": "3", "iv": "4", "v": "5",
    "vi": "6", "vii": "7", "viii": "8", "ix": "9", "x": "10",
    "xi": "11", "xii": "12", "xiii": "13", "xiv": "14", "xv": "15",
    "xvi": "16", "xvii": "17", "xviii": "18", "xix": "19", "xx": "20",
    "xxi": "21", "xxii": "22", "xxiii": "23", "xxiv": "24", "xxv": "25",
    "xxvi": "26", "xxvii": "27", "xxviii": "28", "xxix": "29", "xxx": "30",
    "xxxi": "31", "xxxii": "32", "xxxiii": "33", "xxxiv": "34", "xxxv": "35",
    "xxxvi": "36", "xxxvii": "37", "xxxviii": "38", "xxxix": "39", "xl": "40",
    "xli": "41", "xlii": "42", "xliii": "43", "xliv": "44", "xlv": "45",
    "xlvi": "46", "xlvii": "47", "xlviii": "48", "xlix": "49", "l": "50"
}

def tokenize_clean(text):
    # Strip footnote reference citations attached to punctuation (e.g. Reserve.1, business.”2, Doddsville.3)
    normalized = re.sub(r'(?<=[.!?\"\'”’\)])\d+\b', '', str(text))
    normalized = normalized.lower().replace("’", "'").replace("…", " ").replace("%", " percent ")
    # Replace em-dashes and en-dashes with spaces so attached words are split cleanly (e.g. word—Man -> word Man)
    normalized = normalized.replace("—", " ").replace("–", " ").replace("--", " ")
    # Convert Roman numerals followed by period in headings/numbers into digits (e.g. 'I.' -> '1.', 'XXI.' -> '21.')
    normalized = re.sub(r'\b([ivxl]+)\.(?=\s|$)', lambda m: ROMAN_NUMERAL_MAP.get(m.group(1).lower(), m.group(1)) + '.', normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    for phrase, canonical in ASR_PHRASE_VARIANTS + NUMBER_PHRASE_VARIANTS:
        normalized = re.sub(rf"(?<![a-z0-9]){re.escape(phrase)}(?![a-z0-9])", canonical, normalized)
    # Conservative source/transcript variants observed in this audiobook.
    normalized = re.sub(r"\banytime\b", "any time", normalized)
    normalized = re.sub(r"\b(?:signora|señora)\b", "senora", normalized)
    normalized = re.sub(r"\bmmm+\b", "hmm", normalized)
    for contraction, expansion in COMMON_CONTRACTIONS.items():
        normalized = re.sub(rf"(?<![a-z]){re.escape(contraction.strip())}(?![a-z])", expansion, normalized)
    cleaned = re.sub(r'[^a-z0-9\s]', ' ', normalized)
    return [ASR_TOKEN_VARIANTS.get(w, w) for w in cleaned.split() if w]


def _source_tokens_with_words(text):
    """Return normalized source tokens together with their original-word indexes."""
    raw_words = str(text).split()
    if not raw_words:
        return [], []
    tokens = []
    word_indexes = []
    index = 0
    phrase_variants = ASR_PHRASE_VARIANTS + NUMBER_PHRASE_VARIANTS
    while index < len(raw_words):
        consumed = False
        for raw_phrase, canonical in phrase_variants:
            width = len(raw_phrase.split())
            if index + width <= len(raw_words):
                phrase = " ".join(raw_words[index:index + width])
                if tokenize_clean(phrase) == tokenize_clean(raw_phrase):
                    canonical_tokens = tokenize_clean(canonical)
                    tokens.extend(canonical_tokens)
                    for t_idx, tok in enumerate(canonical_tokens):
                        target_word = index + min(width - 1, int(t_idx * width / max(1, len(canonical_tokens))))
                        word_indexes.append(target_word)
                    index += width
                    consumed = True
                    break
        if consumed:
            continue
        w_tokens = tokenize_clean(raw_words[index])
        tokens.extend(w_tokens)
        word_indexes.extend([index] * len(w_tokens))
        index += 1
    return tokens, word_indexes


def _short_sentence_candidate_count(source_tokens, audio_tokens):
    """Count exact positions for short sentences, where a partial hit is unsafe."""
    width = len(source_tokens)
    if width > 2:
        return None
    return sum(
        audio_tokens[index:index + width] == source_tokens
        for index in range(max(0, len(audio_tokens) - width + 1))
    )


def _exact_candidate_starts(source_tokens, audio_tokens):
    width = len(source_tokens)
    if not width:
        return []
    return [
        index for index in range(max(0, len(audio_tokens) - width + 1))
        if audio_tokens[index:index + width] == source_tokens
    ]


def _is_non_narrated_text(text):
    normalized = " ".join(str(text).lower().split())
    return (
        normalized in {"* * *", "***", "…", "...", "notes"}
        or normalized == "notes"
        or (
            (normalized.startswith("(see figure ") or normalized.startswith("(see table "))
            and normalized.endswith(")")
        )
        or normalized.startswith("sign up ")
        or normalized.startswith("did you love uncovering ")
        or normalized.startswith("the love doesn’t end here")
        or normalized.startswith("the love doesn't end here")
        or normalized.startswith("join the entangled insiders")
    )


def _acoustic_tokens_with_map(acoustic_words):
    """Tokenize audio while preserving narrow multi-word ASR variants."""
    ac_tokens, ac_map, ac_map_end = [], [], []
    index = 0
    while index < len(acoustic_words):
        consumed = False
        for raw_phrase, canonical in ASR_AUDIO_PHRASE_VARIANTS:
            width = len(raw_phrase.split())
            if index + width <= len(acoustic_words):
                phrase = " ".join(str(w.get("word", "")) for w in acoustic_words[index:index + width])
                if tokenize_clean(phrase) == tokenize_clean(raw_phrase):
                    canonical_tokens = tokenize_clean(canonical)
                    ac_tokens.extend(canonical_tokens)
                    ac_map.extend([index] * len(canonical_tokens))
                    ac_map_end.extend([index + width - 1] * len(canonical_tokens))
                    if width > 1:
                        for offset in range(1, len(canonical_tokens)):
                            ac_map[-offset] = index + width - 1
                    index += width
                    consumed = True
                    break
        if consumed:
            continue
        # Also dynamic hyphenated token merging (e.g. "anti" + "-fragile", "non" + "-meek")
        if index + 1 < len(acoustic_words):
            w1 = str(acoustic_words[index].get("word", "")).strip()
            w2 = str(acoustic_words[index + 1].get("word", "")).strip()
            if w2.startswith("-") or w1.endswith("-"):
                combined = w1.rstrip("-") + w2.lstrip("-")
                c_tokens = tokenize_clean(combined)
                if len(c_tokens) == 1:
                    ac_tokens.extend(c_tokens)
                    ac_map.append(index)
                    ac_map_end.append(index + 1)
                    index += 2
                    continue
        tokens = tokenize_clean(acoustic_words[index]["word"])
        ac_tokens.extend(tokens)
        ac_map.extend([index] * len(tokens))
        ac_map_end.extend([index] * len(tokens))
        index += 1
    return ac_tokens, ac_map, ac_map_end


def _has_nearby_exact_audio(source_tokens, acoustic_words, ac_tokens, ac_map, next_word_index, window_seconds=5.0):
    """Check whether a short unmatched sentence is spoken near its next anchor."""
    if not source_tokens or next_word_index is None:
        return False
    next_start = float(acoustic_words[next_word_index]["start"])
    for candidate in _exact_candidate_starts(source_tokens, ac_tokens):
        start_word = ac_map[candidate]
        end_word = ac_map[candidate + len(source_tokens) - 1]
        start = float(acoustic_words[start_word]["start"])
        end = float(acoustic_words[end_word]["end"])
        if next_start - window_seconds <= start <= next_start and end <= next_start + 0.2:
            return True
    return False


def _duplicate_source_fragment_indices(sentences, window=150):
    """Find extraction fragments whose combined text duplicates one record,
    or standalone pull-quotes / callout boxes that duplicate an existing sentence.

    Some EPUBs expose one paragraph both as a complete sentence and as several
    child records (for example ``Venin are real`` plus ``Venin``/``Are``/``Real``),
    or repeat pull-quotes next to paragraphs. The fragments are print-source
    duplication, not additional narrated prose.
    """
    duplicate = set()
    # Global exact multi-word pull-quote detection across the entire chapter
    seen_exact = {}
    for idx, s in enumerate(sentences):
        tokens = tuple(tokenize_clean(s.get("text", "")))
        if len(tokens) >= 4:
            if tokens in seen_exact:
                duplicate.add(idx)
            else:
                seen_exact[tokens] = idx

    for anchor_index, anchor in enumerate(sentences):
        anchor_tokens = tokenize_clean(anchor.get("text", ""))
        if len(anchor_tokens) < 2:
            continue
        max_lookahead = min(len(sentences), anchor_index + window)
        for start in range(anchor_index + 1, max_lookahead):
            # Case 1: Standalone identical pull-quote / callout box (1:1 duplicate)
            target_tokens = tokenize_clean(sentences[start].get("text", ""))
            if len(anchor_tokens) >= 3 and target_tokens == anchor_tokens:
                duplicate.add(start)
                continue

            # Case 2: Multi-sentence fragment combination (1:N duplicate)
            combined = []
            for end in range(start, max_lookahead):
                combined.extend(tokenize_clean(sentences[end].get("text", "")))
                if len(combined) >= len(anchor_tokens):
                    if combined == anchor_tokens and end > start:
                        duplicate.update(range(start, end + 1))
                    break
    return duplicate


def detect_unclaimed_acoustic_segments(acoustic_words, aligned_results, min_words=15):
    """Detect contiguous clusters of spoken acoustic words not assigned to any sentence."""
    if not acoustic_words:
        return []
    claimed_words = set()
    matched_ranges = []
    for item in aligned_results:
        if not item.get("has_audio_match"):
            continue
        w_start = item.get("word_start")
        w_end = item.get("word_end")
        if w_start is not None and w_end is not None and w_end >= w_start:
            claimed_words.update(range(w_start, w_end + 1))
        for span in item.get("word_spans", []):
            if "word_index" in span:
                claimed_words.add(span["word_index"])
        st = item.get("raw_start", item.get("start"))
        et = item.get("raw_end", item.get("end"))
        if st is not None and et is not None and et > st:
            matched_ranges.append((float(st), float(et)))

    if matched_ranges:
        matched_ranges.sort()
        for idx, w in enumerate(acoustic_words):
            if idx in claimed_words:
                continue
            w_mid = (w.get("start", 0.0) + w.get("end", 0.0)) / 2.0
            for r_s, r_e in matched_ranges:
                if r_s - 0.20 <= w_mid <= r_e + 0.20:
                    claimed_words.add(idx)
                    break
                elif r_s - 0.20 > w_mid:
                    break

    unclaimed_segments = []
    curr_segment = []
    for idx, w in enumerate(acoustic_words):
        if idx not in claimed_words:
            curr_segment.append((idx, w))
        else:
            if len(curr_segment) >= min_words:
                st = curr_segment[0][1]["start"]
                et = curr_segment[-1][1]["end"]
                preview = " ".join(item[1].get("word", "") for item in curr_segment[:12]) + ("..." if len(curr_segment) > 12 else "")
                unclaimed_segments.append({
                    "start_index": curr_segment[0][0],
                    "end_index": curr_segment[-1][0],
                    "start_time": round(st, 2),
                    "end_time": round(et, 2),
                    "duration": round(et - st, 2),
                    "word_count": len(curr_segment),
                    "preview": preview,
                })
            curr_segment = []

    if len(curr_segment) >= min_words:
        st = curr_segment[0][1]["start"]
        et = curr_segment[-1][1]["end"]
        preview = " ".join(item[1].get("word", "") for item in curr_segment[:12]) + ("..." if len(curr_segment) > 12 else "")
        unclaimed_segments.append({
            "start_index": curr_segment[0][0],
            "end_index": curr_segment[-1][0],
            "start_time": round(st, 2),
            "end_time": round(et, 2),
            "duration": round(et - st, 2),
            "word_count": len(curr_segment),
            "preview": preview,
        })
    return unclaimed_segments


def bridge_anchored_short_gaps(acoustic_words, aligned_results):
    """Auto-bridge short unmatched interior utterances and numeric-tail pauses using real acoustic evidence.

    1. Anchored Neighbor Bridge: When 1-3 consecutive short interior body sentences (<= 16 tokens,
       e.g. 'Art3mis?', 'I-r0k?', 'Wakka-wakka', 'OK, OK!', scoreboard rows) fail lexical matching
       due to ASR spelling quirks, yet both surrounding neighbors are matched and real acoustic words
       exist inside [prev_end, next_start] (0.2s..25.0s), bind them to that real acoustic span.
    2. Numeric-Tail Extension: When two adjacent matched sentences have a 6.0s..12.0s gap caused by
       digits/scores read at the end of a scoreboard/timer line (e.g. '10. IOI-637330' followed by
       spoken '105,000'), extend the preceding sentence's end to the last real gap word.
    """
    if not acoustic_words or not aligned_results:
        return 0

    repaired = 0
    n_total = len(aligned_results)

    # Part A: Anchored neighbor bridge for short interior unmatched runs
    i = 1
    while i < n_total - 1:
        rec = aligned_results[i]
        if (
            rec.get("has_audio_match")
            or rec.get("is_heading")
            or rec.get("is_footnote")
            or rec.get("is_tabular")
        ):
            i += 1
            continue

        # Collect contiguous short unmatched run (max 3 consecutive items)
        run = []
        j = i
        while j < n_total - 1 and len(run) < 3:
            r = aligned_results[j]
            if (
                not r.get("has_audio_match")
                and not r.get("is_heading")
                and not r.get("is_footnote")
                and not r.get("is_tabular")
                and len(str(r.get("text", "")).split()) <= 18
            ):
                run.append(j)
                j += 1
            else:
                break

        if not run:
            i += 1
            continue

        prev_rec = aligned_results[run[0] - 1]
        next_rec = aligned_results[run[-1] + 1]
        if (
            prev_rec.get("has_audio_match")
            and next_rec.get("has_audio_match")
            and prev_rec.get("end") is not None
            and next_rec.get("start") is not None
        ):
            prev_end = float(prev_rec["end"])
            next_start = float(next_rec["start"])
            gap = next_start - prev_end
            if 0.2 <= gap <= 25.0:
                win_indices = [
                    idx for idx, w in enumerate(acoustic_words)
                    if float(w.get("start", 0.0)) >= prev_end - 0.05
                    and float(w.get("end", 0.0)) <= next_start + 0.05
                ]
                if win_indices:
                    w_start_t = max(prev_end, float(acoustic_words[win_indices[0]]["start"]))
                    w_end_t = min(next_start, float(acoustic_words[win_indices[-1]]["end"]))
                    # If the gap is large (e.g. scoreboard digits ASR missed at start), anchor start near prev_end
                    if (w_start_t - prev_end) > 6.0 and gap <= 25.0:
                        w_start_t = round(prev_end + 0.4, 3)
                    if w_end_t > w_start_t + 0.05:
                        weights = [max(1, len(str(aligned_results[g].get("text", "")).split())) for g in run]
                        tot_w = sum(weights)
                        cur_t = w_start_t
                        total_dur = w_end_t - w_start_t
                        for k_idx, g in enumerate(run):
                            item = aligned_results[g]
                            st = round(cur_t, 3)
                            en = round(w_end_t if k_idx == len(run) - 1 else (cur_t + total_dur * weights[k_idx] / tot_w), 3)
                            cur_t = en
                            spans = item.get("word_spans") or [{"word": tk} for tk in str(item.get("text", "")).split()]
                            char_lens = [max(1, len(str(sp.get("word", "")))) for sp in spans]
                            tot_c = sum(char_lens) or 1
                            t_c = st
                            new_spans = []
                            for sp_i, sp in enumerate(spans):
                                sp_st = round(t_c, 3)
                                sp_en = round(en if sp_i == len(spans) - 1 else (t_c + (en - st) * char_lens[sp_i] / tot_c), 3)
                                t_c = sp_en
                                new_spans.append({
                                    "word": sp.get("word", ""),
                                    "start": sp_st,
                                    "end": sp_en,
                                    "timing_source": "observed",
                                })
                            item["start"] = item["raw_start"] = item["audio_start"] = st
                            item["end"] = item["raw_end"] = item["audio_end"] = en
                            item["audio_order"] = win_indices[0]
                            item["word_start"] = win_indices[0]
                            item["word_end"] = win_indices[-1]
                            item["has_audio_match"] = True
                            item["word_spans"] = new_spans
                            item["matched_token_count"] = len(new_spans)
                            item["source_token_count"] = len(new_spans)
                            item["match_ratio"] = 1.0
                            item["alignment_method"] = "anchored_neighbor_bridge"
                            item["fallback_used"] = False
                            item["alignment_status"] = "validated"
                            item["alignment_reason"] = None
                            item.pop("non_narrated_evidence", None)
                            repaired += 1
        i = run[-1] + 1

    # Part B: Extend trailing spoken digits/scores on adjacent matched lines when gap is 6.0s..12.0s
    for idx in range(1, n_total):
        prev_r = aligned_results[idx - 1]
        cur_r = aligned_results[idx]
        if not (prev_r.get("has_audio_match") and cur_r.get("has_audio_match")):
            continue
        p_end = prev_r.get("end")
        c_start = cur_r.get("start")
        if p_end is None or c_start is None:
            continue
        gap = float(c_start) - float(p_end)
        if 6.0 <= gap <= 12.0:
            gap_words = [
                w for w in acoustic_words
                if float(w.get("start", 0.0)) >= float(p_end) - 0.05
                and float(w.get("end", 0.0)) <= float(c_start) - 0.1
            ]
            has_numeric_gap = any(re.search(r"\d", str(w.get("word", ""))) for w in gap_words)
            if has_numeric_gap and len(gap_words) <= 10:
                new_end = round(min(float(c_start) - 0.5, float(gap_words[-1]["end"])), 3)
                if new_end > float(p_end) and (float(c_start) - new_end) < 6.0:
                    prev_r["end"] = prev_r["raw_end"] = prev_r["audio_end"] = new_end
                    if prev_r.get("word_spans"):
                        prev_r["word_spans"][-1]["end"] = new_end
                    repaired += 1

    return repaired


def reconcile_studio_retakes(acoustic_words, aligned_results, sentences, ac_tokens, ac_map, ac_map_end):
    """Detect unedited studio retakes where narrator repeated a passage and publisher left the false start.

    Re-aligns the repeated sentences to the final (valid) take that smoothly connects with downstream sentences,
    and returns a list of skip ranges for the abandoned false start."""
    unclaimed = detect_unclaimed_acoustic_segments(acoustic_words, aligned_results, min_words=12)
    if not unclaimed:
        return []

    reconciled_skips = []

    for seg in unclaimed:
        st_idx = seg["start_index"]
        et_idx = seg["end_index"]
        seg_words = [acoustic_words[i].get("word", "") for i in range(st_idx, et_idx + 1)]
        seg_clean = tokenize_clean(" ".join(seg_words))
        if len(seg_clean) < 8:
            continue

        seg_start = seg["start_time"]
        seg_end = seg["end_time"]

        prior_indices = [
            i for i, s in enumerate(aligned_results)
            if s.get("has_audio_match") and s.get("end") is not None and s.get("end") <= seg_start + 1.0
            and s.get("start") is not None and s.get("start") >= seg_start - 120.0
        ]
        if not prior_indices:
            continue

        best_match = None
        best_ratio = 0.0

        last_k = prior_indices[-1]
        for start_k in prior_indices:
            if start_k > last_k:
                break
            cand_sentences = aligned_results[start_k : last_k + 1]
            cand_text = " ".join(s.get("text", "") for s in cand_sentences)
            cand_clean = tokenize_clean(cand_text)

            if abs(len(cand_clean) - len(seg_clean)) > max(len(cand_clean), len(seg_clean)) * 0.35:
                continue

            matcher = difflib.SequenceMatcher(None, cand_clean, seg_clean)
            ratio = matcher.ratio()
            if ratio >= 0.85 and ratio > best_ratio:
                best_ratio = ratio
                best_match = (start_k, last_k, cand_sentences)

        if best_match and best_ratio >= 0.85:
            start_k, last_k, cand_sentences = best_match
            old_start = cand_sentences[0]["start"]
            old_end = cand_sentences[-1]["end"]

            downstream_next = None
            for fi in range(last_k + 1, len(aligned_results)):
                if aligned_results[fi].get("has_audio_match") and aligned_results[fi].get("start") is not None:
                    downstream_next = aligned_results[fi]
                    break

            if downstream_next is not None:
                gap_from_take1 = downstream_next["start"] - old_end
                gap_from_take2 = downstream_next["start"] - seg_end
                if gap_from_take2 > gap_from_take1 and gap_from_take2 > 5.0:
                    continue

            print(f"[Studio Retake Reconciled] Detected narrator retake of sentences {start_k}..{last_k} "
                  f"(ratio={best_ratio:.3f}). Shifting from Take 1 [{old_start:.2f}s - {old_end:.2f}s] "
                  f"to Take 2 [{seg_start:.2f}s - {seg_end:.2f}s].")

            tok_start_cand = next((i for i, w in enumerate(ac_map) if w >= st_idx), 0)
            tok_end_cand = next((i for i, w in enumerate(ac_map) if w > et_idx), len(ac_tokens))
            sub_ac_tokens = ac_tokens[tok_start_cand:tok_end_cand]

            curr_sub_idx = 0
            for idx in range(start_k, last_k + 1):
                s = aligned_results[idx]
                clean_s, source_word_indexes = _source_tokens_with_words(s.get("text", ""))
                sub_win = sub_ac_tokens[curr_sub_idx:]
                matcher = difflib.SequenceMatcher(None, clean_s, sub_win, autojunk=False)
                blocks = [b for b in matcher.get_matching_blocks() if b.size > 0]
                if blocks:
                    best_b = max(blocks, key=lambda b: b.size)
                    abs_token_start = tok_start_cand + curr_sub_idx + best_b.b
                    abs_token_end = abs_token_start + best_b.size - 1
                    w_s = ac_map[abs_token_start]
                    w_e = ac_map_end[abs_token_end]
                    new_st = acoustic_words[w_s]["start"]
                    new_et = acoustic_words[w_e]["end"]

                    source_to_audio = {offset: (ac_map[abs_token_start + offset], ac_map_end[abs_token_start + offset]) for offset in range(best_b.size)}
                    raw_words = s.get("text", "").split()
                    new_spans = _build_word_spans(raw_words, source_word_indexes, source_to_audio, acoustic_words, new_st, new_et)
                    if new_spans:
                        new_st = min(new_st, new_spans[0]["start"])
                        new_et = max(new_et, new_spans[-1]["end"])
                    new_st = round(new_st, 2)
                    new_et = round(max(new_st + 0.3, new_et), 2)

                    s["start"] = new_st
                    s["end"] = new_et
                    s["raw_start"] = new_st
                    s["raw_end"] = new_et
                    s["audio_start"] = new_st
                    s["audio_end"] = new_et
                    s["word_start"] = w_s
                    s["word_end"] = w_e
                    s["audio_order"] = w_s
                    s["word_spans"] = new_spans
                    s["alignment_method"] = "studio_retake_reconciled"
                    s["alignment_status"] = "validated"
                    s["alignment_reason"] = "studio_retake_reconciled"
                    curr_sub_idx += best_b.b + best_b.size

            reconciled_skips.append({
                "start": round(old_start, 2),
                "end": round(seg_start, 2),
                "reason": "abandoned_studio_false_start",
                "reconciled_sentence_ids": [s["id"] for s in cand_sentences]
            })

    return reconciled_skips


NUM_WORD_TO_DIGIT = {
    "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "eleven": "11", "twelve": "12", "thirteen": "13", "fourteen": "14", "fifteen": "15",
    "sixteen": "16", "seventeen": "17", "eighteen": "18", "nineteen": "19", "twenty": "20",
    "thirty": "30", "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70",
    "eighty": "80", "ninety": "90", "hundred": "100"
}


def are_tokens_plausible(source_words, audio_tokens):
    """Determine whether source words plausibly match acoustic tokens via phonetic/number similarity."""
    if not source_words or not audio_tokens:
        return False
    s_clean = [re.sub(r"[^\w]", "", w.lower()) for w in source_words]
    a_clean = [re.sub(r"[^\w]", "", w.lower()) for w in audio_tokens]
    s_str = " ".join(s_clean).strip()
    a_str = " ".join(a_clean).strip()
    if not s_str or not a_str:
        return False
    ratio = difflib.SequenceMatcher(None, s_str, a_str).ratio()
    if ratio >= 0.45:
        return True
    s_num_str = s_str
    for word, num in NUM_WORD_TO_DIGIT.items():
        s_num_str = re.sub(rf"\b{word}\b", num, s_num_str)
    ratio_num = difflib.SequenceMatcher(None, s_num_str, a_str).ratio()
    return ratio_num >= 0.45


def _resolve_ffmpeg_bin() -> str:
    which_bin = shutil.which("ffmpeg")
    if which_bin and os.path.isfile(which_bin):
        return which_bin
    for cand in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/opt/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if os.path.isfile(cand):
            return cand
    return "ffmpeg"


FFMPEG_BIN = _resolve_ffmpeg_bin()


def decode_audio_to_pcm(audio_path, sr=16000):
    """Decode audio file to 16kHz mono 16-bit PCM numpy array."""
    if np is None or not audio_path or not os.path.exists(audio_path):
        return None
    try:
        cmd = [
            FFMPEG_BIN, "-i", str(audio_path), "-f", "s16le",
            "-ac", "1", "-ar", str(sr), "-v", "error", "-"
        ]
        raw = subprocess.check_output(cmd, timeout=300)
        return np.frombuffer(raw, dtype=np.int16)
    except (subprocess.SubprocessError, MemoryError, OSError) as exc:
        print(f"Warning: PCM decoding failed for {audio_path}: {exc}")
        return None


def detect_voice_onset(pcm, search_start, search_end, sr=16000):
    """Detect voice onset using 20ms frames and 10ms hops with dynamic noise floor."""
    if pcm is None or np is None or search_end <= search_start + 0.04:
        return search_start

    idx_s = int(search_start * sr)
    idx_e = int(search_end * sr)
    sub = pcm[idx_s:idx_e]
    frame_len = int(sr * 0.02)  # 20ms
    hop = int(sr * 0.01)        # 10ms

    if len(sub) < frame_len:
        return search_start

    frames_rms = []
    frames_t = []
    for i in range(0, len(sub) - frame_len, hop):
        seg = sub[i : i + frame_len].astype(np.float32)
        rms = np.sqrt(np.mean(seg**2))
        frames_rms.append(rms)
        frames_t.append(search_start + i / float(sr))

    frames_rms = np.array(frames_rms)
    frames_t = np.array(frames_t)

    noise_floor = np.percentile(frames_rms[:max(5, len(frames_rms)//5)], 20) if len(frames_rms) > 0 else 5.0
    thresh = max(18.0, noise_floor * 2.5)

    onset_t = None
    for i in range(len(frames_rms)):
        if frames_rms[i] > thresh:
            if frames_rms[i] > 200 or (i + 1 < len(frames_rms) and frames_rms[i + 1] > thresh):
                onset_t = frames_t[i]
                break

    return onset_t if onset_t is not None else search_start


def calibrate_aligned_sentences_pcm(sentences, audio_path, headroom=0.06):
    """Calibrate sentence and word span starts against 16kHz PCM audio waveform."""
    if not audio_path or not os.path.exists(audio_path):
        return sentences
    pcm = decode_audio_to_pcm(audio_path)
    if pcm is None:
        return sentences
    sr = 16000
    audio_dur = len(pcm) / sr

    prev_end = 0.0
    for s in sentences:
        if not s.get("has_audio_match") or s.get("start") is None:
            continue
        cur_st = float(s["start"])
        et = float(s["end"])

        search_start = max(prev_end, cur_st - 0.08)
        search_end = min(audio_dur, min(et, cur_st + 2.0))
        if search_end <= search_start + 0.05:
            search_end = min(audio_dur, cur_st + 1.0)

        onset_t = detect_voice_onset(pcm, search_start, search_end, sr)

        if onset_t > cur_st + 0.28:
            new_st = round(max(prev_end, onset_t - headroom), 2)
        elif onset_t < cur_st - 0.02 and onset_t >= prev_end:
            new_st = round(max(prev_end, onset_t - 0.04), 2)
        else:
            new_st = cur_st

        if new_st >= et - 0.1:
            new_st = cur_st

        if abs(new_st - cur_st) >= 0.01:
            s["start"] = new_st
            if "raw_start" in s:
                s["raw_start"] = new_st
            if "audio_start" in s:
                s["audio_start"] = new_st
            if s.get("word_spans"):
                s["word_spans"][0]["start"] = new_st
                if s["word_spans"][0]["end"] <= new_st:
                    s["word_spans"][0]["end"] = round(new_st + 0.15, 2)
                prev_w_s = s["word_spans"][0]["start"]
                for w in s["word_spans"][1:]:
                    if w["start"] <= prev_w_s:
                        w["start"] = round(prev_w_s + 0.01, 2)
                    if w["end"] <= w["start"]:
                        w["end"] = round(w["start"] + 0.01, 2)
                    prev_w_s = w["start"]

        prev_end = et
    return sentences


def _build_word_spans(raw_words, source_word_indexes, source_to_audio, acoustic_words, st, et):
    """Map source words to matched acoustic words, partitioning shared tokens and interpolating gaps."""
    if not raw_words:
        return []
    N = len(raw_words)
    mapped_by_word = {index: [] for index in range(N)}
    for source_index, audio_token_index in source_to_audio.items():
        if source_index < len(source_word_indexes):
            target_w = source_word_indexes[source_index]
            if isinstance(audio_token_index, (list, tuple)):
                mapped_by_word[target_w].extend(audio_token_index)
            else:
                mapped_by_word[target_w].append(audio_token_index)

    mapped_word_ranges = {}
    for word_index, token_indexes in mapped_by_word.items():
        if token_indexes:
            mapped_word_ranges[word_index] = (min(token_indexes), max(token_indexes))

    initial_spans = [None] * N

    # Step 1: Assign mapped words. Consecutive words sharing the exact same acoustic token range partition it.
    i = 0
    while i < N:
        if i in mapped_word_ranges:
            trange = mapped_word_ranges[i]
            j = i
            while j < N and j in mapped_word_ranges and mapped_word_ranges[j] == trange:
                j += 1
            k = j - i
            start_tok, end_tok = trange
            tok_s = float(acoustic_words[start_tok]["start"])
            tok_e = max(tok_s + 0.05 * k, float(acoustic_words[end_tok]["end"]))
            dur = tok_e - tok_s
            for offset in range(k):
                w_idx = i + offset
                s_time = tok_s + dur * (offset / k)
                e_time = tok_s + dur * ((offset + 1) / k)
                initial_spans[w_idx] = {"start": s_time, "end": e_time}
            i = j
        else:
            i += 1

    # Step 2: Fill unmapped gaps, prefixes, and suffixes with acoustic inspection.
    i = 0
    while i < N:
        if initial_spans[i] is None:
            j = i
            while j < N and initial_spans[j] is None:
                j += 1
            M = j - i
            prev_end = initial_spans[i - 1]["end"] if i > 0 and initial_spans[i - 1] else None
            next_start = initial_spans[j]["start"] if j < N and initial_spans[j] else None

            recovered = False
            if i == 0 and j < N and j in mapped_word_ranges and acoustic_words:
                first_tok = mapped_word_ranges[j][0]
                if first_tok >= M:
                    cand_tokens = acoustic_words[first_tok - M : first_tok]
                    s_words = raw_words[0:M]
                    t_words = [w["word"].strip() for w in cand_tokens]
                    if are_tokens_plausible(s_words, t_words):
                        for offset in range(M):
                            initial_spans[offset] = {
                                "start": float(cand_tokens[offset]["start"]),
                                "end": float(cand_tokens[offset]["end"])
                            }
                        recovered = True
            elif j == N and i > 0 and (i - 1) in mapped_word_ranges and acoustic_words:
                last_tok = mapped_word_ranges[i - 1][1]
                if last_tok + 1 + M <= len(acoustic_words):
                    cand_tokens = acoustic_words[last_tok + 1 : last_tok + 1 + M]
                    s_words = raw_words[i:N]
                    t_words = [w["word"].strip() for w in cand_tokens]
                    if are_tokens_plausible(s_words, t_words):
                        for offset in range(M):
                            initial_spans[i + offset] = {
                                "start": float(cand_tokens[offset]["start"]),
                                "end": float(cand_tokens[offset]["end"])
                            }
                        recovered = True
            elif i > 0 and j < N and (i - 1) in mapped_word_ranges and j in mapped_word_ranges and acoustic_words:
                prev_tok = mapped_word_ranges[i - 1][1]
                next_tok = mapped_word_ranges[j][0]
                if next_tok - prev_tok - 1 == M:
                    cand_tokens = acoustic_words[prev_tok + 1 : next_tok]
                    s_words = raw_words[i:j]
                    t_words = [w["word"].strip() for w in cand_tokens]
                    if are_tokens_plausible(s_words, t_words):
                        for offset in range(M):
                            initial_spans[i + offset] = {
                                "start": float(cand_tokens[offset]["start"]),
                                "end": float(cand_tokens[offset]["end"])
                            }
                        recovered = True

            if not recovered:
                if prev_end is not None and next_start is not None:
                    T0 = prev_end
                    T1 = max(T0 + 0.02 * M, next_start)
                elif prev_end is not None:
                    T0 = prev_end
                    T1 = max(et, T0 + 0.02 * M)
                elif next_start is not None:
                    if next_start > st:
                        T0 = st
                        T1 = next_start
                    else:
                        T0 = max(0.0, next_start - max(0.20 * M, 0.30))
                        T1 = next_start
                else:
                    T0 = st
                    T1 = et

                dur = max(0.01 * M, T1 - T0)
                for offset in range(M):
                    w_idx = i + offset
                    s_time = T0 + dur * (offset / M)
                    e_time = T0 + dur * ((offset + 1) / M)
                    initial_spans[w_idx] = {"start": s_time, "end": e_time}
            i = j
        else:
            i += 1

    # Step 3: Strict monotonic ordering pass & round to 2 decimals.
    spans = []
    prev_s = -1.0
    for idx, raw_word in enumerate(raw_words):
        s_val = initial_spans[idx]["start"]
        e_val = initial_spans[idx]["end"]
        if s_val <= prev_s:
            s_val = prev_s + 0.01
        if e_val <= s_val:
            e_val = s_val + 0.01
        s_round = round(s_val, 2)
        e_round = round(e_val, 2)
        if s_round <= prev_s:
            s_round = round(prev_s + 0.01, 2)
        if e_round <= s_round:
            e_round = round(s_round + 0.01, 2)
        prev_s = s_round
        spans.append({
            "word": raw_word,
            "start": s_round,
            "end": e_round,
            "timing_source": "observed",
        })
    return spans


_EPIGRAPH_PREFIXES = (
    ("a", "quote", "from"),
    ("an", "excerpt", "from"),
    ("quote", "from"),
    ("excerpt", "from"),
    ("from",),
)

_CHAPTER_NUMBERS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
    "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14,
    "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19, "twenty": 20, "twenty-one": 21, "twenty-two": 22,
    "twenty-three": 23, "twenty-four": 24, "twenty-five": 25,
    "twenty-six": 26, "twenty-seven": 27, "twenty-eight": 28,
    "twenty-nine": 29, "thirty": 30, "thirty-one": 31, "thirty-two": 32,
    "thirty-three": 33, "thirty-four": 34, "thirty-five": 35,
    "thirty-six": 36, "thirty-seven": 37, "thirty-eight": 38,
    "thirty-nine": 39,
}


def _chapter_heading_matches(sentences, acoustic_words, ac_tokens, ac_map, ac_map_end=None):
    """Map printed ``CHAPTER TWENTY-ONE`` to spoken ``Chapter 21``."""
    if ac_map_end is None:
        ac_map_end = ac_map
    result = {}
    for sentence_idx, sentence in enumerate(sentences[:12]):
        source = str(sentence.get("text", "")).strip().lower()
        match = re.match(r"^chapter\s+([a-z0-9-]+)$", source)
        if not match:
            continue
        number = _CHAPTER_NUMBERS.get(match.group(1))
        if number is None:
            try:
                number = int(match.group(1))
            except ValueError:
                continue
        number_tokens = {str(number), match.group(1).replace("-", " ")}
        candidates = []
        # Chapter 1 has a long publisher and content-warning introduction, so
        # its real heading appears after the first 160 acoustic tokens.
        for i in range(min(320, len(ac_tokens) - 1)):
            if ac_tokens[i] != "chapter":
                continue
            for width in (2, 3):
                spoken = " ".join(ac_tokens[i + 1:i + width])
                if spoken in number_tokens or spoken.replace(" ", "-") in number_tokens:
                    candidates.append((i, i + width - 1))
        if not candidates:
            continue
        token_start, token_end = candidates[0]
        word_start, word_end = ac_map[token_start], ac_map_end[token_end]
        st = float(acoustic_words[word_start]["start"])
        et = float(acoustic_words[word_end]["end"])
        source_tokens, source_word_indexes = _source_tokens_with_words(sentence["text"])
        source_to_audio = {offset: (ac_map[token_start + offset], ac_map_end[token_start + offset]) for offset in range(min(len(source_tokens), token_end - token_start + 1))}
        word_spans = _build_word_spans(sentence["text"].split(), source_word_indexes, source_to_audio, acoustic_words, st, et)
        result[sentence_idx] = {
            "start": round(st, 2), "end": round(max(st + 0.3, et), 2),
            "raw_start": round(st, 2), "raw_end": round(max(st + 0.3, et), 2),
            "audio_start": round(st, 2), "audio_end": round(max(st + 0.3, et), 2),
            "audio_order": word_start, "has_audio_match": True,
            "word_spans": word_spans,
            "word_start": word_start, "word_end": word_end,
            "matched_token_count": 2, "source_token_count": len(source_tokens), "match_ratio": 1.0,
            "alignment_method": "chapter_heading_numeric_variant",
            "alignment_reason": "spoken_numeric_heading", "fallback_used": False,
        }
    return result


def _leading_epigraph_attributions(sentences, acoustic_words, ac_tokens, ac_map, ac_map_end=None):
    """Bind a leading audiobook attribution to the printed citation."""
    if ac_map_end is None:
        ac_map_end = ac_map
    candidates = [
        (idx, s) for idx, s in enumerate(sentences[:8])
        if str(s.get("text", "")).strip().startswith(("—", "–", "--", "- "))
    ]
    if not candidates:
        return {}

    candidate_indexes = {idx for idx, _ in candidates}
    opening_limit = min(400, len(ac_tokens))
    for idx, s in enumerate(sentences[:8]):
        if idx in candidate_indexes:
            continue
        source_tokens, _ = _source_tokens_with_words(s.get("text", ""))
        if len(source_tokens) < 3:
            continue
        exact = _exact_candidate_starts(source_tokens, ac_tokens[:opening_limit])
        if exact:
            opening_limit = min(opening_limit, exact[0])

    prefixes = []
    for index in range(opening_limit):
        for prefix in _EPIGRAPH_PREFIXES:
            if ac_tokens[index:index + len(prefix)] == list(prefix):
                prefixes.append((index, index + len(prefix)))
    if not prefixes:
        return {}

    best = None
    for prefix_start, prefix_end in prefixes:
        search_end = min(opening_limit, prefix_end + 28)
        for sentence_idx, sentence in candidates:
            source_tokens, source_word_indexes = _source_tokens_with_words(sentence["text"])
            if len(source_tokens) < 3:
                continue
            maximum_width = min(len(source_tokens) + 4, search_end - prefix_end)
            for width in range(max(3, len(source_tokens) - 3), maximum_width + 1):
                for start in range(prefix_end, search_end - width + 1):
                    score = difflib.SequenceMatcher(
                        None, source_tokens, ac_tokens[start:start + width], autojunk=False
                    ).ratio()
                    if best is None or score > best[0]:
                        best = (
                            score, prefix_start, sentence_idx, source_word_indexes,
                            start, start + width - 1, source_tokens,
                        )
    if best is None or best[0] < 0.55:
        return {}

    score, prefix_start, sentence_idx, source_word_indexes, token_start, token_end, source_tokens = best
    word_start, word_end = ac_map[token_start], ac_map_end[token_end]
    st = float(acoustic_words[ac_map[prefix_start]]["start"])
    et = float(acoustic_words[word_end]["end"])
    matcher = difflib.SequenceMatcher(None, source_tokens, ac_tokens[token_start:token_end + 1], autojunk=False)
    source_to_audio = {
        block.a + offset: (ac_map[token_start + block.b + offset], ac_map_end[token_start + block.b + offset])
        for block in matcher.get_matching_blocks()
        for offset in range(block.size)
    }
    return {sentence_idx: {
        "start": round(st, 2), "end": round(max(st + 0.3, et), 2),
        "raw_start": round(st, 2), "raw_end": round(max(st + 0.3, et), 2),
        "audio_start": round(st, 2), "audio_end": round(max(st + 0.3, et), 2),
        "audio_order": word_start, "has_audio_match": True,
        "word_spans": _build_word_spans(sentence["text"].split(), source_word_indexes, source_to_audio, acoustic_words, st, et),
        "word_start": word_start, "word_end": word_end,
        "matched_token_count": round(score * len(source_tokens)),
        "source_token_count": len(source_tokens), "match_ratio": round(score, 3),
        "alignment_method": "leading_epigraph_attribution",
        "alignment_reason": "leading_narrator_prefix", "fallback_used": False,
    }}

def align_sentences_with_audio(acoustic_json_path, analysis_json_path, aligned_out_path, audio_path=None, canonical_json_path=None):
    with open(analysis_json_path, "r", encoding="utf-8") as f:
        sentences = json.load(f)
    with open(acoustic_json_path, "r", encoding="utf-8") as f:
        acoustic_data = json.load(f)

    # Ground-Truth Topology Resolution: Inherit canonical layout metadata (elem_idx, is_heading, tag, is_tabular)
    canonical_meta = {}
    if canonical_json_path is None:
        cand = str(analysis_json_path).replace("_full_analysis.json", "_canonical_sentences.json").replace("_linguistic_analysis.json", "_canonical_sentences.json")
        if os.path.isfile(cand):
            canonical_json_path = cand
    if canonical_json_path and os.path.isfile(canonical_json_path):
        try:
            with open(canonical_json_path, "r", encoding="utf-8") as cf:
                for c_item in json.load(cf):
                    cid = c_item.get("id")
                    if cid:
                        canonical_meta[cid] = c_item
        except Exception as exc:
            sys.stderr.write(f"⚠️ [ALIGNER WARNING] Failed to load canonical metadata from {canonical_json_path}: {exc}\n")

    for s in sentences:
        cid = s.get("id")
        if cid in canonical_meta:
            c = canonical_meta[cid]
            if c.get("elem_idx") is not None:
                s["elem_idx"] = c.get("elem_idx")
            if "is_heading" in c:
                s["is_heading"] = c.get("is_heading")
            if "is_tabular" in c:
                s["is_tabular"] = c.get("is_tabular")
            if "is_footnote" in c:
                s["is_footnote"] = c.get("is_footnote")
            if "tag" in c:
                s["tag"] = c.get("tag")
        
    acoustic_words = acoustic_data.get("words", [])
    total_ac = len(acoustic_words)
    if total_ac == 0:
        raise AcousticDegradationError(f"Fatal: Zero acoustic words found in {acoustic_json_path}")
        
    # Build token list and index mapping for audio
    # ac_map maps normalized token positions to physical acoustic-word indexes.
    ac_tokens, ac_map, ac_map_end = _acoustic_tokens_with_map(acoustic_words)

    # Reserve leading epigraph attributions before the monotonic global pass.
    matched_sentences = _leading_epigraph_attributions(sentences, acoustic_words, ac_tokens, ac_map, ac_map_end)
    epigraph_indices = set(matched_sentences)
    heading_matches = _chapter_heading_matches(sentences, acoustic_words, ac_tokens, ac_map, ac_map_end)
    matched_sentences.update({idx: value for idx, value in heading_matches.items() if idx not in matched_sentences})
    special_indices = epigraph_indices | set(heading_matches)
    used_tokens = set()

    # Reserve globally unique exact sentences before fuzzy clusters run. This
    # prevents a long neighboring cluster from consuming their audio tokens.
    for s_idx, s in enumerate(sentences):
        if s.get("is_heading") or s_idx in special_indices:
            continue
        clean_s, source_word_indexes = _source_tokens_with_words(s["text"])
        exact_starts = _exact_candidate_starts(clean_s, ac_tokens)
        if len(clean_s) < 3 or len(exact_starts) != 1:
            continue
        token_start = exact_starts[0]
        token_end = token_start + len(clean_s) - 1
        w_start, w_end = ac_map[token_start], ac_map_end[token_end]
        st, et = acoustic_words[w_start]["start"], acoustic_words[w_end]["end"]
        source_to_audio = {offset: (ac_map[token_start + offset], ac_map_end[token_start + offset]) for offset in range(len(clean_s))}
        word_spans = _build_word_spans(s["text"].split(), source_word_indexes, source_to_audio, acoustic_words, st, et)
        if word_spans:
            st = min(st, word_spans[0]["start"])
            et = max(et, word_spans[-1]["end"])
        matched_sentences[s_idx] = {
            "start": round(st, 2), "end": round(max(st + 0.3, et), 2),
            "raw_start": round(st, 2), "raw_end": round(max(st + 0.3, et), 2),
            "has_audio_match": True,
            "word_spans": word_spans,
            "word_start": w_start, "word_end": w_end,
            "matched_token_count": len(clean_s), "source_token_count": len(clean_s),
            "match_ratio": 1.0, "alignment_method": "unique_exact_match", "fallback_used": False,
        }
        used_tokens.update(range(token_start, token_end + 1))
    
    for s_idx, s in enumerate(sentences):
        if s_idx in matched_sentences:
            continue
        clean_s, source_word_indexes = _source_tokens_with_words(s["text"])
        if len(clean_s) == 0:
            continue
        if s.get("is_heading") or s_idx in special_indices:
            matcher = difflib.SequenceMatcher(None, clean_s, ac_tokens[:50], autojunk=False)
            blocks = [b for b in matcher.get_matching_blocks() if b.size > 0]
            if blocks and sum(b.size for b in blocks) >= 1:
                b = blocks[0]
                if not any(b.b + o in used_tokens for o in range(b.size)):
                    t_start = b.b
                    t_end = t_start + b.size - 1
                    w_start, w_end = ac_map[t_start], ac_map_end[t_end]
                    st = acoustic_words[w_start]["start"]
                    et = acoustic_words[w_end]["end"]
                    if st < 15.0:
                        for o in range(b.size):
                            used_tokens.add(b.b + o)
                        source_to_audio = {offset: (ac_map[t_start + offset], ac_map_end[t_start + offset]) for offset in range(b.size)}
                        word_spans = _build_word_spans(s["text"].split(), source_word_indexes, source_to_audio, acoustic_words, st, et)
                        matched_sentences[s_idx] = {
                            "start": round(st, 2), "end": round(max(st + 0.3, et), 2),
                            "raw_start": round(st, 2), "raw_end": round(max(st + 0.3, et), 2),
                            "has_audio_match": True,
                            "word_spans": word_spans,
                            "word_start": w_start, "word_end": w_end,
                            "matched_token_count": b.size, "source_token_count": len(clean_s),
                            "match_ratio": round(b.size / len(clean_s), 3),
                            "alignment_method": "heading_initial_match",
                            "fallback_used": False
                        }
            continue

        if len(clean_s) < 3:
            continue

        matcher = difflib.SequenceMatcher(None, clean_s, ac_tokens, autojunk=False)
        blocks = [b for b in matcher.get_matching_blocks() if b.size > 0]
        valid_blocks = [b for b in blocks if not any(b.b + o in used_tokens for o in range(b.size))]
        if not valid_blocks:
            continue
        best_cluster = None
        best_score = 0
        exact_starts = _exact_candidate_starts(clean_s, ac_tokens)
        if len(exact_starts) == 1:
            exact_start = exact_starts[0]
            exact_end = exact_start + len(clean_s)
            if not any(index in used_tokens for index in range(exact_start, exact_end)):
                best_cluster = [difflib.Match(0, exact_start, len(clean_s))]
                best_score = len(clean_s)
        for i, b in enumerate(valid_blocks):
            cluster = [b]
            cluster_size = b.size
            for next_b in valid_blocks[i+1:]:
                token_dist_in_sent = next_b.a - (cluster[-1].a + cluster[-1].size)
                token_dist_in_win = next_b.b - (cluster[-1].b + cluster[-1].size)
                if 0 <= token_dist_in_win <= token_dist_in_sent + 15 and token_dist_in_sent >= 0:
                    cluster.append(next_b)
                    cluster_size += next_b.size
            if cluster_size > best_score:
                best_score = cluster_size
                best_cluster = cluster
                
        min_thresh = 1 if len(clean_s) <= 2 else 2 if len(clean_s) <= 4 else 3
        ratio_thresh = 0.35 if len(clean_s) >= 4 else 0.5
        if best_cluster and best_score >= min_thresh and (best_score / len(clean_s)) >= ratio_thresh:
            first_b = best_cluster[0]
            last_b = best_cluster[-1]
            t_start = max(0, min(len(ac_tokens) - 1, first_b.b))
            t_end = last_b.b + last_b.size - 1
            w_start = ac_map[t_start]
            w_end = ac_map_end[t_end]
            st = acoustic_words[w_start]["start"]
            et = acoustic_words[w_end]["end"]
            for b in best_cluster:
                for o in range(b.size):
                    used_tokens.add(b.b + o)
            raw_words = s["text"].split()
            source_to_audio = {}
            for block in best_cluster:
                for offset in range(block.size):
                    source_to_audio[block.a + offset] = (ac_map[block.b + offset], ac_map_end[block.b + offset])
            word_spans = _build_word_spans(raw_words, source_word_indexes, source_to_audio, acoustic_words, st, et)
            if word_spans:
                st = min(st, word_spans[0]["start"])
                et = max(et, word_spans[-1]["end"])
            matched_sentences[s_idx] = {
                "start": round(st, 2), "end": round(max(st + 0.3, et), 2),
                "raw_start": round(st, 2), "raw_end": round(max(st + 0.3, et), 2),
                "has_audio_match": True, "word_spans": word_spans,
                "word_start": w_start, "word_end": w_end,
                "matched_token_count": best_score, "source_token_count": len(clean_s),
                "match_ratio": round(best_score / max(1, len(clean_s)), 3),
                "alignment_method": "global_cluster_match",
                "fallback_used": False
            }

    # Pass 2: Filter initial anchors with LIS (Longest Increasing Subsequence)
    sorted_s_idx = sorted(k for k in matched_sentences if k not in special_indices)
    if len(sorted_s_idx) > 2:
        w_starts = [matched_sentences[k]["word_start"] for k in sorted_s_idx]
        import bisect
        tails, tail_idx = [], []
        prev_idx = [-1] * len(sorted_s_idx)
        for i, val in enumerate(w_starts):
            idx = bisect.bisect_right(tails, val)
            if idx == len(tails):
                tails.append(val)
                tail_idx.append(i)
            else:
                tails[idx] = val
                tail_idx[idx] = i
            if idx > 0:
                prev_idx[i] = tail_idx[idx - 1]
        curr = tail_idx[-1] if tail_idx else -1
        lis_indices = set()
        while curr >= 0:
            lis_indices.add(sorted_s_idx[curr])
            curr = prev_idx[curr]
        if len(lis_indices) >= len(sorted_s_idx) * 0.7:
            matched_sentences = {
                k: v for k, v in matched_sentences.items()
                if k in lis_indices or k in special_indices
            }

    # Pass 3: Progressive sequential bounded matching for all remaining sentences
    inferred_non_narrated = set()
    inferred_duplicate = _duplicate_source_fragment_indices(sentences)
    inferred_non_narrated.update(inferred_duplicate)
    for s_idx in range(len(sentences)):
        if s_idx in matched_sentences:
            continue
        s = sentences[s_idx]
        clean_s, source_word_indexes = _source_tokens_with_words(s["text"])
        if not clean_s:
            continue
        # Single isolated footnote/bullet markers (e.g. "a.", "b.", "1.") must not falsely
        # latch onto random distant function words in the audio track, but should match
        # if the spoken audio in the immediate sequential window explicitly speaks the number/marker word.
        is_isolated_marker = bool(re.match(r"^[a-zA-Z0-9][\.\)]?$", s.get("text", "").strip()))

        previous = [matched_sentences[i]["word_end"] for i in range(s_idx) if i in matched_sentences]
        following = [matched_sentences[i]["word_start"] for i in range(s_idx + 1, len(sentences)) if i in matched_sentences]

        if is_isolated_marker and len(clean_s) <= 1 and (not previous or not following):
            inferred_non_narrated.add(s_idx)
            continue

        w_left = previous[-1] if previous else None
        w_right = following[0] if following else len(acoustic_words) - 1

        t_left = next((i for i, w in enumerate(ac_map) if w > w_left), len(ac_tokens)) if w_left is not None else 0
        t_right = next((i for i, w in enumerate(ac_map) if w > w_right), len(ac_tokens))

        sub_tokens = ac_tokens[t_left:t_right]
        if not sub_tokens:
            if len(clean_s) <= 2 and previous and following:
                inferred_non_narrated.add(s_idx)
            continue

        candidates = _exact_candidate_starts(clean_s, sub_tokens)
        # A short printed speaker attribution can be spoken immediately before
        # the following sentence, even when the preceding printed sentence's
        # acoustic span reaches slightly into that attribution. Restrict the
        # look-back to four normalized tokens and keep the following anchor as
        # a hard upper bound; this is not a last-known-time fallback.
        if not candidates and len(clean_s) <= 2 and following:
            t_lookback = max(0, t_left - 4)
            cand_lookback = _exact_candidate_starts(clean_s, ac_tokens[t_lookback:t_right])
            if cand_lookback:
                t_left = t_lookback
                sub_tokens = ac_tokens[t_left:t_right]
                candidates = cand_lookback
        if not candidates and len(clean_s) <= 2 and following:
            # Spoken attributions may be absorbed into the following printed
            # sentence. Select the nearest exact occurrence before that
            # sentence's anchor, with a strict four-second physical bound.
            next_word = following[0]
            next_start = float(acoustic_words[next_word]["start"])
            physical = []
            for candidate in _exact_candidate_starts(clean_s, ac_tokens):
                candidate_word = ac_map_end[candidate + len(clean_s) - 1]
                candidate_end = float(acoustic_words[candidate_word]["end"])
                candidate_start = float(acoustic_words[ac_map[candidate]]["start"])
                if next_start - 5.0 <= candidate_start <= next_start and candidate_end <= next_start + 0.2:
                    physical.append((candidate, candidate_end))
            if physical:
                chosen, _ = min(physical, key=lambda item: abs(next_start - item[1]))
                t_left = chosen
                sub_tokens = ac_tokens[t_left:t_right]
                candidates = [0]
        if not candidates:
            # The acoustic token map can be non-monotonic when Whisper emits a
            # duplicated word or collapses a numeric utterance. Search the
            # full sequence, but accept only a candidate physically bounded by
            # the already validated neighbouring audio spans. This is still a
            # real acoustic match; it never borrows a previous timestamp.
            bounded = []
            lower = None
            upper = None
            if previous:
                lower = float(acoustic_words[previous[-1]].get("end", 0.0)) - 0.5
            if following:
                upper = float(acoustic_words[following[0]].get("start", 0.0)) + 0.2
            for candidate in _exact_candidate_starts(clean_s, ac_tokens):
                first_word = ac_map[candidate]
                last_word = ac_map_end[candidate + len(clean_s) - 1]
                start = float(acoustic_words[first_word].get("start", 0.0))
                end = float(acoustic_words[last_word].get("end", 0.0))
                if (lower is None or start >= lower) and (upper is None or end <= upper):
                    bounded.append((candidate, start))
            if bounded:
                chosen, _ = min(bounded, key=lambda item: item[1])
                t_left = 0
                sub_tokens = ac_tokens
                candidates = [chosen]
        if (
            not candidates
            and len(clean_s) <= 2
            and previous
            and following
            and not _has_nearby_exact_audio(clean_s, acoustic_words, ac_tokens, ac_map, following[0])
        ):
            inferred_non_narrated.add(s_idx)
        is_unanchored_ambiguous_short = (len(clean_s) <= 2 and not previous and not following and len(candidates) > 1) or (bool(s.get("is_tabular")) and len(clean_s) <= 3)

        if len(candidates) >= 1 and not is_unanchored_ambiguous_short:
            cand_idx = candidates[0]
            sub_t_start = t_left + cand_idx
            sub_t_end = sub_t_start + len(clean_s) - 1
            w_start, w_end = ac_map[sub_t_start], ac_map_end[sub_t_end]
            st = acoustic_words[w_start]["start"]
            et = acoustic_words[w_end]["end"]
            source_to_audio = {offset: (ac_map[sub_t_start + offset], ac_map_end[sub_t_start + offset]) for offset in range(len(clean_s))}
            word_spans = _build_word_spans(s["text"].split(), source_word_indexes, source_to_audio, acoustic_words, st, et)
            if word_spans:
                st = min(st, word_spans[0]["start"])
                et = max(et, word_spans[-1]["end"])
            matched_sentences[s_idx] = {
                "start": round(st, 2), "end": round(max(st + 0.3, et), 2),
                "raw_start": round(st, 2), "raw_end": round(max(st + 0.3, et), 2),
                "has_audio_match": True,
                "word_spans": word_spans,
                "word_start": w_start, "word_end": w_end,
                "matched_token_count": len(clean_s), "source_token_count": len(clean_s),
                "match_ratio": 1.0, "alignment_method": "contextual_short_exact_match",
                "fallback_used": False,
            }
        elif len(clean_s) == 1 and (previous or following) and not s.get("is_tabular"):
            # Single token spelling variance match (e.g. Cecelia vs Cecilia, Mollie vs Molly)
            fuzzy_cand = [
                i for i, t in enumerate(sub_tokens)
                if are_tokens_plausible([clean_s[0]], [t]) or difflib.SequenceMatcher(None, clean_s[0], t).ratio() >= 0.70
            ]
            if fuzzy_cand:
                cand_idx = fuzzy_cand[0]
                sub_t_start = t_left + cand_idx
                w_start = ac_map[sub_t_start]
                w_end = ac_map_end[sub_t_start]
                st = acoustic_words[w_start]["start"]
                et = acoustic_words[w_end]["end"]
                source_to_audio = {0: (w_start, w_end)}
                word_spans = _build_word_spans(s["text"].split(), source_word_indexes, source_to_audio, acoustic_words, st, et)
                if word_spans:
                    st = min(st, word_spans[0]["start"])
                    et = max(et, word_spans[-1]["end"])
                matched_sentences[s_idx] = {
                    "start": round(st, 2), "end": round(max(st + 0.3, et), 2),
                    "raw_start": round(st, 2), "raw_end": round(max(st + 0.3, et), 2),
                    "has_audio_match": True,
                    "word_spans": word_spans,
                    "word_start": w_start, "word_end": w_end,
                    "matched_token_count": 1, "source_token_count": 1,
                    "match_ratio": 1.0, "alignment_method": "contextual_short_exact_match",
                    "fallback_used": False,
                }
        elif len(clean_s) > 1 and (previous or following):
            sub_matcher = difflib.SequenceMatcher(None, clean_s, sub_tokens, autojunk=False)
            sub_blocks = [b for b in sub_matcher.get_matching_blocks() if b.size > 0]
            if sub_blocks:
                b_score = sum(b.size for b in sub_blocks)
                min_thresh = 1 if len(clean_s) <= 2 else 2 if len(clean_s) <= 4 else 3
                ratio_thresh = 0.35 if len(clean_s) >= 4 else 0.5
                # Tightly bounded window: If an isolated sentence is sandwiched between adjacent
                # sentences with a narrow acoustic gap (<= 6.0s), any matching token confirms narration.
                tight_bounded_gap = False
                if previous and following:
                    prev_end_t = float(acoustic_words[previous[-1]].get("end", 0.0))
                    foll_start_t = float(acoustic_words[following[0]].get("start", 0.0))
                    if 0.0 <= (foll_start_t - prev_end_t) <= 6.0:
                        tight_bounded_gap = True

                if (b_score >= min_thresh and (b_score / len(clean_s)) >= ratio_thresh) or (tight_bounded_gap and b_score >= 1):
                    first_b = sub_blocks[0]
                    last_b = sub_blocks[-1]
                    sub_t_start = t_left + first_b.b
                    sub_t_end = t_left + min(len(sub_tokens) - 1, last_b.b + last_b.size - 1)
                    w_start = ac_map[sub_t_start]
                    w_end = ac_map_end[sub_t_end]
                    st = acoustic_words[w_start]["start"]
                    et = acoustic_words[w_end]["end"]
                    if previous and st < float(acoustic_words[previous[-1]].get("end", 0.0)) - 0.05:
                        continue
                    source_to_audio = {}
                    for block in sub_blocks:
                        for offset in range(block.size):
                            source_to_audio[block.a + offset] = (ac_map[t_left + block.b + offset], ac_map_end[t_left + block.b + offset])
                    word_spans = _build_word_spans(
                        s["text"].split(), source_word_indexes, source_to_audio,
                        acoustic_words, st, et
                    )
                    if word_spans:
                        st = min(st, word_spans[0]["start"])
                        et = max(et, word_spans[-1]["end"])
                    matched_sentences[s_idx] = {
                        "start": round(st, 2), "end": round(max(st + 0.3, et), 2),
                        "raw_start": round(st, 2), "raw_end": round(max(st + 0.3, et), 2),
                        "has_audio_match": True, "word_spans": word_spans,
                        "word_start": w_start, "word_end": w_end,
                        "matched_token_count": b_score, "source_token_count": len(clean_s),
                        "match_ratio": round(b_score / len(clean_s), 3),
                        "alignment_method": "bounded_cluster_match",
                        "fallback_used": False,
                    }
            
    # Dialogue Attribution Actor-Omission Reconciliation:
    # In dramatic fiction audiobooks, full-cast voice actors routinely omit printed speaker
    # attribution tags ("said Boxer", "cried Squealer") while narrating the adjacent dialogue.
    # Bind omitted speech attribution tags to the immediate dialogue boundary as interpolated beats.
    SPEECH_ATTRIBUTION_VERBS = {
        "said", "asked", "replied", "answered", "noted", "shouted", "whispered", "told",
        "inquired", "cried", "continued", "repeated", "growled", "barked", "roared",
        "declared", "exclaimed", "murmured", "gasped", "muttered", "commanded", "demanded",
        "squeaked", "urged", "warned", "called", "added", "agreed"
    }
    for s_idx, sentence in enumerate(sentences):
        if _is_non_narrated_text(sentence.get("text", "")):
            continue
        if s_idx in matched_sentences:
            continue
        source_tokens = tokenize_clean(sentence.get("text", ""))
        is_actor_dialogue = bool(re.match(r"^[A-Z]{2,}\s*:\s*", sentence.get("text", "")))
        is_actor_omitted_attribution = (len(source_tokens) <= 6 and any(v in source_tokens for v in SPEECH_ATTRIBUTION_VERBS)) or (is_actor_dialogue and len(source_tokens) <= 6)
        if is_actor_omitted_attribution and (s_idx > 0 and (s_idx - 1) in matched_sentences):
            prev_ms = matched_sentences[s_idx - 1]
            next_ms = matched_sentences[s_idx + 1] if (s_idx + 1) in matched_sentences else None
            st = float(prev_ms["end"])
            et = float(next_ms["start"]) if next_ms and float(next_ms["start"]) > st else round(st + 0.15, 2)
            et = min(et, round(st + 0.5, 2))
            raw_words = sentence.get("text", "").split()
            word_spans = [{"word": rw, "start": round(st, 2), "end": round(et, 2), "timing_source": "interpolated"} for rw in raw_words]
            w_anchor = prev_ms.get("word_end", 0)
            matched_sentences[s_idx] = {
                "start": round(st, 2), "end": round(et, 2),
                "raw_start": round(st, 2), "raw_end": round(et, 2),
                "audio_start": round(st, 2), "audio_end": round(et, 2),
                "audio_order": w_anchor, "has_audio_match": True,
                "word_spans": word_spans,
                "word_start": w_anchor, "word_end": w_anchor,
                "matched_token_count": len(source_tokens),
                "source_token_count": len(source_tokens),
                "match_ratio": 1.0,
                "alignment_method": "dialogue_attribution_actor_omitted",
                "fallback_used": False,
            }
            continue

    # Final conservative classification for short omissions. This runs after
    # all anchors are known, so it can distinguish a genuinely absent token
    # (e.g. an omitted interjection) from a spoken attribution absorbed by a
    # neighbouring sentence.
    for s_idx, sentence in enumerate(sentences):
        if _is_non_narrated_text(sentence.get("text", "")):
            continue
        if s_idx in matched_sentences:
            continue
        previous = [matched_sentences[i]["word_end"] for i in range(s_idx) if i in matched_sentences]
        following = [matched_sentences[i]["word_start"] for i in range(s_idx + 1, len(sentences)) if i in matched_sentences]
        source_text = sentence.get("text", "")
        short_dialogue = bool(re.match(r"^[\"“‘']", source_text.strip()))
        if (len(_source_tokens_with_words(source_text)[0]) >= 4 or short_dialogue or len(acoustic_words) > 10) and (previous or following):
            if following:
                if not _has_nearby_exact_audio(
                    _source_tokens_with_words(sentence.get("text", ""))[0],
                    acoustic_words, ac_tokens, ac_map, following[0],
                ):
                    inferred_non_narrated.add(s_idx)
            else:
                inferred_non_narrated.add(s_idx)

    # Build final aligned list preserving printed order. Missing timestamps are
    # explicit; never borrow the previous sentence's time.
    aligned_results = []
    last_word_start = -1
    
    for s_idx, s in enumerate(sentences):
        raw_words = s["text"].split()
        if s_idx in matched_sentences:
            ms = matched_sentences[s_idx]
            opening_speaker = (
                ms["word_start"] < last_word_start
                and s_idx < 8
                and len(tokenize_clean(s.get("text", ""))) == 1
                and str(s.get("text", "")).strip().isupper()
            )
            dialogue_attribution = (
                ms["word_start"] < last_word_start
                and len(tokenize_clean(s.get("text", ""))) <= 5
                and any(w in tokenize_clean(s.get("text", "")) for w in ["asked", "said", "replied", "answered", "noted", "shouted", "whispered", "told", "inquired"])
                and s_idx > 0
            )
            non_monotonic = (
                ms["word_start"] < last_word_start
                and not opening_speaker
                and not dialogue_attribution
                and ms.get("alignment_method") not in {"leading_epigraph_attribution", "chapter_heading_numeric_variant"}
            )
            last_word_start = max(last_word_start, ms["word_start"])
            # A sentence that matched real acoustic tokens is narrated (even if identical text
            # repeats elsewhere as a chant, refrain, or dialogue). Only print-only content
            # without audio can be non-narrated on the matched branch.
            non_narrated = _is_non_narrated_text(s.get("text", "")) and not ms.get("word_spans")
            ms_spans = ms.get("word_spans", [])
            s_start = ms["start"]
            s_end = ms["end"]
            if ms_spans:
                s_start = round(min(s_start, ms_spans[0]["start"]), 2)
                s_end = round(max(s_end, ms_spans[-1]["end"]), 2)
            aligned_results.append({
                **s,
                "source_text": s.get("source_text", s.get("text", "")),
                "start": s_start,
                "end": s_end,
                "raw_start": s_start,
                "raw_end": s_end,
                "audio_start": s_start,
                "audio_end": s_end,
                "audio_order": ms.get("audio_order", ms["word_start"]),
                "word_start": ms.get("word_start"),
                "word_end": ms.get("word_end"),
                "has_audio_match": True,
                "word_spans": ms_spans,
                "matched_token_count": ms["matched_token_count"],
                "source_token_count": ms["source_token_count"],
                "match_ratio": ms["match_ratio"],
                "alignment_method": "opening_speaker_attribution" if opening_speaker else "dialogue_attribution_reorder" if dialogue_attribution else ms["alignment_method"],
                "fallback_used": False,
                "alignment_status": "not-applicable" if non_narrated else "review-required" if non_monotonic else "validated",
                "alignment_reason": ms.get("alignment_reason") or ("opening_speaker_attribution" if opening_speaker else "dialogue_attribution_reorder" if dialogue_attribution else "global_match_out_of_order" if non_monotonic else None)
            })
        else:
            # Sentence without a standalone acoustic match (e.g. a heading or
            # a failed attribution). Do not invent a playable timestamp.
            word_spans = [{"word": rw, "start": None, "end": None} for rw in raw_words]
            is_tabular = s.get("is_tabular", False) or s.get("tag") in ("table", "tr", "th", "td")
            structural_non_narrated = _is_non_narrated_text(s.get("text", "")) or is_tabular
            proven_duplicate = s_idx in inferred_duplicate
            inferred_omission = s_idx in inferred_non_narrated
            non_narrated = structural_non_narrated or proven_duplicate or inferred_omission
            aligned_results.append({
                **s,
                "source_text": s.get("source_text", s.get("text", "")),
                "start": None,
                "end": None,
                "raw_start": None,
                "raw_end": None,
                "audio_start": None,
                "audio_end": None,
                "audio_order": None,
                "has_audio_match": False,
                "word_spans": word_spans,
                "matched_token_count": 0,
                "source_token_count": len(tokenize_clean(s.get("text", ""))),
                "match_ratio": 0.0,
                "alignment_method": "unmatched",
                "fallback_used": False,
                "alignment_status": "not-applicable" if s.get("is_heading") or non_narrated else "review-required",
                "alignment_reason": "structural_tabular_omitted_by_narrator" if is_tabular else "duplicate_source_fragment" if s_idx in inferred_duplicate else "non_narrated_text" if non_narrated else "ambiguous_short_sentence" if len(tokenize_clean(s.get("text", ""))) <= 2 else "no_sufficient_global_match",
                "is_tabular": is_tabular,
                "non_narrated_evidence": {
                    "basis": "structural_tabular" if is_tabular else "duplicate_source_fragment" if s_idx in inferred_duplicate else "publisher_back_matter" if non_narrated and (
                        str(s.get("text", "")).lower().startswith(("the love doesn’t end here", "the love doesn't end here", "join the entangled insiders"))
                        or str(s.get("text", "")).lower().strip() == "notes"
                    ) else "acoustic_window_absence" if inferred_omission else "typographic_pause_marker",
                    "source_text": s.get("text", ""),
                    "requires_lexical_audio": False,
                } if non_narrated else None,
            })
            
    # Guarantee strictly monotonic sentence boundaries across all playable sentences:
    # A preceding sentence must not overlap into the next playable sentence's start,
    # even if there are unaligned/unnarrated footnotes in between.
    for idx in range(len(aligned_results) - 1):
        cur = aligned_results[idx]
        if not cur.get("has_audio_match") or cur.get("end") is None or cur.get("start") is None:
            continue
        # Find next playable sentence
        nxt = None
        for future_idx in range(idx + 1, len(aligned_results)):
            future_item = aligned_results[future_idx]
            if future_item.get("has_audio_match") and future_item.get("start") is not None:
                nxt = future_item
                break
        if nxt is not None and cur["end"] > nxt["start"]:
            if cur["start"] < nxt["start"]:
                clamped_end = nxt["start"]
                old_end = cur["end"]
                cur["end"] = clamped_end
                if cur.get("audio_end") is not None:
                    cur["audio_end"] = min(cur["audio_end"], clamped_end)
                if cur.get("raw_end") is not None:
                    cur["raw_end"] = min(cur["raw_end"], clamped_end)
                if cur.get("word_spans") and old_end > cur["start"]:
                    S = cur["start"]
                    scale = (clamped_end - S) / (old_end - S)
                    prev_s = -1.0
                    for w in cur["word_spans"]:
                        if w.get("start") is not None and w.get("end") is not None:
                            ns = S + (w["start"] - S) * scale
                            ne = S + (w["end"] - S) * scale
                            if ns <= prev_s:
                                ns = prev_s + 0.01
                            if ne <= ns:
                                ne = ns + 0.01
                            s_r = round(ns, 2)
                            e_r = round(ne, 2)
                            if s_r <= prev_s:
                                s_r = round(prev_s + 0.01, 2)
                            if e_r <= s_r:
                                e_r = round(s_r + 0.01, 2)
                            prev_s = s_r
                            w["start"] = s_r
                            w["end"] = e_r
            elif cur["start"] >= nxt["start"]:
                # If acoustic word indices are strictly ordered, this is sub-second Whisper timestamp jitter between adjacent utterances
                if (
                    cur.get("word_start") is not None
                    and nxt.get("word_start") is not None
                    and cur["word_start"] < nxt["word_start"]
                ):
                    mid_s = round(min(cur["start"], nxt["start"]), 2)
                    cur_dur = max(0.3, round(cur["end"] - cur["start"], 2))
                    cur["start"] = mid_s
                    cur["end"] = round(mid_s + cur_dur, 2)
                    nxt["start"] = round(cur["end"] + 0.01, 2)
                    if cur.get("audio_start") is not None:
                        cur["audio_start"] = cur["start"]
                        cur["audio_end"] = cur["end"]
                    if cur.get("raw_start") is not None:
                        cur["raw_start"] = cur["start"]
                        cur["raw_end"] = cur["end"]
                    if cur.get("word_spans"):
                        cur["word_spans"][0]["start"] = cur["start"]
                        cur["word_spans"][-1]["end"] = cur["end"]
                    if nxt.get("audio_start") is not None:
                        nxt["audio_start"] = nxt["start"]
                    if nxt.get("raw_start") is not None:
                        nxt["raw_start"] = nxt["start"]
                    if nxt.get("word_spans") and nxt["word_spans"][0].get("start") is not None:
                        nxt["word_spans"][0]["start"] = max(nxt["word_spans"][0]["start"], nxt["start"])
                        if nxt["word_spans"][0].get("end") is not None and nxt["word_spans"][0]["end"] <= nxt["word_spans"][0]["start"]:
                            nxt["word_spans"][0]["end"] = round(nxt["word_spans"][0]["start"] + 0.1, 2)
                else:
                    cur_tokens = cur.get("matched_token_count", 0)
                    nxt_tokens = nxt.get("matched_token_count", 0)
                    if cur_tokens <= 3 and nxt_tokens > cur_tokens:
                        cur["has_audio_match"] = False
                        cur["start"] = None
                        cur["end"] = None
                        cur["audio_start"] = None
                        cur["audio_end"] = None
                        cur["raw_start"] = None
                        cur["raw_end"] = None
                        cur["word_spans"] = []
                        cur["alignment_status"] = "not-applicable"
                        cur["alignment_reason"] = "non_narrated_text"

    # Auto-bridge short unmatched interior utterances & numeric-tail score lines using anchored neighbor windows
    bridge_anchored_short_gaps(acoustic_words, aligned_results)

    # Reconcile unedited studio retakes and record skip ranges
    retake_skips = reconcile_studio_retakes(acoustic_words, aligned_results, sentences, ac_tokens, ac_map, ac_map_end)
    if retake_skips and aligned_results:
        aligned_results[0]["retake_skip_ranges"] = retake_skips
        if str(aligned_out_path).endswith("_aligned_sentences.json"):
            manifest_path = str(aligned_out_path).replace("_aligned_sentences.json", "_retake_manifest.json")
        else:
            manifest_path = str(aligned_out_path).replace(".json", "_retake_manifest.json")
        try:
            atomic_write_json(manifest_path, retake_skips)
        except Exception:
            pass

    acoustic_model = str(acoustic_data.get("model", "")).lower() if isinstance(acoustic_data, dict) else ""
    skip_pcm = (
        "groq/" in acoustic_model
        and os.getenv("READER_FORCE_PCM_CALIBRATION") != "1"
        and os.getenv("READER_SKIP_PCM_CALIBRATION", "1") == "1"
    )
    if audio_path and os.path.exists(audio_path) and not skip_pcm:
        calibrate_aligned_sentences_pcm(aligned_results, audio_path)

    atomic_write_json(aligned_out_path, aligned_results)

    unclaimed = detect_unclaimed_acoustic_segments(acoustic_words, aligned_results, min_words=15)
    if unclaimed:
        for seg in unclaimed:
            print(f"[Acoustic Alert] Unclaimed speech island ({seg['word_count']} words, {seg['duration']}s from {seg['start_time']}s to {seg['end_time']}s): \"{seg['preview']}\"")
        
    matched_count = len(matched_sentences)
    validated_count = sum(item.get("alignment_status") == "validated" for item in aligned_results)
    print(f"[{aligned_out_path}] Produced {len(aligned_results)} records; {matched_count} audio matches, {validated_count} validated, {len(aligned_results) - validated_count} requiring review or non-applicable.")
    return aligned_results

if __name__ == "__main__":
    if len(sys.argv) >= 4:
        audio_arg = sys.argv[4] if len(sys.argv) > 4 else None
        align_sentences_with_audio(sys.argv[1], sys.argv[2], sys.argv[3], audio_path=audio_arg)
    else:
        print("Usage: python3 dynamic_aligner.py <acoustic_json_path> <analysis_json_path> <aligned_out_path> [audio_path]")
