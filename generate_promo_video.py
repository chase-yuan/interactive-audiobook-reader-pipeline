#!/usr/bin/env python3
"""Backwards-compatible entrypoint shim for generate_promo_video."""
import runpy
import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src" / "audiobook_pipeline"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

if __name__ == "__main__":
    runpy.run_path(str(_SRC_DIR / "generate_promo_video.py"), run_name="__main__")
