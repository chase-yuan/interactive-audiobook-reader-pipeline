# Interactive Audiobook Reader Pipeline

<p align="center">
  <b>Compile any EPUB, audiobook, or long-form illustrated blog into an offline, single-file Apple Books-grade interactive reader with word-level Whisper sync, shadow typing, and CEFR vocabulary cards.</b>
</p>

<p align="center">
  <a href="README.md"><b>English</b></a> | <a href="docs/README_ZH.md">简体中文</a>
</p>

<p align="center">
  <a href="https://audiblelibrary.online/books/the-psychology-of-money/"><img src="https://img.shields.io/badge/Live%20Demo-audiblelibrary.online-4338ca?style=flat-square" alt="Live Demo"></a>
  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.9%2B-0284c7?style=flat-square" alt="Python 3.9+"></a>
  <a href="https://github.com/ml-explore/mlx"><img src="https://img.shields.io/badge/Engine-MLX%20Whisper%20%2F%20Groq-0f172a?style=flat-square" alt="Engine"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-10b981?style=flat-square" alt="License"></a>
</p>

![Interactive Bilingual Reader Demo](docs/images/demo_interactive_flow_v2.gif)

> **Live Demos:** Open [The Psychology of Money](https://audiblelibrary.online/books/the-psychology-of-money/) (EPUB + Studio Audio) or [Wait But Why: The Essential Essays](https://audiblelibrary.online/books/wait-but-why/) (Illustrated Blog → Audiobook) in any modern browser — zero installation required.

---

## 30-Second Quickstart

```bash
git clone https://github.com/chase-yuan/interactive-audiobook-reader-pipeline.git
cd interactive-audiobook-reader-pipeline
pip install -e .

# Run zero-config offline demo (The Art of War, < 1s)
python3 universal_runner.py --demo
```

To enable **AI bilingual translations & CEFR vocabulary cards**, export any standard LLM API key:

```bash
export DEEPSEEK_API_KEY="sk-..."   # or OPENAI_API_KEY / GROQ_API_KEY
python3 universal_runner.py /path/to/book.epub --text-only
```

---

## Core Features

- **Word-Level Acoustic Sync:** Sub-millisecond karaoke highlighting aligned via Apple Silicon MLX Whisper or Groq Cloud Whisper.
- **On-Demand Bilingual & CEFR Cards:** Pure English by default; click any sentence for idiomatic translation, IPA phonetics, and C1/C2 vocabulary notes.
- **Interactive Shadow Typing (`K`):** Full-keyboard sentence typing with mechanical sound packs and zero layout shift (`CLS = 0`).
- **Single-Sentence Focus Cabin (`P`):** Distraction-free card view with step-zoom typography, repetition loops, and Light / Sepia / Dark OLED themes.
- **Illustrated Blog → Interactive Audiobook:** Turn long-form author blogs (e.g. *Wait But Why*) into anthology audiobooks with DOM-level footnote/boilerplate stripping, localized WebP figure anchoring, dark-mode illustration framing, neural TTS narration, and a 3-layer `illustrated_release_gate`.
- **Single-File Offline HTML:** Compiles to a self-contained HTML reader with zero runtime server or database dependencies.

---

## Operational Modes

### 1. Text-Only Bilingual Reader (`--text-only`)
```bash
python3 universal_runner.py /path/to/book.epub --text-only --concurrency 8
# Offline English-only without LLM API key:
python3 universal_runner.py /path/to/book.epub --text-only --no-llm
```

### 2. Studio Audiobook Alignment (`--audio-dir`)
```bash
pip install -e ".[acoustic]"   # macOS Apple Silicon MLX Whisper (or set GROQ_API_KEY)
python3 universal_runner.py /path/to/book.epub --audio-dir /path/to/audio --concurrency 8
```

### 3. Autonomous Neural TTS (`--auto-voice`)
```bash
pip install -e ".[tts]"        # requires ffmpeg
python3 universal_runner.py /path/to/book.epub --auto-voice am_adam --tts-engine edge
```

### 4. Illustrated Blog / Long-Form Essay → Audiobook (`wbw_scraper` + `illustrated_release_gate`)
```bash
pip install -e ".[blog,tts]"   # beautifulsoup4, Pillow, edge-tts
# Scrape & localize blog prose + WebP illustrations, synthesize narration, and verify via 3-layer gate:
python3 -m audiobook_pipeline.wbw_scraper --help
python3 -m audiobook_pipeline.illustrated_release_gate --help
```

---

## Requirements & Documentation

- **Python:** 3.9+ (`ffmpeg` required for audio/TTS modes; macOS 13+ Apple Silicon for local `mlx-whisper`).
- **Docs:** [Quality Standard](docs/QUALITY_STANDARD.md) · [Specification](docs/SPECIFICATION.md) · [中文文档](docs/README_ZH.md)
- **Tests:** `python3 -m unittest discover -s tests -t .`
- **License:** [MIT](LICENSE)
