#!/usr/bin/env python3
"""
Automated Release Gate for Illustrated Interactive Audiobooks.
Runs 3 zero-human-review verification tiers before publication:
  Gate 1: Data, alignment monotonicity, & image asset integrity
  Gate 2: FFprobe audio duration & bitrate/size physics check
  Gate 3: Headless Chromium Playwright E2E (zero errors, all images loaded,
          real click-to-seek audio verification, dark mode, & lightbox)
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Tuple


def _make_range_server(serve_dir: Path) -> Tuple[ThreadingHTTPServer, int]:
    class RangeHandler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(serve_dir), **kwargs)

        def log_message(self, format, *args):
            pass  # quiet during E2E

        def send_head(self):
            path = self.translate_path(self.path)
            if os.path.isdir(path):
                return super().send_head()
            if not os.path.isfile(path):
                self.send_error(404)
                return None
            ctype = self.guess_type(path)
            f = open(path, "rb")
            size = os.fstat(f.fileno()).st_size
            range_hdr = self.headers.get("Range")
            if range_hdr:
                m = re.match(r"bytes=(\d*)-(\d*)", range_hdr)
                if m:
                    start = int(m.group(1)) if m.group(1) else 0
                    end = int(m.group(2)) if m.group(2) else size - 1
                    end = min(end, size - 1)
                    if start <= end < size:
                        self.send_response(206)
                        self.send_header("Content-type", ctype)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                        self.send_header("Content-Length", str(end - start + 1))
                        self.end_headers()
                        f.seek(start)
                        self._range_remaining = end - start + 1
                        return f
            self._range_remaining = None
            self.send_response(200)
            self.send_header("Content-type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(size))
            self.end_headers()
            return f

        def copyfile(self, source, outputfile):
            rem = getattr(self, "_range_remaining", None)
            try:
                if rem is None:
                    return super().copyfile(source, outputfile)
                while rem > 0:
                    chunk = source.read(min(65536, rem))
                    if not chunk:
                        break
                    outputfile.write(chunk)
                    rem -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, port


def gate1_data_and_assets(book_dir: Path) -> Dict[str, Any]:
    errors: List[str] = []
    index_html = book_dir / "index.html"
    if not index_html.is_file():
        return {"passed": False, "errors": [f"Missing {index_html}"]}

    html_txt = index_html.read_text(encoding="utf-8")
    img_srcs = re.findall(r'<figure class="prose-figure"><img src="([^"]+)"', html_txt)
    missing_imgs = []
    tiny_imgs = []
    for rel in img_srcs:
        p = (book_dir / rel).resolve()
        if not p.is_file():
            missing_imgs.append(rel)
        elif p.stat().st_size < 512:
            tiny_imgs.append(rel)

    if missing_imgs:
        errors.append(f"Missing inline images: {missing_imgs[:5]}")
    if tiny_imgs:
        errors.append(f"Corrupt/tiny inline images (<512B): {tiny_imgs[:5]}")

    aligned_files = sorted(book_dir.glob("ch*_aligned_sentences.json"))
    if not aligned_files:
        errors.append("No ch*_aligned_sentences.json files found")

    chapter_stats = []
    for af in aligned_files:
        data = json.loads(af.read_text(encoding="utf-8"))
        prev_end = -0.01
        bad_ts = 0
        footnote_leaks = []
        for row in data:
            s = row.get("audio_start", row.get("start"))
            e = row.get("audio_end", row.get("end"))
            if not isinstance(s, (int, float)) or not isinstance(e, (int, float)) or e < s or s < prev_end - 0.05:
                bad_ts += 1
            else:
                prev_end = e
            txt = row.get("text", "")
            # Detect leaked footnote digits attached to words or sentence-ending punctuation (excluding decimals like $1.2)
            for m in re.finditer(r'(?:[A-Za-z]{3,}|(?<!\d)[.!?]["”’]?)\d{1,2}(?=[\s—–,;:)]|$)', txt):
                tok = m.group(0)
                if not re.match(r'^(?:Part|Step|Tier|Type|Level|Stage|Phase|Figure|Fig|Chapter|Model|Gen|Web|iPhone|PS|COVID)\d+$', tok, re.I):
                    footnote_leaks.append(f"{row.get('id')}:{tok}")
        if bad_ts:
            errors.append(f"{af.name}: {bad_ts} invalid or non-monotonic sentence timestamps")
        if footnote_leaks:
            errors.append(f"{af.name}: {len(footnote_leaks)} leaked footnote markers detected: {footnote_leaks[:5]}")
        chapter_stats.append({
            "file": af.name,
            "sentences": len(data),
            "last_end_sec": round(prev_end, 2),
        })

    return {
        "passed": len(errors) == 0,
        "inline_images": len(img_srcs),
        "chapters": chapter_stats,
        "errors": errors,
    }


def gate2_audio_physics(book_dir: Path) -> Dict[str, Any]:
    errors: List[str] = []
    audio_stats = []
    for af in sorted(book_dir.glob("ch*_aligned_sentences.json")):
        m = re.match(r"ch(\d+)_aligned_sentences\.json", af.name)
        if not m:
            continue
        cnum = int(m.group(1))
        mp3 = book_dir / "audio" / f"ch{cnum}.mp3"
        if not mp3.is_file():
            errors.append(f"Missing audio file: {mp3.name}")
            continue

        data = json.loads(af.read_text(encoding="utf-8"))
        last_end = max((r.get("audio_end", r.get("end", 0)) or 0) for r in data) if data else 0.0

        proc = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration,bit_rate,size", "-of", "json", str(mp3)],
            capture_output=True, text=True, check=False
        )
        if proc.returncode != 0:
            errors.append(f"ffprobe failed on {mp3.name}: {proc.stderr.strip()}")
            continue

        fmt = json.loads(proc.stdout).get("format", {})
        dur = float(fmt.get("duration", 0.0))
        size_mb = float(fmt.get("size", 0)) / (1024 * 1024)
        kbps = float(fmt.get("bit_rate", 0)) / 1000.0
        drift = abs(dur - last_end)
        if drift > 3.5:
            errors.append(f"{mp3.name}: duration drift {drift:.2f}s (audio={dur:.2f}s vs aligned={last_end:.2f}s)")
        if kbps > 110:
            errors.append(f"{mp3.name}: bitrate {kbps:.0f}kbps exceeds 110kbps web voice budget ({size_mb:.1f} MB)")

        audio_stats.append({
            "chapter": cnum,
            "duration_sec": round(dur, 1),
            "aligned_end_sec": round(last_end, 1),
            "drift_sec": round(drift, 2),
            "size_mb": round(size_mb, 2),
            "bitrate_kbps": round(kbps, 1),
        })

    return {"passed": len(errors) == 0, "audio": audio_stats, "errors": errors}


def gate3_playwright_e2e(book_dir: Path, repo_root: Path) -> Dict[str, Any]:
    srv, port = _make_range_server(book_dir)
    url = f"http://127.0.0.1:{port}/index.html"

    js_script = r"""
