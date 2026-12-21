"""Agy adapter for one chapter of linguistic analysis.

Inputs are passed by the coordinator through READER_* environment variables.
The worker returns only the contract JSON and never edits the source book.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from artifact_io import atomic_write_json


_HERE = Path(__file__).resolve().parent
_REPO_ROOT = _HERE.parent.parent if _HERE.name == "audiobook_pipeline" else _HERE
_ROOT_PROMPT = _REPO_ROOT / "LINGUISTIC_ANALYSIS_PROMPT.md"
_DOCS_PROMPT = _REPO_ROOT / "docs" / "LINGUISTIC_ANALYSIS_PROMPT.md"
PROMPT_PATH = _ROOT_PROMPT if _ROOT_PROMPT.is_file() else _DOCS_PROMPT
CHUNK_SIZE = 50


def _json_from_output(text: str) -> Any:
    cleaned = text.strip()
    # 1. Extract from markdown code fences if present
    if "```" in cleaned:
        match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", cleaned)
        if match:
            cleaned = match.group(1).strip()
        else:
            cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
            cleaned = re.sub(r"\s*```$", "", cleaned).strip()

    # 2. Try direct parse
    try:
        data = json.loads(cleaned)
        # Preserve a successfully parsed non-list value so the caller can emit
        # the precise contract error instead of misreporting valid JSON as a
        # parse failure after its repair fallbacks are exhausted.
        if isinstance(data, list):
            return data
        return data
    except json.JSONDecodeError:
        pass

    # 3. Try regex array slice
    array_match = re.search(r"(\[\s*\{[\s\S]*\}\s*\])", cleaned)
    if array_match:
        try:
            return json.loads(array_match.group(1))
        except json.JSONDecodeError:
            cleaned = array_match.group(1)

    # 4. Repair common JSON errors (missing commas between objects, trailing commas)
    fixed = re.sub(r"\}\s*\{", "},{", cleaned)
    fixed = re.sub(r",\s*(\]|\})", r"\1", fixed)
    try:
        data = json.loads(fixed)
        if isinstance(data, list):
            return data
    except json.JSONDecodeError:
        pass

    # 5. Extract individual JSON objects by scanning curly brace depth
    results = []
    brace_depth = 0
    start_idx = None
    in_string = False
    escape = False
    for i, ch in enumerate(cleaned):
        if ch == '"' and not escape:
            in_string = not in_string
        elif ch == '\\' and in_string:
            escape = not escape
            continue
        elif not in_string:
            if ch == '{':
                if brace_depth == 0:
                    start_idx = i
                brace_depth += 1
            elif ch == '}':
                brace_depth -= 1
                if brace_depth == 0 and start_idx is not None:
                    obj_str = cleaned[start_idx:i + 1]
                    obj_fixed = re.sub(r",\s*\}", "}", obj_str)
                    try:
                        obj = json.loads(obj_fixed)
                        if isinstance(obj, dict) and "id" in obj:
                            results.append(obj)
                    except json.JSONDecodeError:
                        pass
                    start_idx = None
        escape = False
    if results:
        return results

    raise json.JSONDecodeError("Failed to parse valid JSON from output", text, 0)


def chunk_sentences(sentences: list[dict], chunk_size: int = CHUNK_SIZE) -> list[list[dict]]:
    if chunk_size <= 0:
        raise ValueError("chunk_size must be positive")
    return [sentences[i:i + chunk_size] for i in range(0, len(sentences), chunk_size)]


def build_batch_prompt(base_prompt: str, batch: list[dict], batch_idx: int, total_batches: int) -> str:
    batch_json = json.dumps(batch, ensure_ascii=False, indent=2)
    return (
        f"{base_prompt.strip()}\n\n"
        f"Input canonical records (batch {batch_idx + 1} of {total_batches}, {len(batch)} items):\n"
        f"```json\n{batch_json}\n```\n\n"
        "Return valid JSON only (a JSON array containing the analyzed objects for this specific batch), "
        "preserving every id, text, and order."
    )


def can_reconcile_text(candidate: Any, reference: Any) -> bool:
    if not isinstance(candidate, str) or not isinstance(reference, str):
        return False
    if candidate == reference:
        return True

    def _norm(s: str) -> str:
        s = s.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
        s = s.replace("—", "-").replace("–", "-")
        return re.sub(r"\s+", " ", s).strip()

    n_cand = _norm(candidate)
    n_ref = _norm(reference)
    if n_cand == n_ref:
        return True

    import difflib
    ratio = difflib.SequenceMatcher(None, n_cand, n_ref).ratio()
    return ratio >= 0.85


def verify_analysis(data: Any, canonical_data: list[dict]) -> None:
    if not isinstance(data, list):
        raise RuntimeError("analysis output must be a list")
    if len(data) != len(canonical_data):
        raise RuntimeError(
            f"analysis record count mismatch: got {len(data)}, expected {len(canonical_data)}"
        )
    canonical_ids = [item.get("id") for item in canonical_data]
    output_ids = [item.get("id") for item in data]
    if output_ids != canonical_ids:
        raise RuntimeError("analysis output IDs/order differ from canonical input")
    prev_trans = ""
    prev_text = ""
    for item, source in zip(data, canonical_data):
        item_id = item.get("id")
        src_text = source.get("text")
        if item.get("text") != src_text:
            raise RuntimeError(f"text mismatch for record {item_id}")
        trans = item.get("trans")
        if not isinstance(trans, str) or not trans.strip():
            raise RuntimeError(f"missing or empty translation for record {item_id}")
        # Idempotently collapse LLM duplicate enumeration prefixes (e.g. '1. 1. ' / '2. 2. 2. ')
        cleaned_trans = re.sub(r'(\b\d+\.\s*)(?:\1)+', r'\1', trans.strip())
        if cleaned_trans != trans:
            item["trans"] = cleaned_trans
            trans = cleaned_trans
        # Reject copy-pasted identical translations across consecutive different English sentences
        if len(trans) >= 12 and trans == prev_trans and src_text and src_text != prev_text:
            raise RuntimeError(f"duplicate translation copy-pasted from previous sentence at {item_id}")
        # Reject extreme EN-vs-ZH length ratio (e.g. 5 English words mapped to a 235-char paragraph)
        n_words = len((src_text or "").split())
        if n_words >= 3 and len(trans) > max(90, n_words * 11):
            raise RuntimeError(f"extreme EN/ZH length mismatch at {item_id} ({n_words} words -> {len(trans)} chars)")
        prev_trans = trans
        prev_text = src_text or ""
        vocab = item.get("vocab")
        if not isinstance(vocab, list):
            raise RuntimeError(f"vocab must be a list for record {item_id}")
        for entry in vocab:
            if not isinstance(entry, dict) or not all(
                isinstance(entry.get(k), str) and entry.get(k).strip()
                for k in ("word", "pos", "def")
            ):
                raise RuntimeError(f"malformed vocabulary item in record {item_id}")


def _call_openai_compatible_batch(
    prompt: str,
    url: str,
    api_key: str,
    model: str,
    timeout: int = 120,
) -> str:
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.2,
    }
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"), headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        result = json.loads(resp.read().decode("utf-8"))
        return result["choices"][0]["message"]["content"]


def _call_deepseek_batch(prompt: str, timeout: int = 120) -> str:
    api_key = os.getenv("DEEPSEEK_API_KEY")
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY not set")
    return _call_openai_compatible_batch(
        prompt=prompt,
        url="https://api.deepseek.com/chat/completions",
        api_key=api_key,
        model=os.getenv("DEEPSEEK_MODEL", "deepseek-chat"),
        timeout=timeout,
    )


def _call_openai_batch(prompt: str, timeout: int = 120) -> str:
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise RuntimeError("OPENAI_API_KEY not set")
    base_url = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    return _call_openai_compatible_batch(
        prompt=prompt,
        url=f"{base_url}/chat/completions",
        api_key=api_key,
        model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
        timeout=timeout,
    )


def _call_groq_batch(prompt: str, timeout: int = 120) -> str:
    api_key = os.getenv("GROQ_API_KEY")
    if not api_key:
        raise RuntimeError("GROQ_API_KEY not set")
    return _call_openai_compatible_batch(
        prompt=prompt,
        url="https://api.groq.com/openai/v1/chat/completions",
        api_key=api_key,
        model=os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile"),
        timeout=timeout,
    )


def _process_single_batch(batch_idx: int, batch: list[dict], base_prompt: str, total_batches: int,
                          cwd: Path, timeout: int, max_batch_attempts: int, env: dict[str, str] | None = None) -> list[dict]:
    # Checkpoint Cache: Resume seamlessly without re-running completed batches
    cache_dir = cwd / ".linguistic_batch_cache"
    cache_dir.mkdir(exist_ok=True)
    first_id = batch[0].get("id", f"idx{batch_idx}")
    last_id = batch[-1].get("id", f"idx{batch_idx}")

    # Strict content-hashed cache key (never fall back to unhashed legacy_cache_file which risks cross-chapter poisoning)
    content_sig = json.dumps([item.get("id", "") + ":" + item.get("text", "") for item in batch], ensure_ascii=False)
    content_hash = hashlib.sha256(content_sig.encode("utf-8")).hexdigest()[:12]
    cache_file = cache_dir / f"cache_{first_id}_{last_id}_{len(batch)}_{content_hash}.json"

    target_cache = cache_file if cache_file.is_file() else None
    if target_cache and target_cache.stat().st_size > 10:
        try:
            cached_data = json.loads(target_cache.read_text(encoding="utf-8"))
            verify_analysis(cached_data, batch)
            merged_cached = []
            for idx, c_item in enumerate(cached_data):
                if idx < len(batch) and batch[idx].get("id") == c_item.get("id"):
                    merged_cached.append({**batch[idx], **c_item})
                else:
                    merged_cached.append(c_item)
            return merged_cached
        except Exception:
            pass

    prompt = build_batch_prompt(base_prompt, batch, batch_idx, total_batches)
    last_error = ""

    active_env = os.environ if env is None else env
    default_model = active_env.get("READER_AGY_MODEL", "gemini-3.8-flash-low")
    env_fallbacks = active_env.get("READER_AGY_FALLBACK_MODELS", "").strip()
    if env_fallbacks:
        fallback_models = [m.strip() for m in env_fallbacks.split(",") if m.strip()]
        if default_model not in fallback_models:
            fallback_models.insert(0, default_model)
    else:
        fallback_models = [default_model]
        for cand in ("gemini-3.8-flash-low", "gemini-4-neon-low", "gemini-3.8-flash-medium"):
            if cand not in fallback_models:
                fallback_models.append(cand)
        if active_env.get("DEEPSEEK_API_KEY") and "deepseek" not in fallback_models:
            fallback_models.append("deepseek")
        if active_env.get("OPENAI_API_KEY") and "openai" not in fallback_models:
            fallback_models.append("openai")
        if active_env.get("GROQ_API_KEY") and "groq" not in fallback_models:
            fallback_models.append("groq")

    print_timeout = f"{max(int(timeout), 30)}s" if timeout < 120 else f"{int(timeout // 60)}m"
    if timeout % 60 != 0 and timeout >= 120:
        print_timeout = f"{timeout}s"

    attempt = 0
    while attempt < max_batch_attempts:
        attempt += 1
        model_name = fallback_models[(attempt - 1) % len(fallback_models)]
        base_cmd = ["agy"]
        if model_name and model_name not in ("deepseek", "openai", "groq"):
            base_cmd.extend(["--model", model_name])

        try:
            if model_name == "deepseek":
                raw_output = _call_deepseek_batch(prompt, timeout=timeout)
            elif model_name == "openai":
                raw_output = _call_openai_batch(prompt, timeout=timeout)
            elif model_name == "groq":
                raw_output = _call_groq_batch(prompt, timeout=timeout)
            else:
                if len(prompt) > 32768:
                    sys.stderr.write(f"⚠️ [AGY_WORKER] Warning: Batch {batch_idx + 1} prompt payload size ({len(prompt)} chars) nears argv limit.\n")
                completed = subprocess.run(
                    base_cmd + ["--output-format", "text", "--print-timeout", print_timeout, "--print", prompt],
                    cwd=str(cwd),
                    text=True,
                    capture_output=True,
                    timeout=timeout,
                )
                if completed.returncode != 0:
                    last_error = (completed.stderr or completed.stdout or "agy failed")[-4000:]
                    is_quota = "RESOURCE_EXHAUSTED" in last_error or "429" in last_error
                    import random
                    wait_sec = (min(30, 2 ** attempt) + random.uniform(0.5, 2.5)) if is_quota else min(2 * attempt, 6)
                    if is_quota:
                        sys.stderr.write(f"⚠️ [AGY_WORKER] Rate limit / quota exhausted on batch {batch_idx + 1} (model {model_name}). Backing off {wait_sec:.1f}s...\n")
                    time.sleep(wait_sec)
                    continue
                raw_output = completed.stdout

            batch_result = _json_from_output(raw_output)
            if not isinstance(batch_result, list):
                last_error = "LLM output must be a JSON list"
                time.sleep(1)
                continue

            returned_map = {
                item.get("id"): item
                for item in batch_result
                if isinstance(item, dict) and "id" in item
            }
            missing_items = [item for item in batch if item["id"] not in returned_map]

            # Auto-heal missing sentences via a targeted sub-query
            if missing_items and len(missing_items) <= 15:
                sub_prompt = build_batch_prompt(base_prompt, missing_items, 0, 1)
                try:
                    if model_name == "deepseek":
                        sub_raw = _call_deepseek_batch(sub_prompt, timeout=timeout)
                    else:
                        sub_completed = subprocess.run(
                            base_cmd + ["--output-format", "text", "--print-timeout", print_timeout, "--print", sub_prompt],
                            cwd=str(cwd),
                            text=True,
                            capture_output=True,
                            timeout=timeout,
                        )
                        sub_raw = sub_completed.stdout if sub_completed.returncode == 0 else ""
                    if sub_raw:
                        sub_result = _json_from_output(sub_raw)
                        if isinstance(sub_result, list):
                            for s_item in sub_result:
                                if isinstance(s_item, dict) and "id" in s_item:
                                    returned_map[s_item["id"]] = s_item
                except Exception as sub_exc:
                    sys.stderr.write(f"⚠️ [AGY_WORKER] Sub-query auto-heal failed: {sub_exc}\n")
                missing_items = [item for item in batch if item["id"] not in returned_map]

            if missing_items:
                last_error = (
                    f"agy returned {len(returned_map)} items, expected {len(batch)}; "
                    f"missed {len(missing_items)} items: {[m['id'] for m in missing_items]}"
                )
                time.sleep(1)
                continue

            ordered_batch = []
            for item in batch:
                rec = returned_map[item["id"]]
                if rec.get("text") != item.get("text") and can_reconcile_text(rec.get("text"), item.get("text")):
                    rec["text"] = item.get("text")
                # Structural Continuity Invariant: preserve canonical layout metadata
                # (elem_idx, is_heading, is_tabular, tag) from item into analysis record
                merged_rec = {**item, **rec}
                ordered_batch.append(merged_rec)
            verify_analysis(ordered_batch, batch)
            try:
                atomic_write_json(cache_file, ordered_batch)
            except Exception as write_err:
                sys.stderr.write(f"⚠️ [AGY_WORKER] Warning: Failed to persist batch cache {cache_file.name}: {write_err}\n")
            return ordered_batch
        except FileNotFoundError:
            api_backends = [m for m in ("deepseek", "openai", "groq") if m in fallback_models]
            if api_backends:
                fallback_models = api_backends
                attempt = 0
                continue
            raise RuntimeError(
                "No LLM backend available for linguistic analysis. "
                "Set DEEPSEEK_API_KEY, OPENAI_API_KEY, or GROQ_API_KEY, "
                "or run with --no-llm / --demo for an offline preview."
            )
        except subprocess.TimeoutExpired:
            last_error = f"agy timed out after {timeout}s on batch {batch_idx + 1} (model {model_name})"
            sys.stderr.write(f"⚠️ [AGY_WORKER] {last_error}\n")
            time.sleep(1)
            continue
        except Exception as exc:
            last_error = str(exc)
            time.sleep(2)

    raise RuntimeError(
        f"agy failed on batch {batch_idx + 1}/{total_batches} after {max_batch_attempts} attempts: {last_error}"
    )


def process_canonical_sentences(
    canonical_data: list[dict],
    base_prompt: str,
    cwd: Path,
    chunk_size: int = CHUNK_SIZE,
    timeout: int = 120,
    max_batch_attempts: int = 5,
    max_workers: int = 1,
    env: dict[str, str] | None = None,
) -> list[dict]:
    chunks = chunk_sentences(canonical_data, chunk_size=chunk_size)
    if not chunks:
        return []

    if max_workers <= 0:
        raise ValueError("max_workers must be positive")

    master_list: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(max_workers, len(chunks))) as executor:
        futures = [
            executor.submit(
                _process_single_batch,
                batch_idx, batch, base_prompt, len(chunks), cwd, timeout, max_batch_attempts, env
            )
            for batch_idx, batch in enumerate(chunks)
        ]
        for f in futures:
            master_list.extend(f.result())

    verify_analysis(master_list, canonical_data)
    return master_list


def main(environ: dict[str, str] | None = None) -> int:
    env = os.environ if environ is None else environ
    canonical_path = Path(env["READER_CANONICAL_PATH"])
    output_path = Path(env["READER_OUTPUT_PATH"])

    canonical_data = json.loads(canonical_path.read_text(encoding="utf-8"))
    if not isinstance(canonical_data, list):
        raise RuntimeError(f"canonical data at {canonical_path} must be a JSON list")

    base_prompt = PROMPT_PATH.read_text(encoding="utf-8")
    timeout = int(env.get("READER_BATCH_TIMEOUT", "120"))
    chunk_size = int(env.get("READER_LINGUISTIC_CHUNK_SIZE", str(CHUNK_SIZE)))
    max_attempts = int(env.get("READER_MAX_BATCH_ATTEMPTS", "5"))

    analyzed_data = process_canonical_sentences(
        canonical_data=canonical_data,
        base_prompt=base_prompt,
        cwd=canonical_path.parent,
        chunk_size=chunk_size,
        timeout=timeout,
        max_batch_attempts=max_attempts,
        max_workers=int(env.get("READER_LINGUISTIC_MAX_WORKERS", "1")),
        env=env,
    )

    atomic_write_json(output_path, analyzed_data)
    print(f"agy linguistic analysis written: {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
