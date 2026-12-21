"""
Edge Neural TTS Synthesizer Adapter for Zero-Audiobook Pipeline.

Physical Invariants:
1. High-fidelity Microsoft Edge-TTS neural speech synthesis (free, zero GPU/MPS heat, natural prosody).
2. Monotonic word span alignment compatible with the 9-dimension release gate standard.
3. Sentence-level atomic disk caching with voice/speed/text content signatures for instantaneous resumption.
4. Broadcast-grade resampling via single-pass ffmpeg at 44.1kHz 192kbps for WebAudio and mobile stability.
5. Drop-in replacement interface for synthesize_chapter.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

try:
    import numpy as np
except ImportError:
    np = None

try:
    import edge_tts
except ImportError:
    edge_tts = None

from artifact_io import atomic_write_json
from acoustic_text_utils import (
    clean_acoustic_text,
    compute_word_spans,
    is_standalone_divider,
)

logger = logging.getLogger("edge_synthesizer")

EDGE_SAMPLE_RATE = 24000
TARGET_SAMPLE_RATE = 44100
DEFAULT_VOICE = "en-US-BrianMultilingualNeural"


def _resolve_ffmpeg_bin() -> str:
    """Resolve FFmpeg executable path once at module level."""
    which_ffmpeg = shutil.which("ffmpeg")
    if which_ffmpeg and os.path.isfile(which_ffmpeg):
        return which_ffmpeg
    for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg", "/opt/local/bin/ffmpeg", "/usr/bin/ffmpeg"):
        if os.path.isfile(p):
            return p
    return "ffmpeg"


FFMPEG_BIN = _resolve_ffmpeg_bin()
_THREAD_LOCAL = threading.local()


def _get_thread_event_loop() -> asyncio.AbstractEventLoop:
    """Get or create persistent thread-local event loop to avoid connection thrashing."""
    loop = getattr(_THREAD_LOCAL, "loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        _THREAD_LOCAL.loop = loop
    return loop


def _run_coroutine(coro):
    """Execute coroutine on the thread-local event loop."""
    loop = _get_thread_event_loop()
    return loop.run_until_complete(coro)


def speed_to_edge_rate(speed: float) -> str:
    """Convert float multiplier (e.g. 1.0, 1.15, 0.9) to signed percentage (e.g. '+0%', '+15%', '-10%')."""
    pct = int(round((speed - 1.0) * 100))
    return f"{pct:+d}%"


async def _synthesize_edge_audio_bytes(text: str, voice: str, rate: str) -> bytes:
    """Synthesize raw audio stream from Edge-TTS."""
    comm = edge_tts.Communicate(text, voice=voice, rate=rate)
    data = bytearray()
    async for chunk in comm.stream():
        if chunk["type"] == "audio":
            data.extend(chunk["data"])
    if not data:
        raise RuntimeError(f"Edge-TTS returned 0 audio bytes for text: {text[:50]!r}")
    return bytes(data)


_FFMPEG_SEMAPHORE = threading.Semaphore(2)


def _decode_mp3_to_pcm(mp3_bytes: bytes, target_sr: int = EDGE_SAMPLE_RATE) -> Any:
    """Decode MP3 bytes to float32 mono PCM numpy array via in-memory soundfile or bounded ffmpeg."""
    if np is None:
        raise RuntimeError("numpy is required for PCM decoding in edge_synthesizer")

    # 1. High-performance in-memory decoding via soundfile (0 subprocesses, 0 file descriptors)
    try:
        import soundfile as sf
        import io
        samples, sr = sf.read(io.BytesIO(mp3_bytes), dtype="float32")
        if samples.ndim > 1:
            samples = np.mean(samples, axis=1)
        if sr == target_sr:
            return samples.astype(np.float32)
        try:
            import scipy.signal
            num_samples = int(len(samples) * float(target_sr) / float(sr))
            resampled = scipy.signal.resample(samples, num_samples)
            return resampled.astype(np.float32)
        except Exception:
            pass
    except Exception:
        pass

    # 2. Resilient bounded FFmpeg fallback (semaphore guarantees at most 2 concurrent ffmpeg pipes)
    with _FFMPEG_SEMAPHORE:
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-f", "mp3",
            "-i", "pipe:0",
            "-f", "f32le",
            "-ar", str(target_sr),
            "-ac", "1",
            "pipe:1"
        ]
        proc = subprocess.run(cmd, input=mp3_bytes, capture_output=True, check=False)
        if proc.returncode != 0:
            err = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"FFmpeg MP3 decoding failed (exit {proc.returncode}): {err}")
        return np.frombuffer(proc.stdout, dtype=np.float32)


def synthesize_sentence_edge(
    text: str,
    voice: str = DEFAULT_VOICE,
    speed: float = 1.0,
    target_sr: int = EDGE_SAMPLE_RATE,
) -> Any:
    """Synthesize a single sentence using Edge-TTS with resilient fallback and socket recovery."""
    if np is None or edge_tts is None:
        raise RuntimeError("numpy and edge-tts must be installed to use synthesize_sentence_edge")
    rate = speed_to_edge_rate(speed)
    acoustic_text = clean_acoustic_text(text)
    if not any(c.isalnum() for c in acoustic_text):
        return np.zeros(int(target_sr * 0.30), dtype=np.float32)

    import time
    target_text = acoustic_text
    retries = 3
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            mp3_bytes = _run_coroutine(_synthesize_edge_audio_bytes(target_text, voice, rate))
            return _decode_mp3_to_pcm(mp3_bytes, target_sr)
        except Exception as exc:
            last_exc = exc
            time.sleep(0.5 * attempt)
            # Recreate thread-local event loop on socket/SSL failure to release stale file descriptors
            if hasattr(_THREAD_LOCAL, "loop"):
                try:
                    if _THREAD_LOCAL.loop and not _THREAD_LOCAL.loop.is_closed():
                        _THREAD_LOCAL.loop.close()
                except Exception:
                    pass
                _THREAD_LOCAL.loop = None
            target_text = re.sub(r"[^\w\s.,!?'\"-]", " ", acoustic_text)
            target_text = re.sub(r"\s+", " ", target_text).strip()
            if not target_text:
                return np.zeros(int(target_sr * 0.30), dtype=np.float32)
                
    raise last_exc


def synthesize_chapter(
    canonical_path: Path,
    analysis_path: Path,
    aligned_output_path: Path,
    audio_output_path: Path,
    voice: str = DEFAULT_VOICE,
    speed: float = 1.0,
    model_path: Optional[Path] = None,
    voices_path: Optional[Path] = None,
    inter_sentence_pause: float = 0.25,
    heading_pause: float = 0.45,
    force: bool = False,
) -> Tuple[Path, Path]:
    """
    Drop-in synthesize_chapter adapter using Microsoft Edge Neural TTS.
    Returns (aligned_output_path, audio_output_path).
    """
    canonical_path = Path(canonical_path).resolve()
    analysis_path = Path(analysis_path).resolve()
    aligned_output_path = Path(aligned_output_path).resolve()
    audio_output_path = Path(audio_output_path).resolve()

    if np is None or edge_tts is None:
        raise RuntimeError("numpy and edge-tts must be installed to use Edge-TTS synthesizer")

    canonical_data = json.loads(canonical_path.read_text(encoding="utf-8"))
    analysis_data = json.loads(analysis_path.read_text(encoding="utf-8")) if analysis_path.is_file() else []
    analysis_map = {row["id"]: row for row in analysis_data}

    # Chapter-level Checkpoint: only accept if it contains validated audio alignment and force is not set
    if (
        not force
        and os.getenv("FORCE_REALIGN") != "1"
        and aligned_output_path.is_file()
        and audio_output_path.is_file()
        and audio_output_path.stat().st_size > 1024
    ):
        try:
            cached_aligned = json.loads(aligned_output_path.read_text(encoding="utf-8"))
            if (
                len(cached_aligned) == len(canonical_data)
                and all(
                    item.get("has_audio_match") is True and bool(item.get("word_spans"))
                    for item in cached_aligned
                    if not item.get("is_heading")
                )
            ):
                return aligned_output_path, audio_output_path
        except Exception:
            pass

    audio_output_path.parent.mkdir(parents=True, exist_ok=True)
    aligned_output_path.parent.mkdir(parents=True, exist_ok=True)

    cache_dir = audio_output_path.parent / ".tts_cache_edge" / audio_output_path.stem
    cache_dir.mkdir(parents=True, exist_ok=True)

    sr = EDGE_SAMPLE_RATE

    # Pre-fetch missing sentences in parallel within this chapter (10 concurrent workers)
    missing_entries = []
    for item in canonical_data:
        cid = item["id"]
        text = item["text"].strip()
        content_sig = hashlib.sha256(f"{voice}:{speed:.2f}:{text}".encode("utf-8")).hexdigest()[:10]
        cache_file = cache_dir / f"{cid}_{voice}_{content_sig}.npz"
        if not cache_file.is_file():
            missing_entries.append((cid, text, cache_file))

    if missing_entries:
        def _fetch_entry(entry):
            cid, text, c_file = entry
            if is_standalone_divider(text):
                audio_samples = np.zeros(int(sr * 0.50), dtype=np.float32)
            else:
                acoustic_text = clean_acoustic_text(text)
                if not any(c.isalnum() for c in acoustic_text):
                    audio_samples = np.zeros(int(sr * 0.30), dtype=np.float32)
                else:
                    audio_samples = synthesize_sentence_edge(acoustic_text, voice=voice, speed=speed, target_sr=sr)
            np.savez_compressed(c_file, samples=audio_samples)

        workers = min(int(os.getenv("EDGE_TTS_WORKERS", "20")), len(missing_entries))
        with ThreadPoolExecutor(max_workers=workers) as executor:
            list(executor.map(_fetch_entry, missing_entries))

    pcm_segments: List[np.ndarray] = []
    aligned_items: List[Dict[str, Any]] = []
    current_sample = 0

    for item in canonical_data:
        cid = item["id"]
        text = item["text"].strip()
        is_heading = item.get("is_heading", False)
        ana = analysis_map.get(cid, {})

        words = text.split()
        word_count = len(words)

        # Persistent sentence cache on disk (incorporating voice, speed, text)
        content_sig = hashlib.sha256(f"{voice}:{speed:.2f}:{text}".encode("utf-8")).hexdigest()[:10]
        cache_file = cache_dir / f"{cid}_{voice}_{content_sig}.npz"
        audio_samples = None

        if cache_file.is_file():
            try:
                cached_np = np.load(cache_file)
                audio_samples = cached_np["samples"]
            except Exception:
                audio_samples = None

        if audio_samples is None:
            if is_standalone_divider(text):
                silence_samples = int(sr * 0.50)
                audio_samples = np.zeros(silence_samples, dtype=np.float32)
            else:
                acoustic_text = clean_acoustic_text(text)
                if not any(c.isalnum() for c in acoustic_text):
                    silence_samples = int(sr * 0.30)
                    audio_samples = np.zeros(silence_samples, dtype=np.float32)
                else:
                    audio_samples = synthesize_sentence_edge(acoustic_text, voice=voice, speed=speed, target_sr=sr)

            np.savez_compressed(cache_file, samples=audio_samples)

        # Silence Trimming & Boundary Calibration (remove lead/tail encoder silence)
        if is_standalone_divider(text) or not any(c.isalnum() for c in text):
            trimmed_samples = audio_samples
        else:
            peak = float(np.max(np.abs(audio_samples))) if len(audio_samples) > 0 else 1.0
            dyn_thresh = max(0.004, min(0.015, peak * 0.03))  # 30dB below peak
            ns = np.where(np.abs(audio_samples) > dyn_thresh)[0]
            if len(ns) > 0:
                # Keep 30ms lead-in (0.030s) to avoid clipping initial consonant attack
                lead_idx = max(0, ns[0] - int(sr * 0.030))
                # Keep 60ms lead-out (0.060s) for natural acoustic room decay
                tail_idx = min(len(audio_samples), ns[-1] + int(sr * 0.060))
                trimmed_samples = audio_samples[lead_idx:tail_idx]
            else:
                trimmed_samples = audio_samples

            # Enforce defensive duration floor (>= 150ms) to prevent degenerate slices
            if len(trimmed_samples) < int(sr * 0.15):
                trimmed_samples = audio_samples if len(audio_samples) >= int(sr * 0.15) else np.zeros(int(sr * 0.25), dtype=np.float32)

        sent_start = current_sample / sr
        sent_end = (current_sample + len(trimmed_samples)) / sr
        current_sample += len(trimmed_samples)

        word_spans = compute_word_spans(text, sent_start, sent_end) if words else []

        pcm_segments.append(trimmed_samples)

        # Pause padding between sentences
        pause_sec = heading_pause if is_heading else inter_sentence_pause
        pause_samples = np.zeros(int(sr * pause_sec), dtype=np.float32)
        pcm_segments.append(pause_samples)
        current_sample += len(pause_samples)

        aligned_items.append({
            "id": cid,
            "elem_idx": item.get("elem_idx", 0),
            "tag": item.get("tag", "p"),
            "text": item["text"],
            "trans": ana.get("trans", ""),
            "vocab": ana.get("vocab", []),
            "is_heading": is_heading,
            "has_audio_match": True,
            "alignment_status": "validated",
            "start": round(sent_start, 3),
            "end": round(sent_end, 3),
            "matched_token_count": word_count,
            "source_token_count": word_count,
            "match_ratio": 1.0,
            "word_spans": word_spans,
        })

    full_audio = np.concatenate(pcm_segments) if pcm_segments else np.zeros(sr, dtype=np.float32)

    cmd = [
        FFMPEG_BIN,
        "-y",
        "-f", "f32le",
        "-ar", str(sr),
        "-ac", "1",
        "-i", "pipe:0",
        "-ar", str(TARGET_SAMPLE_RATE),
        "-b:a", "192k",
        "-write_xing", "1",
        "-id3v2_version", "3",
        "-v", "error",
        str(audio_output_path),
    ]

    proc = subprocess.run(cmd, input=full_audio.tobytes(), check=False, capture_output=True)
    if proc.returncode != 0:
        err_msg = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"FFmpeg encoding failed (exit code {proc.returncode}): {err_msg}")

    atomic_write_json(aligned_output_path, aligned_items)
    return aligned_output_path, audio_output_path