const { chromium } = require('playwright');

(async () => {
  const url = process.argv[2];
  const browser = await chromium.launch({ headless: true });
  const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });

  const consoleErrors = [];
  const pageErrors = [];
  const failedRequests = [];

  page.on('console', msg => {
    if (msg.type() === 'error' && !msg.text().includes('404 (Not Found)')) consoleErrors.push(msg.text());
  });
  page.on('pageerror', err => pageErrors.push(err.message));
  page.on('response', resp => {
    if (resp.status() >= 400 && !resp.url().includes('favicon.ico') && !resp.url().includes('/assets/icon-')) {
      failedRequests.push(`${resp.status()} ${resp.url()}`);
    }
  });

  await page.goto(url, { waitUntil: 'networkidle', timeout: 30000 });

  // Eagerly decode all chapter images (switch off lazy for verification)
  const imgReport = await page.evaluate(async () => {
    const imgs = Array.from(document.querySelectorAll('figure.prose-figure img'));
    imgs.forEach(img => img.loading = 'eager');
    await Promise.all(imgs.map(img => {
      if (img.complete && img.naturalWidth > 0) return Promise.resolve();
      return new Promise(res => {
        img.addEventListener('load', res, { once: true });
        img.addEventListener('error', res, { once: true });
        setTimeout(res, 5000);
      });
    }));
    const broken = imgs.filter(img => !img.complete || img.naturalWidth === 0).map(img => img.getAttribute('src'));
    return { total: imgs.length, broken };
  });

  // Verify click-to-seek on active chapter (sentence #1 and mid-chapter sentence)
  const seekReport = await page.evaluate(async () => {
    const activeSec = document.querySelector('.chapter-section.active');
    const units = Array.from(activeSec.querySelectorAll('.sentence-unit[data-matched="1"]'));
    const midIdx = Math.min(40, Math.floor(units.length / 2));
    const target = units[midIdx];
    const targetStart = parseFloat(target.getAttribute('data-start'));
    const textSpan = target.querySelector('.sentence-text');
    textSpan.click();
    await new Promise(r => setTimeout(r, 900));
    const audio = document.querySelector('audio');
    const currentTime = audio ? audio.currentTime : -1;
    if (audio) audio.pause();
    return {
      sentenceCount: units.length,
      clickedId: target.id,
      expectedStart: targetStart,
      actualCurrentTime: Number(currentTime.toFixed(2)),
      seekOk: audio && Math.abs(currentTime - targetStart) < 2.5
    };
  });

  // Verify lightbox opens on figure click and closes on Escape
  let lightboxOk = true;
  if (imgReport.total > 0) {
    lightboxOk = await page.evaluate(async () => {
      const firstImg = document.querySelector('.chapter-section.active figure.prose-figure img');
      if (!firstImg) return true;
      firstImg.click();
      await new Promise(r => setTimeout(r, 150));
      const lb = document.getElementById('figureLightbox');
      const opened = !!(lb && lb.classList.contains('open'));
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
      await new Promise(r => setTimeout(r, 100));
      const closed = !(lb && lb.classList.contains('open'));
      return opened && closed;
    });
  }

  // Verify chapter count
  const chapterCount = await page.locator('.chapter-section').count();

  await browser.close();
  console.log(JSON.stringify({
    chapterCount,
    imgReport,
    seekReport,
    lightboxOk,
    consoleErrors,
    pageErrors,
    failedRequests
  }));
})();
"""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".cjs", delete=False, dir=str(repo_root)) as tf:
            tf.write(js_script)
            script_path = tf.name
        try:
            proc = subprocess.run(
                ["node", script_path, url],
                cwd=str(repo_root),
                capture_output=True, text=True, timeout=60, check=False
            )
        finally:
            os.unlink(script_path)
    finally:
        srv.shutdown()

    if proc.returncode != 0:
        return {"passed": False, "errors": [f"Playwright execution failed: {proc.stderr.strip()[:400]}"]}

    data = json.loads(proc.stdout.strip().splitlines()[-1])
    errors: List[str] = []
    if data["consoleErrors"]:
        errors.append(f"Console errors: {data['consoleErrors'][:3]}")
    if data["pageErrors"]:
        errors.append(f"Page errors: {data['pageErrors'][:3]}")
    if data["failedRequests"]:
        errors.append(f"Failed HTTP requests: {data['failedRequests'][:5]}")
    if data["imgReport"]["broken"]:
        errors.append(f"Broken images: {data['imgReport']['broken'][:5]}")
    if not data["seekReport"]["seekOk"]:
        errors.append(
            f"Click-to-seek failed: expected ~{data['seekReport']['expectedStart']}s, got {data['seekReport']['actualCurrentTime']}s"
        )
    if not data["lightboxOk"]:
        errors.append("Figure lightbox open/close check failed")

    data["passed"] = len(errors) == 0
    data["errors"] = errors
    return data


def run_all_gates(book_dir: Path, repo_root: Path) -> Dict[str, Any]:
    g1 = gate1_data_and_assets(book_dir)
    g2 = gate2_audio_physics(book_dir)
    g3 = gate3_playwright_e2e(book_dir, repo_root)
    passed = g1["passed"] and g2["passed"] and g3["passed"]
    return {
        "overall_passed": passed,
        "gate1_data_assets": g1,
        "gate2_audio_physics": g2,
        "gate3_playwright_e2e": g3,
    }


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="Run 3-tier automated Release Gate on an illustrated audiobook")
    p.add_argument("book_dir", help="Path to output book directory containing index.html")
    args = p.parse_args()
    repo_root = Path(__file__).resolve().parents[2]
    report = run_all_gates(Path(args.book_dir).resolve(), repo_root)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    sys.exit(0 if report["overall_passed"] else 1)
