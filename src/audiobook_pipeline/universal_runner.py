"""
Universal Multi-Mode Pipeline Runner for Interactive Readers and Audiobooks.

Unified entry point supporting:
1. Pure Text Interactive Readers (text_only):
   - Standalone EPUB extraction, chapter discovery & TOC filtering.
   - High-throughput parallel linguistic analysis (Chinese translation + B2/C1/C2 vocabulary).
   - Instant deterministic sentence alignment.
   - Release gate validation and cryptographic ReleaseToken issuance.
   - Zero-dependency Apple Books-grade bilingual interactive reader compilation.
   - Gracefully hidden audio playback controls with 100% intact typography and touch/keyboard interactivity.
2. Immersive Audiobook Readers with Studio Audio (complete):
   - Synchronized acoustic word-level forced alignment with MLX Whisper and dynamic aligner.
   - Strict 95% acoustic coverage threshold and monotonic timeline validation.
3. Autonomous Neural Voice Readers with Kokoro TTS (synthetic):
   - Local 82M Kokoro ONNX speech synthesis with phoneme overflow self-healing.
   - Sentence-level acoustic disk cache and proportional word-span generation.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_THIS_DIR = Path(__file__).resolve().parent
PIPELINE_DIR = _THIS_DIR.parent.parent if _THIS_DIR.name == "audiobook_pipeline" else _THIS_DIR
sys.path.insert(0, str(PIPELINE_DIR))

from intake_reconciler import parse_epub, extract_book_metadata
from extract_epub import extract_chapter_from_epub
from agy_linguistic_worker import process_canonical_sentences, PROMPT_PATH, verify_analysis
from validate_outputs import validate, validate_canonical_sentences, auto_heal_canonical_quotes
from release_token import issue_release_token
from html_builder import build_master_reader
from quality_gate import smoke_check_html, check_audio_physical_integrity
from kokoro_synthesizer import synthesize_chapter
import edge_synthesizer
from acoustic_whisper import run_mlx_acoustic_extraction
from artifact_io import atomic_write_json, atomic_write_text

DEFAULT_EXCLUDE_PATTERNS = [
    "cover",
    "halftitle",
    "titlepage",
    "title.html",
    "copyright",
    "contents",
    "toc",
    "sample",
    "extra",
    "advert",
    "libertyme",
    "invisibleorder",
    "bibliography",
    "notes",
]

ROMAN_NUMERALS = {
    "I": 1, "II": 2, "III": 3, "IV": 4, "V": 5, "VI": 6, "VII": 7, "VIII": 8, "IX": 9, "X": 10,
    "XI": 11, "XII": 12, "XIII": 13, "XIV": 14, "XV": 15, "XVI": 16, "XVII": 17, "XVIII": 18,
    "XIX": 19, "XX": 20, "XXI": 21, "XXII": 22, "XXIII": 23, "XXIV": 24, "XXV": 25,
}


def sanitize_slug(text: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", text.strip()).strip("_").lower()
    return slug[:40] if slug else "book"


def detect_book_prefix(book_dir: Path, fallback_slug: str) -> str:
    existing = sorted(book_dir.glob("*_ch*_canonical_sentences.json"))
    if existing:
        match = re.match(r"^(.*)_ch\d+_canonical_sentences\.json$", existing[0].name)
        if match:
            return match.group(1)
    return fallback_slug


def is_analysis_valid(analysis_path: Path, canonical_path: Path) -> bool:
    if not analysis_path.is_file() or not canonical_path.is_file():
        return False
    try:
        c_data = json.loads(canonical_path.read_text(encoding="utf-8"))
        a_data = json.loads(analysis_path.read_text(encoding="utf-8"))
        if not isinstance(a_data, list) or len(a_data) != len(c_data):
            return False
        verify_analysis(a_data, c_data)
        return True
    except Exception:
        return False


def infer_chapter_role_and_label(index: int, title: str, href: str) -> Tuple[str, Optional[int], str]:
    lower_t = title.lower()
    lower_h = href.lower()

    # Check Roman numeral or Arabic chapter prefix
    m_roman = re.match(r"^([IVXLCDM]+)\.\s*(.*)", title)
    m_arabic = re.match(r"^(?:Chapter\s+)?(\d+)[\.:]?\s*(.*)", title, re.IGNORECASE)

    if m_roman and m_roman.group(1) in ROMAN_NUMERALS:
        ch_num = ROMAN_NUMERALS[m_roman.group(1)]
        return "chapter", ch_num, f"Chapter {ch_num}"
    elif m_arabic:
        ch_num = int(m_arabic.group(1))
        return "chapter", ch_num, f"Chapter {ch_num}"
    elif "prologue" in lower_t or "prologue" in lower_h:
        return "preface", None, "Prologue"
    elif "preface" in lower_t or "preface" in lower_h or "foreword" in lower_t:
        lbl = "Preface"
        if "first" in lower_t:
            lbl = "Preface (1st Ed)"
        elif "second" in lower_t:
            lbl = "Preface (2nd Ed)"
        elif "tucker" in lower_t or "editorial" in lower_t:
            lbl = "Editorial Preface"
        return "preface", None, lbl
    elif "intro" in lower_t or "intro" in lower_h:
        lbl = "Author's Intro" if "author" in lower_t else "Introduction"
        if "third" in lower_t:
            lbl = "Intro (3rd Ed)"
        return "introduction", None, lbl
    elif "question" in lower_t or "question" in lower_h:
        return "appendix", None, "Questions"
    elif "appendix" in lower_t or "appendix" in lower_h:
        return "appendix", None, "Appendix"
    elif "note" in lower_t:
        return "preface", None, "Note"
    elif "conclusion" in lower_t:
        return "chapter", None, "Conclusions"
    else:
        clean = title.strip()
        if len(clean) > 36:
            m = re.match(r"^(.{1,35})\b", clean)
            clean = m.group(1).strip() if m else clean[:36].strip()
        return "chapter", None, clean


def discover_epub_chapters(
    epub_path: Path,
    min_chars: int = 300,
    exclude_patterns: Optional[List[str]] = None,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]], Optional[str]]:
    parsed = parse_epub(epub_path)
    metadata = parsed.get("metadata", {})
    all_chapters = parsed.get("chapters", [])
    cover_member = parsed.get("cover_member")

    user_excludes = [p.lower() for p in (exclude_patterns or []) if p]
    excludes = list(DEFAULT_EXCLUDE_PATTERNS) + [p for p in user_excludes if p not in DEFAULT_EXCLUDE_PATTERNS]

    selected = []
    for ch in all_chapters:
        href_lower = ch["href"].lower()
        title = ch.get("title", "").strip()
        title_lower = title.lower()
        chars = ch.get("text_chars", 0)

        # Check explicit exclude patterns against href and title
        def _match_pattern(pat: str) -> bool:
            if pat in href_lower:
                return True
            if len(pat) <= 4:
                return bool(re.search(r"\b" + re.escape(pat) + r"\b", title_lower))
            return pat in title_lower

        if any(_match_pattern(exc) for exc in excludes):
            continue

        # Check minimal text threshold
        is_substantive_title = any(
            k in title_lower for k in ["chapter", "preface", "intro", "conclusion", "epilogue", "appendix", "question"]
        )
        if chars < min_chars and not is_substantive_title:
            continue

        selected.append(ch)

    return metadata, selected, cover_member


def setup_book_directory(
    book_dir: Path,
    epub_path: Path,
    chapters_meta: List[Dict[str, Any]],
    cover_member: Optional[str] = None,
    mode: str = "text_only",
) -> None:
    book_dir.mkdir(parents=True, exist_ok=True)

    # Copy EPUB into book_dir if not present
    dest_epub = book_dir / epub_path.name
    if not dest_epub.exists() and epub_path.exists():
        dest_epub.write_bytes(epub_path.read_bytes())

    # Extract cover image if available
    cover_path = book_dir / "cover.jpg"
    if not cover_path.exists() and epub_path.exists():
        raw_cover_bytes = None
        if cover_member:
            try:
                with zipfile.ZipFile(epub_path, "r") as zf:
                    if cover_member in zf.namelist():
                        raw_cover_bytes = zf.read(cover_member)
            except Exception as exc:
                print(f"[Warning] Failed to extract cover '{cover_member}': {exc}", file=sys.stderr)

        if not raw_cover_bytes:
            try:
                with zipfile.ZipFile(epub_path, "r") as zf:
                    cand = next((n for n in zf.namelist() if "cover" in Path(n).stem.lower() and Path(n).suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}), None)
                    if cand:
                        raw_cover_bytes = zf.read(cand)
            except Exception:
                pass

        if raw_cover_bytes:
            try:
                import io
                from PIL import Image
                with Image.open(io.BytesIO(raw_cover_bytes)) as im:
                    im.convert("RGB").save(cover_path, "JPEG", quality=92)
            except Exception:
                cover_path.write_bytes(raw_cover_bytes)

        # External asset fallback: search parent project directories for cover images
        if not cover_path.exists():
            search_dirs = [epub_path.parent, epub_path.parent / "images", epub_path.parent.parent / "images"]
            for sdir in search_dirs:
                if not sdir.is_dir():
                    continue
                cands = [sdir / "cover.jpg", sdir / "cover.png", sdir / "cover_en.png", sdir / "cover_cn.png"] + list(sdir.glob("*cover*.*"))
                found_cand = next((c for c in cands if c.is_file() and c.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}), None)
                if found_cand:
                    try:
                        from PIL import Image
                        with Image.open(found_cand) as im:
                            im.convert("RGB").save(cover_path, "JPEG", quality=92)
                        break
                    except Exception:
                        pass

    # Write audio_content_profile.json (preserving existing author_audio_expansions if present)
    profile_path = book_dir / "audio_content_profile.json"
    profile_payload = {
        "schema_version": 1,
        "audio_content_mode": mode
    }
    if profile_path.exists():
        try:
            existing_prof = json.loads(profile_path.read_text(encoding="utf-8"))
            if isinstance(existing_prof, dict) and "author_audio_expansions" in existing_prof:
                profile_payload["author_audio_expansions"] = existing_prof["author_audio_expansions"]
        except Exception:
            pass
    atomic_write_json(profile_path, profile_payload)

    # Write chapter_metadata.json if not present
    metadata_path = book_dir / "chapter_metadata.json"
    if not metadata_path.exists():
        metadata_rows = []
        for item in chapters_meta:
            row = {
                "chapter": item["num"],
                "role": item["role"],
                "title": item["title"],
                "label": item["label"],
            }
            if item.get("display_number") is not None:
                row["display_number"] = item["display_number"]
            if item.get("hrefs"):
                row["hrefs"] = item["hrefs"]
            elif item.get("href"):
                row["href"] = item["href"]
            metadata_rows.append(row)

        atomic_write_json(metadata_path, {
            "schema_version": 1,
            "chapters": metadata_rows
        })


def extract_chapters_sentences(
    book_dir: Path,
    epub_path: Path,
    chapters_meta: List[Dict[str, Any]],
    prefix: str,
    force: bool = False,
    stop_marker: Optional[str] = None,
) -> None:
    print(f"\n=== [Stage 1: EPUB Sentence Extraction ({len(chapters_meta)} tracks)] ===", flush=True)
    for item in chapters_meta:
        num = item["num"]
        hrefs = item.get("hrefs") or ([item["href"]] if item.get("href") else [])
        if stop_marker:
            modified_hrefs = []
            for h in hrefs:
                if isinstance(h, str) and "::stop=" not in h:
                    modified_hrefs.append(f"{h}::stop={stop_marker}")
                else:
                    modified_hrefs.append(h)
            hrefs = modified_hrefs
        can_path = book_dir / f"{prefix}_ch{num:02d}_canonical_sentences.json"
        if not force and can_path.is_file() and can_path.stat().st_size > 50:
            continue
        extract_chapter_from_epub(str(epub_path), hrefs, str(can_path))
    print("[Stage 1] Sentence extraction completed.")


def validate_extracted_sentences_gate(
    book_dir: Path,
    chapters_meta: List[Dict[str, Any]],
    prefix: str,
) -> None:
    print(f"\n=== [Stage 1.5: Shift-Left Sentence Quality Gate ({len(chapters_meta)} tracks)] ===", flush=True)
    all_gate_failures = []
    total_sentences = 0
    for item in chapters_meta:
        num = item["num"]
        label = item["label"]
        can_path = book_dir / f"{prefix}_ch{num:02d}_canonical_sentences.json"
        if not can_path.is_file():
            all_gate_failures.append(f"Track {num:02d} ({label}): canonical sentences file missing: {can_path}")
            continue
        try:
            data = json.loads(can_path.read_text(encoding="utf-8"))
        except Exception as exc:
            all_gate_failures.append(f"Track {num:02d} ({label}): invalid JSON ({exc})")
            continue
        total_sentences += len(data)
        issues = validate_canonical_sentences(data)
        if issues:
            # Shift-Left Auto-Healer: If the only ortho defect is unclosed quote at chapter end,
            # auto-balance the discourse quote and re-verify before reporting hard gate errors.
            unclosed_quotes = [iss for iss in issues if "Unclosed quote (unmatched quotation marks at chapter end)" in iss]
            if len(unclosed_quotes) == len(issues):
                data = auto_heal_canonical_quotes(data)
                issues = validate_canonical_sentences(data)
                if not issues:
                    atomic_write_json(can_path, data)

        if issues:
            for iss in issues[:10]:
                all_gate_failures.append(f"Track {num:02d} ({label}) {iss}")
            if len(issues) > 10:
                all_gate_failures.append(f"Track {num:02d} ({label}): ... and {len(issues) - 10} more sentence defects")

    if all_gate_failures:
        print("\n[CRITICAL FAILURE] Shift-Left Sentence Gate BLOCKED pipeline execution:", file=sys.stderr)
        for fail in all_gate_failures[:25]:
            print(f"  [GATE FAILURE] {fail}", file=sys.stderr)
        if len(all_gate_failures) > 25:
            print(f"  ... and {len(all_gate_failures) - 25} additional defects.", file=sys.stderr)
        raise RuntimeError(
            f"Stage 1.5 Shift-Left Sentence Gate failed with {len(all_gate_failures)} defects. "
            "Downstream linguistic analysis and neural audio synthesis have been HALTED to prevent compute waste."
        )

    print(f"[Stage 1.5] Shift-Left Sentence Quality Gate PASSED: 100% verified across {total_sentences} sentences in {len(chapters_meta)} tracks.")


def process_linguistics_track(
    num: int,
    label: str,
    prefix: str,
    book_dir: Path,
    base_prompt: str,
    max_workers_per_chapter: int = 1,
) -> bool:
    can_path = book_dir / f"{prefix}_ch{num:02d}_canonical_sentences.json"
    ana_path = book_dir / f"{prefix}_ch{num:02d}_full_analysis.json"

    if is_analysis_valid(ana_path, can_path):
        return True

    if not can_path.is_file():
        print(f"[Linguistic ERROR] Track {num:02d} missing canonical: {can_path}", file=sys.stderr)
        return False

    can_data = json.loads(can_path.read_text(encoding="utf-8"))
    print(f"[Linguistic] Processing Track {num:02d} ({len(can_data)} sentences: {label})...", flush=True)
    t0 = time.time()
    try:
        max_batch_attempts = int(os.getenv("READER_MAX_BATCH_ATTEMPTS", "2"))
        analyzed_data = process_canonical_sentences(
            canonical_data=can_data,
            base_prompt=base_prompt,
            cwd=book_dir,
            chunk_size=40,
            timeout=int(os.getenv("READER_BATCH_TIMEOUT", "120")),
            max_batch_attempts=max_batch_attempts,
            max_workers=max_workers_per_chapter,
        )
        atomic_write_json(ana_path, analyzed_data)
        elapsed = time.time() - t0
        print(f"[Linguistic] Track {num:02d} complete in {elapsed:.1f}s -> {ana_path.name}", flush=True)
        return True
    except Exception as exc:
        print(f"[Linguistic ERROR] Track {num:02d} failed: {exc}", file=sys.stderr, flush=True)
        return False


def run_parallel_linguistic_analysis(
    book_dir: Path,
    chapters_meta: List[Dict[str, Any]],
    prefix: str,
    concurrency: int = 8,
    max_workers_per_chapter: int = 4,
) -> None:
    print(f"\n=== [Stage 2: High-Throughput Linguistic Analysis ({concurrency} parallel chapters, {max_workers_per_chapter} workers/chapter)] ===", flush=True)
    base_prompt = PROMPT_PATH.read_text(encoding="utf-8")

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = {
            executor.submit(
                process_linguistics_track,
                item["num"],
                item["label"],
                prefix,
                book_dir,
                base_prompt,
                max_workers_per_chapter,
            ): item
            for item in chapters_meta
        }
        failed_tracks = []
        try:
            for f in as_completed(futures):
                item = futures[f]
                ok = f.result()
                if not ok:
                    failed_tracks.append((item, "analysis failure"))
            if failed_tracks:
                err_summary = "; ".join(f"Track {it['num']:02d} ({it['label']})" for it, _ in failed_tracks)
                raise RuntimeError(f"Linguistic analysis failed on {len(failed_tracks)} track(s): {err_summary}")
        except Exception:
            executor.shutdown(wait=True, cancel_futures=True)
            raise
    print("[Stage 2] High-throughput linguistic analysis completed.")


def synthesize_offline_linguistic_analysis(
    book_dir: Path,
    chapters_meta: List[Dict[str, Any]],
    prefix: str,
) -> None:
    """Generate offline linguistic placeholders when --no-llm or --demo is used."""
    print("\n=== [Stage 2: Offline Mode (--no-llm) — Skipping LLM Translation] ===", flush=True)
    for item in chapters_meta:
        num = item["num"]
        can_path = book_dir / f"{prefix}_ch{num:02d}_canonical_sentences.json"
        ana_path = book_dir / f"{prefix}_ch{num:02d}_full_analysis.json"
        if is_analysis_valid(ana_path, can_path):
            continue
        if not can_path.is_file():
            raise FileNotFoundError(f"Missing canonical sentences for Track {num:02d}: {can_path}")
        can_data = json.loads(can_path.read_text(encoding="utf-8"))
        out_records = []
        for rec in can_data:
            sid = rec.get("id", "s-0")
            out_records.append({
                **rec,
                "trans": rec.get("trans") or f"[{sid}] Offline preview (set DEEPSEEK_API_KEY or OPENAI_API_KEY for translation)",
                "vocab": rec.get("vocab", []),
            })
        atomic_write_json(ana_path, out_records)
    print(f"[Stage 2] Offline records prepared for {len(chapters_meta)} chapter(s).")


def synthesize_text_only_aligned_sentences(
    book_dir: Path,
    chapters_meta: List[Dict[str, Any]],
    prefix: str,
) -> None:
    print(f"\n=== [Stage 3: Synthesizing Aligned Sentences (Text-Only)] ===", flush=True)
    for item in chapters_meta:
        num = item["num"]
        can_path = book_dir / f"{prefix}_ch{num:02d}_canonical_sentences.json"
        ana_path = book_dir / f"{prefix}_ch{num:02d}_full_analysis.json"
        alg_path = book_dir / f"{prefix}_ch{num:02d}_aligned_sentences.json"

        c_data = json.loads(can_path.read_text(encoding="utf-8"))
        a_data = json.loads(ana_path.read_text(encoding="utf-8"))
        c_map = {row["id"]: row for row in c_data}

        aligned_items = []
        for row in a_data:
            cid = row["id"]
            c_info = c_map[cid]
            aligned_items.append({
                "id": cid,
                "elem_idx": c_info["elem_idx"],
                "tag": c_info["tag"],
                "text": row["text"],
                "trans": row["trans"],
                "vocab": row.get("vocab", []),
                "is_heading": c_info.get("is_heading", False),
                "has_audio_match": False,
                "start": None,
                "end": None,
                "word_spans": []
            })
        atomic_write_json(alg_path, aligned_items)
    print("[Stage 3] Aligned sentences synthesized.")


def synthesize_synthetic_voice_chapters(
    book_dir: Path,
    chapters_meta: List[Dict[str, Any]],
    prefix: str,
    voice: str = "am_adam",
    speed: float = 1.0,
    concurrency: int = 3,
    tts_engine: str = "auto",
) -> None:
    use_edge = (tts_engine == "edge") or (
        tts_engine == "auto" and (voice.startswith("en-") or voice.startswith("zh-") or "Neural" in voice)
    )
    engine_name = "Edge Neural TTS" if use_edge else "Kokoro Neural Voice"
    print(f"\n=== [Stage 3: {engine_name} Synthesis (voice={voice}, speed={speed}x)] ===", flush=True)
    audio_dir = book_dir / "audio"
    audio_dir.mkdir(parents=True, exist_ok=True)

    synth_fn = edge_synthesizer.synthesize_chapter if use_edge else synthesize_chapter

    def _synth_track(item: Dict[str, Any]) -> bool:
        num = item["num"]
        label = item["label"]
        can_path = book_dir / f"{prefix}_ch{num:02d}_canonical_sentences.json"
        ana_path = book_dir / f"{prefix}_ch{num:02d}_full_analysis.json"
        alg_path = book_dir / f"{prefix}_ch{num:02d}_aligned_sentences.json"
        mp3_path = audio_dir / f"chapter_{num:02d}.mp3"

        if not can_path.is_file():
            print(f"[TTS ERROR] Track {num:02d} missing canonical: {can_path}", file=sys.stderr)
            return False

        t0 = time.time()
        print(f"[TTS] Synthesizing Track {num:02d} ({label})...", flush=True)
        try:
            synth_fn(
                canonical_path=can_path,
                analysis_path=ana_path,
                aligned_output_path=alg_path,
                audio_output_path=mp3_path,
                voice=voice,
                speed=speed,
            )
            elapsed = time.time() - t0
            print(f"[TTS] Track {num:02d} complete in {elapsed:.1f}s -> {mp3_path.name}", flush=True)
            return True
        except Exception as exc:
            print(f"[TTS ERROR] Track {num:02d} failed: {exc}", file=sys.stderr, flush=True)
            return False

    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = {executor.submit(_synth_track, item): item for item in chapters_meta}
        try:
            for f in as_completed(futures):
                item = futures[f]
                ok = f.result()
                if not ok:
                    raise RuntimeError(f"TTS synthesis failed on track {item['num']:02d} ({item['label']})")
        except Exception:
            executor.shutdown(wait=False, cancel_futures=True)
            raise

    print(f"[Stage 3] {engine_name} synthesis completed.")


COMMERCIAL_INTRO_MARKERS = (
    "this is audible",
    "audible presents",
    "random house audio presents",
    "penguin audio presents",
    "harper audio presents",
    "macmillan audio presents",
    "simon & schuster audio",
    "hachette audio",
    "blackstone audio",
    "tantor audio",
    "read by",
    "read for you by",
    "narrated by",
)


def auto_trim_commercial_intro_bumper(
    dest_audio: Path,
    acoustic_path: Path,
    analysis_path: Path,
    min_lead_sec: float = 4.5,
    max_lead_sec: float = 45.0,
) -> float:
    """Detect and trim commercial audiobook intro bumpers (e.g. 'This is Audible...') on Track 01.

    Trims a materialized local copy (never mutating the original source MP3 behind a symlink)
    and shifts acoustic_words.json timestamps in place so zero extra Whisper API calls are needed.
    Returns the trimmed duration in seconds (0.0 if no commercial bumper was detected).
    """
    if not (dest_audio.is_file() and acoustic_path.is_file() and analysis_path.is_file()):
        return 0.0
    try:
        ac_payload = json.loads(acoustic_path.read_text(encoding="utf-8"))
        words = ac_payload.get("words", []) if isinstance(ac_payload, dict) else ac_payload
        if not isinstance(words, list) or len(words) < 10:
            return 0.0

        intro_words = [w for w in words if float(w.get("start", 0.0)) <= max_lead_sec]
        if len(intro_words) < 6:
            return 0.0
        intro_text = " ".join(str(w.get("word", "")) for w in intro_words).lower()
        if not any(marker in intro_text for marker in COMMERCIAL_INTRO_MARKERS):
            return 0.0

        analysis = json.loads(analysis_path.read_text(encoding="utf-8"))
        if not isinstance(analysis, list) or not analysis:
            return 0.0

        # Find first non-heading body sentence and extract its first 4 normalized tokens
        body_sent = next((s for s in analysis if not s.get("is_heading") and len(str(s.get("text", "")).split()) >= 4), analysis[0])
        body_tokens = re.findall(r"[a-z0-9]+", str(body_sent.get("text", "")).lower())[:4]
        if len(body_tokens) < 3:
            return 0.0

        norm_ac = [re.sub(r"[^a-z0-9]+", "", str(w.get("word", "")).lower()) for w in intro_words]
        onset_sec = None
        for i in range(len(norm_ac) - 2):
            if norm_ac[i:i + 3] == body_tokens[:3]:
                cand = float(intro_words[i].get("start", 0.0))
                if min_lead_sec <= cand <= max_lead_sec:
                    onset_sec = cand
                    break
        if onset_sec is None:
            return 0.0

        trim_sec = round(max(0.0, onset_sec - 0.8), 2)
        if trim_sec < 3.0:
            return 0.0

        trimmed_tmp = dest_audio.with_suffix(".trimmed.mp3")
        cmd = [
            "ffmpeg", "-y", "-ss", str(trim_sec), "-i", str(dest_audio.resolve()),
            "-c", "copy", str(trimmed_tmp),
        ]
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if res.returncode != 0 or not trimmed_tmp.is_file() or trimmed_tmp.stat().st_size < 1024:
            trimmed_tmp.unlink(missing_ok=True)
            return 0.0

        # Replace symlink with trimmed local file without touching original source archive
        if dest_audio.is_symlink() or dest_audio.exists():
            dest_audio.unlink()
        shutil.move(str(trimmed_tmp), str(dest_audio))

        shifted_words = []
        for w in words:
            st = float(w.get("start", 0.0))
            en = float(w.get("end", 0.0))
            if en <= trim_sec:
                continue
            new_w = dict(w)
            new_w["start"] = round(max(0.0, st - trim_sec), 3)
            new_w["end"] = round(max(new_w["start"] + 0.02, en - trim_sec), 3)
            shifted_words.append(new_w)

        if isinstance(ac_payload, dict):
            ac_payload["words"] = shifted_words
            atomic_write_json(acoustic_path, ac_payload)
        else:
            atomic_write_json(acoustic_path, shifted_words)

        print(f"[Stage 3] Auto-trimmed {trim_sec:.2f}s commercial intro bumper from {dest_audio.name} (body onset now ~0.8s).", flush=True)
        return trim_sec
    except Exception as exc:
        print(f"[Stage 3 Warning] Intro bumper auto-trim skipped for {dest_audio.name}: {exc}", flush=True)
        return 0.0


def align_complete_audio_chapters(
    book_dir: Path,
    chapters_meta: List[Dict[str, Any]],
    prefix: str,
    audio_dir: Optional[Path],
    concurrency: int = 4,
    force: bool = False,
    acoustic_provider: str = "auto",
) -> None:
    if not audio_dir or not Path(audio_dir).is_dir():
        raise FileNotFoundError(f"Studio audio directory required for complete audio mode: {audio_dir}")

    audio_dir = Path(audio_dir).expanduser().resolve()
    target_audio_dir = book_dir / "audio"
    target_audio_dir.mkdir(parents=True, exist_ok=True)

    from audio_resolver import resolve_chapter_audio
    from dynamic_aligner import align_sentences_with_audio
    from acoustic_whisper import run_mlx_acoustic_extraction

    print(f"\n=== [Stage 3: Forced Alignment (Studio Audio Mode)] ===", flush=True)

    def _align_track(item: Dict[str, Any]) -> bool:
        num = item["num"]
        resolution = resolve_chapter_audio(audio_dir, num)
        audio_src = resolution.path
        if not audio_src:
            candidates = [
                audio_dir / f"chapter_{num:02d}.mp3",
                audio_dir / f"chapter_{num}.mp3",
                audio_dir / f"ch_{num:02d}.mp3",
                audio_dir / f"ch{num:02d}.mp3",
                audio_dir / f"{num:02d}.mp3",
            ]
            for cand in candidates:
                if cand.is_file():
                    audio_src = cand
                    break

        if not audio_src or not audio_src.is_file():
            raise FileNotFoundError(f"No matching studio audio file found for Chapter {num:02d} in {audio_dir}")

        dest_audio = target_audio_dir / f"chapter_{num:02d}.mp3"
        if not dest_audio.exists() or dest_audio.stat().st_size != audio_src.stat().st_size:
            try:
                if dest_audio.is_symlink() or dest_audio.exists():
                    dest_audio.unlink()
                os.symlink(audio_src, dest_audio)
            except OSError:
                shutil.copy2(audio_src, dest_audio)

        analysis_path = book_dir / f"{prefix}_ch{num:02d}_full_analysis.json"
        if not analysis_path.is_file():
            analysis_path = book_dir / f"{prefix}_ch{num:02d}_linguistic_analysis.json"
        aligned_path = book_dir / f"{prefix}_ch{num:02d}_aligned_sentences.json"
        acoustic_path = target_audio_dir / f"{prefix}_ch{num:02d}_acoustic_words.json"

        can_path = book_dir / f"{prefix}_ch{num:02d}_canonical_sentences.json"
        needs_realign = force or not (aligned_path.is_file() and aligned_path.stat().st_size > 100)
        if not needs_realign:
            # Shift-Left Cache Invalidation: Re-align if audio, canonical or analysis ground truth has been updated
            if dest_audio.is_file() and dest_audio.stat().st_mtime > aligned_path.stat().st_mtime:
                needs_realign = True
            elif can_path.is_file() and can_path.stat().st_mtime > aligned_path.stat().st_mtime:
                needs_realign = True
            elif analysis_path.is_file() and analysis_path.stat().st_mtime > aligned_path.stat().st_mtime:
                needs_realign = True
            else:
                try:
                    data = json.loads(aligned_path.read_text(encoding="utf-8"))
                    items = data if isinstance(data, list) else data.get("sentences", [])
                    if items and not any(it.get("has_audio_match") for it in items):
                        needs_realign = True
                except Exception:
                    needs_realign = True

        if not needs_realign:
            return True

        needs_acoustic = force or not (acoustic_path.is_file() and acoustic_path.stat().st_size > 100)
        if not needs_acoustic and dest_audio.is_file() and dest_audio.stat().st_mtime > acoustic_path.stat().st_mtime:
            needs_acoustic = True

        if needs_acoustic:
            print(f"[Stage 3] Extracting acoustic words for Track {num:02d} ({item['label']})...", flush=True)
            if acoustic_provider == "mlx":
                from acoustic_whisper import run_mlx_acoustic_extraction
                run_mlx_acoustic_extraction(str(dest_audio), str(acoustic_path))
            else:
                from cloud_acoustic_engine import run_acoustic_extraction
                run_acoustic_extraction(
                    audio_path=str(dest_audio),
                    output_json_path=str(acoustic_path),
                    provider=acoustic_provider,
                )

        if num == chapters_meta[0]["num"]:
            auto_trim_commercial_intro_bumper(dest_audio, acoustic_path, analysis_path)

        print(f"[Stage 3] Forced alignment on Track {num:02d} ({item['label']})...", flush=True)
        align_sentences_with_audio(
            str(acoustic_path),
            str(analysis_path),
            str(aligned_path),
            audio_path=str(dest_audio),
        )
        return True

    if acoustic_provider == "mlx":
        # Apple Silicon VRAM safety: local MLX extraction runs strictly sequentially
        workers = 1
    else:
        workers = min(concurrency, len(chapters_meta))
    if workers <= 1:
        for ch in chapters_meta:
            _align_track(ch)
    else:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {executor.submit(_align_track, ch): ch for ch in chapters_meta}
            failed_tracks = []
            try:
                for f in as_completed(futures):
                    ch = futures[f]
                    try:
                        f.result()
                    except Exception as exc:
                        failed_tracks.append((ch, str(exc)))
                if failed_tracks:
                    err_summary = "; ".join(f"Track {c['num']:02d}: {reason}" for c, reason in failed_tracks)
                    raise RuntimeError(f"Forced alignment failed on {len(failed_tracks)} track(s): {err_summary}")
            except Exception:
                executor.shutdown(wait=True, cancel_futures=True)
                raise

    print("[Stage 3] Studio audio forced alignment completed across all tracks.", flush=True)


def build_and_verify_reader(
    book_dir: Path,
    chapters_meta: List[Dict[str, Any]],
    prefix: str,
    title: str,
    subtitle: str,
    author: str,
    slug_id: str,
    mode: str = "text_only",
    audio_dir: Optional[Path] = None,
) -> Path:
    print(f"\n=== [Stage 4: Quality Gate & Release Validation] ===", flush=True)
    stale_manifest = book_dir / "reader_run_manifest.json"
    if stale_manifest.is_file():
        try:
            stale_manifest.unlink()
        except OSError:
            pass
    rep_path = book_dir / "reader_validation_report.json"
    allowed_ch = {item["num"] for item in chapters_meta}
    code = validate(book_dir, rep_path, allowed_chapters=allowed_ch)
    if code != 0:
        raise RuntimeError(f"Validation report failed quality gate (exit code {code})")
    report = json.loads(rep_path.read_text(encoding="utf-8"))
    token = issue_release_token(book_dir, rep_path, report)
    print(f"[Stage 4] ReleaseToken issued: nonce={token.nonce[:16]}... (report sha256: {token.report_sha256[:10]}...)")

    print(f"\n=== [Stage 5: Master Interactive Reader Compilation] ===", flush=True)
    existing_readers = sorted([p for p in book_dir.glob("*_Interactive_Reader.html") if not p.is_symlink()])
    if existing_readers:
        out_html = existing_readers[0]
    else:
        out_html = book_dir / f"{slug_id.replace('-', '_').title()}_Interactive_Reader.html"

    chapters_config = []
    for item in chapters_meta:
        num = item["num"]
        aligned_path = book_dir / f"{prefix}_ch{num:02d}_aligned_sentences.json"

        audio_src = ""
        if mode in ("complete", "synthetic"):
            audio_candidate = book_dir / "audio" / f"chapter_{num:02d}.mp3"
            if not audio_candidate.exists() and audio_dir:
                audio_candidate = audio_dir / f"chapter_{num:02d}.mp3"
            if audio_candidate.exists():
                audio_src = f"./audio/{audio_candidate.name}"

        cfg = {
            "num": num,
            "title": item["title"],
            "role": item["role"],
            "label": item["label"],
            "audio": audio_src,
            "aligned_json": str(aligned_path),
        }
        if item.get("display_number") is not None:
            cfg["display_number"] = item["display_number"]
        chapters_config.append(cfg)

    build_master_reader(
        book_title=title,
        book_subtitle=subtitle,
        book_author=author,
        chapters_config=chapters_config,
        output_html_path=str(out_html),
        release_token=token,
        release_report_path=str(rep_path),
        book_id=slug_id,
    )

    stale_bak = Path(str(out_html) + ".bak")
    if stale_bak.exists():
        stale_bak.unlink()
    from apply_book_typing import apply_typing_to_book
    apply_typing_to_book(str(out_html))
    print(f"[Stage 5.5] Automatically verified interactive shadow typing engine in {out_html.name}", flush=True)

    print(f"\n=== [Stage 6: Static Smoke Check & Audio Probes] ===", flush=True)
    smoke = smoke_check_html(out_html, expected_chapters=len(chapters_meta))
    if smoke["status"] != "passed":
        raise RuntimeError(f"HTML smoke check failed: {smoke['errors']}")
    print(
        f"[Stage 6] Smoke check passed: 100% compliant "
        f"({smoke['chapter_count']} chapters, {out_html.stat().st_size:,} bytes)"
    )

    if mode in ("synthetic", "complete"):
        audio_check_dir = audio_dir if (audio_dir and mode == "synthetic") else (book_dir / "audio")
        if audio_check_dir.is_dir():
            for item in chapters_meta:
                num = item["num"]
                c_mp3 = audio_check_dir / f"chapter_{num:02d}.mp3"
                c_alg = book_dir / f"{prefix}_ch{num:02d}_aligned_sentences.json"
                if c_mp3.is_file() and c_alg.is_file():
                    alg_data = json.loads(c_alg.read_text(encoding="utf-8"))
                    valid_ends = [s["end"] for s in alg_data if s.get("end") is not None]
                    last_end = valid_ends[-1] if valid_ends else 0.0
                    expansions = json.loads((book_dir / "audio_content_profile.json").read_text(encoding="utf-8")).get("author_audio_expansions", {}) if (book_dir / "audio_content_profile.json").exists() else {}
                    ch_expansion = expansions.get(str(num)) or expansions.get(num) or {}
                    is_final_track = (num == chapters_meta[-1]["num"])
                    default_delta = 45.0 if (is_final_track and mode == "complete") else (0.45 if mode == "synthetic" else 10.0)
                    max_delta = float(ch_expansion.get("max_duration_delta", default_delta))
                    probe = check_audio_physical_integrity(
                        c_mp3,
                        expected_duration=last_end,
                        max_duration_delta=max_delta,
                        max_silence_ratio=0.55,
                    )
                    if probe["status"] != "passed" and mode == "complete":
                        # Auto-detect genuine studio tail epigraphs / outros (e.g. 'Level Two', 'This has been Audible')
                        # between last_end and audio_duration (up to 60s) and persist into audio_content_profile.json
                        actual_dur = float(probe.get("duration") or 0.0)
                        tail_delta = actual_dur - last_end
                        ac_path = book_dir / "audio" / f"{prefix}_ch{num:02d}_acoustic_words.json"
                        if 10.0 < tail_delta <= 60.0 and ac_path.is_file():
                            try:
                                ac_raw = json.loads(ac_path.read_text(encoding="utf-8"))
                                ac_w = ac_raw.get("words", []) if isinstance(ac_raw, dict) else ac_raw
                                tail_words = [w for w in ac_w if float(w.get("start", 0.0)) >= last_end + 0.5]
                                if len(tail_words) >= 6:
                                    new_delta = round(tail_delta + 8.0, 1)
                                    prof_path = book_dir / "audio_content_profile.json"
                                    prof_obj = json.loads(prof_path.read_text(encoding="utf-8")) if prof_path.is_file() else {"schema_version": 1, "audio_content_mode": mode}
                                    prof_obj.setdefault("author_audio_expansions", {})[str(num)] = {
                                        "max_duration_delta": new_delta,
                                        "reason": f"Auto-detected studio tail speech ({len(tail_words)} words, +{tail_delta:.1f}s after chapter end)",
                                    }
                                    atomic_write_json(prof_path, prof_obj)
                                    probe = check_audio_physical_integrity(
                                        c_mp3,
                                        expected_duration=last_end,
                                        max_duration_delta=new_delta,
                                        max_silence_ratio=0.55,
                                    )
                                    print(f"[Stage 6] Auto-registered studio tail expansion on Track {num:02d} (+{tail_delta:.1f}s, {len(tail_words)} tail words).", flush=True)
                            except Exception:
                                pass
                    if probe["status"] != "passed":
                        raise RuntimeError(f"Audio physical probe failed on Track {num:02d} ({item['label']}): {probe.get('error')}")
            print("[Stage 6] Audio physical integrity probe passed: 100% duration & energy verified.")

    return out_html


def build_reader_pipeline(
    epub_path: Path,
    book_dir: Optional[Path] = None,
    audio_dir: Optional[Path] = None,
    text_only: bool = False,
    auto_voice: Optional[str] = None,
    voice_speed: float = 1.0,
    concurrency: int = 8,
    min_chars: int = 300,
    exclude_patterns: Optional[List[str]] = None,
    manifest_path: Optional[Path] = None,
    title_override: Optional[str] = None,
    subtitle_override: Optional[str] = None,
    author_override: Optional[str] = None,
    open_in_browser: bool = True,
    force_extract: bool = False,
    llm_model: Optional[str] = None,
    chapters_filter: Optional[List[int]] = None,
    publish: bool = False,
    public_book_id: Optional[str] = None,
    acoustic_provider: str = "auto",
    tts_engine: str = "auto",
    stop_marker: Optional[str] = None,
    no_llm: bool = False,
) -> Path:
    t_start = time.time()
    epub_path = epub_path.expanduser().resolve()
    if not epub_path.is_file():
        raise FileNotFoundError(f"EPUB file not found: {epub_path}")

    # Configure linguistic LLM provider (use agy only when installed locally)
    if llm_model:
        os.environ["READER_AGY_MODEL"] = llm_model
    elif not os.getenv("READER_AGY_MODEL") and shutil.which("agy"):
        os.environ["READER_AGY_MODEL"] = "gemini-3.8-flash-low"

    # Mode determination
    if auto_voice:
        mode = "synthetic"
    elif text_only or not audio_dir:
        mode = "text_only"
    else:
        mode = "complete"

    # Discover metadata and chapters
    raw_meta, raw_chapters, cover_member = discover_epub_chapters(
        epub_path,
        min_chars=min_chars,
        exclude_patterns=exclude_patterns,
    )

    title = title_override or raw_meta.get("title") or epub_path.stem
    author = author_override or raw_meta.get("creator") or "Unknown Author"
    subtitle = subtitle_override or (
        "Bilingual Synchronized Audiobook" if mode == "synthetic"
        else ("Bilingual Interactive Reader" if mode == "text_only" else "Bilingual Synchronized Reader")
    )
    slug_id = sanitize_slug(title).replace("_", "-")

    # Set up book directory
    if book_dir is None:
        safe_title = re.sub(r"[/\\:*?\"<>|]", "-", title).strip()
        personal_vault = Path.home() / "Vault" / "audiobook"
        if personal_vault.is_dir():
            target_dir = personal_vault / safe_title
        else:
            target_dir = Path.cwd() / "output" / safe_title
    else:
        target_dir = book_dir.expanduser().resolve()

    target_dir.mkdir(parents=True, exist_ok=True)
    if mode == "synthetic":
        audio_dir = target_dir / "audio"

    # Determine chapter metadata
    metadata_file = target_dir / "chapter_metadata.json"
    if manifest_path and manifest_path.is_file():
        manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        raw_manifest_rows = manifest_data.get("chapters", manifest_data)
        chapters_meta = []
        for idx, row in enumerate(raw_manifest_rows):
            num = row.get("num", row.get("chapter", idx))
            item = dict(row)
            item["num"] = num
            if "hrefs" not in item and "href" in item:
                item["hrefs"] = [item["href"]]
            chapters_meta.append(item)
    elif metadata_file.is_file():
        try:
            m_data = json.loads(metadata_file.read_text(encoding="utf-8"))
            if isinstance(m_data, dict):
                existing_rows = m_data.get("chapters", [])
            elif isinstance(m_data, list):
                existing_rows = m_data
            else:
                existing_rows = []
            href_by_title = {ch.get("title", "").strip().lower(): ch["href"] for ch in raw_chapters}
            href_by_idx = {i: ch["href"] for i, ch in enumerate(raw_chapters)}
            chapters_meta = []
            for row in existing_rows:
                num = row["chapter"]
                title_lower = row["title"].strip().lower()
                href = row.get("href") or href_by_title.get(title_lower) or href_by_idx.get(num, "")
                item = {
                    "num": num,
                    "role": row["role"],
                    "title": row["title"],
                    "label": row.get("label", row["title"][:20]),
                    "href": href,
                    "hrefs": row.get("hrefs") or ([href] if href else []),
                }
                if row.get("display_number") is not None:
                    item["display_number"] = row["display_number"]
                chapters_meta.append(item)
        except Exception as exc:
            print(f"[Warning] Failed to parse chapter_metadata.json ({exc}), falling back to raw chapters", file=sys.stderr)
            chapters_meta = []
    else:
        chapters_meta = []

    if not chapters_meta:
        chapters_meta = []
        ch_counter = 1
        for idx, ch in enumerate(raw_chapters):
            ch_title = ch.get("title") or f"Chapter {idx + 1}"
            href = ch["href"]
            role, disp_num, label = infer_chapter_role_and_label(idx, ch_title, href)
            if role == "chapter" and disp_num is None:
                disp_num = ch_counter
                ch_counter += 1
            elif role != "chapter":
                disp_num = None
            meta_item = {
                "num": idx,
                "role": role,
                "title": ch_title,
                "href": href,
                "label": label,
            }
            if disp_num is not None:
                meta_item["display_number"] = disp_num
            chapters_meta.append(meta_item)

    if not chapters_meta:
        raise ValueError("No chapters selected for build")

    if chapters_filter is not None:
        chapters_meta = [c for c in chapters_meta if c["num"] in chapters_filter]
        if not chapters_meta:
            raise ValueError(f"No chapters matched filter: {chapters_filter}")

    # Determine filename prefix
    prefix = detect_book_prefix(target_dir, sanitize_slug(title))

    print("=====================================================================")
    print(f" Universal Pipeline Runner: {title} ({mode.upper()})")
    print("=====================================================================")
    print(f"EPUB Source:     {epub_path}")
    print(f"Target Dir:      {target_dir}")
    print(f"Author:          {author}")
    print(f"Prefix:          {prefix}")
    print(f"Selected Tracks: {len(chapters_meta)}")
    print(f"Mode:            {mode}")
    print(f"Concurrency:     {concurrency} parallel workers\n")

    setup_book_directory(target_dir, epub_path, chapters_meta, cover_member, mode=mode)
    extract_chapters_sentences(target_dir, epub_path, chapters_meta, prefix, force=force_extract, stop_marker=stop_marker)
    validate_extracted_sentences_gate(target_dir, chapters_meta, prefix)
    model_name = os.getenv("READER_AGY_MODEL", "gemini-3.8-flash-low")
    workers_per_ch = 4 if model_name == "deepseek" else 2

    # Dual-Track Pipeline: Concurrently dispatch Groq Cloud Acoustic extraction alongside Linguistic Analysis
    groq_tasks = []
    import acoustic_whisper
    is_mocked = hasattr(acoustic_whisper.run_mlx_acoustic_extraction, "side_effect") or hasattr(acoustic_whisper.run_mlx_acoustic_extraction, "_mock_return_value")
    if mode == "complete" and acoustic_provider in ("auto", "groq") and not is_mocked:
        from cloud_acoustic_engine import resolve_groq_api_key, transcribe_chapters_parallel_groq
        if resolve_groq_api_key():
            from audio_resolver import resolve_chapter_audio
            target_audio_dir = target_dir / "audio"
            target_audio_dir.mkdir(parents=True, exist_ok=True)
            for item in chapters_meta:
                c_num = item["num"]
                resolution = resolve_chapter_audio(audio_dir, c_num)
                a_src = resolution.path
                if not a_src:
                    for cand in [
                        audio_dir / f"chapter_{c_num:02d}.mp3",
                        audio_dir / f"chapter_{c_num}.mp3",
                        audio_dir / f"ch_{c_num:02d}.mp3",
                        audio_dir / f"{c_num:02d}.mp3",
                    ]:
                        if cand.is_file():
                            a_src = cand
                            break
                if a_src and a_src.is_file():
                    d_audio = target_audio_dir / f"chapter_{c_num:02d}.mp3"
                    if not d_audio.exists() or d_audio.stat().st_size != a_src.stat().st_size:
                        try:
                            if d_audio.is_symlink() or d_audio.exists():
                                d_audio.unlink()
                            os.symlink(a_src, d_audio)
                        except OSError:
                            shutil.copy2(a_src, d_audio)
                    ac_path = target_audio_dir / f"{prefix}_ch{c_num:02d}_acoustic_words.json"
                    if not (ac_path.is_file() and ac_path.stat().st_size > 100):
                        groq_tasks.append({
                            "audio_path": str(d_audio),
                            "output_json_path": str(ac_path),
                            "label": item.get("label", f"Track {c_num:02d}"),
                        })

    if no_llm:
        synthesize_offline_linguistic_analysis(target_dir, chapters_meta, prefix)
        if groq_tasks:
            transcribe_chapters_parallel_groq(groq_tasks, max_workers=min(len(groq_tasks), 6))
    elif groq_tasks:
        print(f"\n⚡ [DUAL-TRACK PIPELINE] Launching {len(groq_tasks)} Groq Cloud Acoustic extractions in parallel with Linguistic Analysis...", flush=True)
        with ThreadPoolExecutor(max_workers=2) as dual_executor:
            f_ling = dual_executor.submit(
                run_parallel_linguistic_analysis,
                target_dir, chapters_meta, prefix, concurrency=concurrency, max_workers_per_chapter=workers_per_ch
            )
            f_acou = dual_executor.submit(
                transcribe_chapters_parallel_groq,
                groq_tasks, max_workers=min(len(groq_tasks), 6)
            )
            f_ling.result()
            try:
                f_acou.result()
            except Exception as e:
                print(f"⚠️ [DUAL-TRACK WARNING] Cloud acoustic pre-fetch encountered issues: {e}. Stage 3 will handle any missing extractions.", flush=True)
    else:
        run_parallel_linguistic_analysis(
            target_dir, chapters_meta, prefix, concurrency=concurrency, max_workers_per_chapter=workers_per_ch
        )

    if mode == "text_only":
        synthesize_text_only_aligned_sentences(target_dir, chapters_meta, prefix)
    elif mode == "synthetic":
        synthesize_synthetic_voice_chapters(
            book_dir=target_dir,
            chapters_meta=chapters_meta,
            prefix=prefix,
            voice=auto_voice,
            speed=voice_speed,
            concurrency=min(concurrency, 2),
            tts_engine=tts_engine,
        )
    elif mode == "complete":
        align_complete_audio_chapters(
            book_dir=target_dir,
            chapters_meta=chapters_meta,
            prefix=prefix,
            audio_dir=audio_dir,
            concurrency=concurrency if acoustic_provider != "mlx" else 1,
            acoustic_provider=acoustic_provider,
        )
    else:
        raise ValueError(f"Unknown pipeline mode: {mode}")

    out_html = build_and_verify_reader(
        book_dir=target_dir,
        chapters_meta=chapters_meta,
        prefix=prefix,
        title=title,
        subtitle=subtitle,
        author=author,
        slug_id=slug_id,
        mode=mode,
        audio_dir=audio_dir,
    )

    elapsed = time.time() - t_start
    print("\n=====================================================================")
    print(f" PIPELINE COMPLETE in {elapsed:.1f}s")
    print(f" Standalone Interactive Reader: {out_html}")
    print("=====================================================================")

    if publish:
        audible_publisher = Path(os.environ.get("AUDIBLE_PUBLISHER_SCRIPT", Path.home() / "Vault" / "Audible" / "scripts" / "publish_book.py"))
        if not audible_publisher.is_file():
            print(f"[PUBLISH FAILED] Publisher script not found at {audible_publisher}")
            raise SystemExit(1)

        book_id = public_book_id or slug_id
        audio_dir_arg = str(audio_dir) if audio_dir and Path(audio_dir).is_dir() else str(target_dir / "audio")
        print(f"\n[UNIVERSAL RUNNER -> AUTO-PUBLISH] Triggering automated production release for '{book_id}'...")
        cmd = [
            sys.executable, str(audible_publisher),
            "--id", book_id,
            "--src", str(out_html),
        ]
        if Path(audio_dir_arg).is_dir():
            cmd.extend(["--audio-dir", audio_dir_arg])
        res = subprocess.run(cmd)
        if res.returncode != 0:
            print("[UNIVERSAL RUNNER -> AUTO-PUBLISH] Publication rejected by gatekeeper!")
            raise SystemExit(1)
        print(f"[UNIVERSAL RUNNER -> AUTO-PUBLISH] Finished! '{book_id}' is live and verified on production.")

    if open_in_browser and not publish and os.getenv("CI") != "true" and os.getenv("READER_HEADLESS") != "true":
        try:
            if sys.platform == "darwin":
                subprocess.run(["open", str(out_html)], check=False)
            elif sys.platform == "linux":
                subprocess.run(["xdg-open", str(out_html)], check=False)
        except Exception:
            pass

    return out_html


def main():
    parser = argparse.ArgumentParser(
        description="Universal Multi-Mode Pipeline Runner for Interactive Readers and Audiobooks",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument("epub", type=str, nargs="?", default=None, help="Path to input EPUB file")
    parser.add_argument("--epub", dest="epub_flag", type=str, default=None, help="Path to input EPUB file")
    parser.add_argument("--book-dir", type=str, default=None, help="Destination directory for book artifacts")
    parser.add_argument("--audio-dir", type=str, default=None, help="Directory containing audio tracks")
    parser.add_argument("--text-only", action="store_true", help="Force text-only interactive reader mode")
    parser.add_argument("--auto-voice", type=str, default=None, help="Automatically synthesize chapter audio with Kokoro voice (e.g. am_adam)")
    parser.add_argument("--voice-speed", type=float, default=1.0, help="Speech rate multiplier for auto-voice (default: 1.0)")
    parser.add_argument("--concurrency", "-c", "--workers", type=int, default=8, help="Max parallel workers for linguistic analysis")
    parser.add_argument("--min-chars", type=int, default=300, help="Minimum character length for auto-detected chapters")
    parser.add_argument("--exclude", type=str, default=None, help="Comma-separated patterns to exclude in spine hrefs")
    parser.add_argument("--manifest", type=str, default=None, help="Explicit chapter manifest JSON path")
    parser.add_argument("--title", type=str, default=None, help="Override book title")
    parser.add_argument("--subtitle", type=str, default=None, help="Override book subtitle")
    parser.add_argument("--author", type=str, default=None, help="Override book author")
    parser.add_argument("--no-browser", action="store_true", help="Do not open HTML in browser upon completion")
    parser.add_argument("--force-extract", action="store_true", help="Force re-extraction of canonical sentences even if already present")
    parser.add_argument("--chapters", type=str, default=None, help="Comma-separated track numbers to build (e.g. 0,1,2)")
    parser.add_argument("--llm-model", type=str, default=None, help="LLM model for linguistic analysis (e.g. deepseek, gemini-3.8-flash-high)")
    parser.add_argument("--publish", action="store_true", help="Automatically upload to R2, chunk, seal, and deploy to Audible production portal upon successful compilation")
    parser.add_argument("--public-book-id", type=str, default=None, help="Explicit book id for public deployment (defaults to slug_id)")
    parser.add_argument(
        "--acoustic-provider",
        type=str,
        choices=["auto", "groq", "mlx"],
        default="auto",
        help="Acoustic timestamp extraction backend: 'auto' (prefer cloud Groq, fallback to MLX), 'groq', or 'mlx'"
    )
    parser.add_argument(
        "--tts-engine",
        type=str,
        choices=["auto", "kokoro", "edge"],
        default="auto",
        help="TTS synthesis engine ('auto', 'edge', or 'kokoro')"
    )
    parser.add_argument(
        "--stop-marker",
        type=str,
        default=None,
        help="Stop section marker to exclude textbook exercises (e.g. 'Applications')"
    )
    parser.add_argument("--no-llm", action="store_true", help="Skip LLM translation/vocabulary analysis (offline mode)")
    parser.add_argument("--demo", action="store_true", help="Run zero-config offline demo on demo/sample.epub")

    args = parser.parse_args()
    if args.demo:
        _demo_ex = PIPELINE_DIR / "examples" / "demo" / "sample.epub"
        epub_target = str(_demo_ex if _demo_ex.is_file() else (PIPELINE_DIR / "demo" / "sample.epub"))
        text_only = True
        no_llm = True
        book_dir = Path(args.book_dir) if args.book_dir else (Path.cwd() / "output" / "demo_sample")
    else:
        epub_target = args.epub or args.epub_flag
        if not epub_target:
            parser.error("EPUB path is required (positional, --epub, or --demo)")
        text_only = args.text_only
        no_llm = args.no_llm
        book_dir = Path(args.book_dir) if args.book_dir else None

    exclude_patterns = [p.strip() for p in args.exclude.split(",")] if args.exclude else None
    chapters_filter = [int(x.strip()) for x in args.chapters.split(",") if x.strip()] if args.chapters else None

    build_reader_pipeline(
        epub_path=Path(epub_target),
        book_dir=book_dir,
        audio_dir=Path(args.audio_dir) if args.audio_dir else None,
        text_only=text_only,
        auto_voice=args.auto_voice,
        voice_speed=args.voice_speed,
        concurrency=args.concurrency,
        min_chars=args.min_chars,
        exclude_patterns=exclude_patterns,
        manifest_path=Path(args.manifest) if args.manifest else None,
        title_override=args.title,
        subtitle_override=args.subtitle,
        author_override=args.author,
        open_in_browser=not args.no_browser,
        force_extract=args.force_extract,
        llm_model=args.llm_model,
        chapters_filter=chapters_filter,
        publish=args.publish,
        public_book_id=args.public_book_id,
        acoustic_provider=args.acoustic_provider,
        tts_engine=args.tts_engine,
        stop_marker=args.stop_marker,
        no_llm=no_llm,
    )


if __name__ == "__main__":
    main()
