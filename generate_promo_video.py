#!/usr/bin/env python3
"""Backwards-compatible entrypoint shim for generate_promo_video."""
import importlib.util
import runpy
import sys
from pathlib import Path

_SRC_DIR = Path(__file__).resolve().parent / "src" / "audiobook_pipeline"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

if __name__ == "__main__":
    runpy.run_path(str(_SRC_DIR / "generate_promo_video.py"), run_name="__main__")
else:
    _spec = importlib.util.spec_from_file_location(__name__, str(_SRC_DIR / "generate_promo_video.py"))
    _mod = importlib.util.module_from_spec(_spec)
    sys.modules[__name__] = _mod
    _spec.loader.exec_module(_mod)
