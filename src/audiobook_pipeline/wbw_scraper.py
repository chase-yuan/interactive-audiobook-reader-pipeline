#!/usr/bin/env python3
"""
Wait But Why Article Scraper & Illustrated Chapter Builder.
Extracts ordered prose paragraphs, headings, and localized WebP inline figures
anchored to exact paragraph indices (elem_idx) for interactive-audiobook-reader-pipeline.
"""

import io
import json
import re
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from bs4 import BeautifulSoup, Comment, NavigableString, Tag
from PIL import Image

UA = "Mozilla/5.0"

BLOCK_TAGS = {"p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "div", "figure"}
HEADING_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6"}

# Patterns that indicate trailing promo/boilerplate on Wait But Why
STOP_MARKERS = (
    "subscribe to wait but why",
    "if you liked this post, you might also like",
    "if you like wait but why",
    "to support wait but why",
    "support wait but why on patreon",
    "get new posts by email",
    "<div id=",
)
SKIP_PARAGRAPH_PREFIXES = (
    "pdf: if you want to print this post",
    "pdf: we made a fancy pdf",
    "note: if you want to print this post",
    "1) pdf and ebook options:",
    "2) an audio version",
    "3) extra big thanks to our patreon",
    "posters you can get the poster",
    "_______",
)


def _fetch_bytes(url: str, timeout: int = 20) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _clean_text(text: str) -> str:
    # Normalize whitespace and smart quotes/dashes gently
    text = text.replace("\xa0", " ")
    text = re.sub(r"\s+", " ", text).strip()
    # Remove trailing footnote markers like "[1]" or " [12]"
    text = re.sub(r"\s*\[\d+\]", "", text)
    return text.strip()


def _split_sentences(paragraph: str) -> List[str]:
    """Split a clean prose paragraph into natural sentences while protecting abbreviations."""
    protected = paragraph
    abbrevs = [
        "Mr.", "Mrs.", "Ms.", "Dr.", "Prof.", "Sr.", "Jr.", "St.",
        "vs.", "etc.", "e.g.", "i.e.", "U.S.", "U.K.", "Ph.D.", "No.",
    ]
    for abb in abbrevs:
        protected = protected.replace(abb, abb.replace(".", "§DOT§"))
    # Protect decimal numbers and ellipsis
    protected = re.sub(r"(\d)\.(\d)", r"\1§DOT§\2", protected)
    protected = protected.replace("...", "§ELLIP§")

    parts = re.split(r'(?<=[.!?])\s+(?=[A-Z0-9“"‘\'(\[])|(?<=[.!?]["”’\')\]])\s+(?=[A-Z0-9“"‘\'(\[])', protected)
    out = []
    for p in parts:
        s = p.replace("§DOT§", ".").replace("§ELLIP§", "...").strip()
        if s:
            out.append(s)
    return out or [paragraph]


def _extract_img_url(img_tag: Tag) -> Optional[str]:
    for attr in ("data-src", "data-lazy-src", "src"):
        val = (img_tag.get(attr) or "").strip()
        if val and not val.startswith("data:"):
            if val.startswith("//"):
                val = "https:" + val
            return val
    return None


def _is_content_image(url: str) -> bool:
    low = url.lower()
    if "waitbutwhy.com/wp-content/uploads" not in low and "wp-content/uploads" not in low:
        return False
    # Skip site logos, icons, share buttons, patreon banners
    skip_tokens = ("logo", "favicon", "patreon", "twitter", "facebook", "share", "avatar", "gravatar", "pdf-button", "get-the-pdf", "get-the-ebook", "buy-the-pdf")
    if any(tok in low for tok in skip_tokens):
        return False
    return True


def _walk_entry_nodes(root: Tag) -> List[Dict[str, Any]]:
    """
    Walk WordPress entry-content in document order, handling unclosed <p> tags
    and nested blocks to produce a flat ordered sequence of text/heading/image items.
    """
    items: List[Dict[str, Any]] = []
    inline_buf: List[str] = []

    def flush_inline(is_heading: bool = False):
        raw = "".join(inline_buf)
        inline_buf.clear()
        cleaned = _clean_text(raw)
        if not cleaned:
            return
        low = cleaned.lower()
        if any(low.startswith(pref) for pref in SKIP_PARAGRAPH_PREFIXES):
            return
        if re.fullmatch(r"[_\-–—•*.\s]{3,}", cleaned):
            items.append({"type": "divider", "text": "* * *"})
            return
        items.append({"type": "heading" if is_heading else "paragraph", "text": cleaned})

    def visit(node: Any, in_heading: bool = False):
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            inline_buf.append(str(node))
            return
        if not isinstance(node, Tag):
            return

        name = node.name.lower()
        # Skip scripts, styles, footnote popups, share bars, forms
        if name in {"script", "style", "noscript", "form", "iframe", "svg"}:
            return
        cls_str = " ".join(node.get("class") or []).lower()
        if any(bad in cls_str for bad in ("sharedaddy", "jp-relatedposts", "wbw-share", "newsletter", "subscribe", "footnote-tooltip", "easy-footnote-single", "footnotes", "su-note")):
            return
        # Skip Wait But Why / WordPress footnote links (<a rel="footnote" href="#footnote-...">5</a>)
        rel_val = " ".join(node.get("rel") or []).lower() if isinstance(node.get("rel"), list) else str(node.get("rel") or "").lower()
        href_val = str(node.get("href") or "").lower()
        node_id = str(node.get("id") or "").lower()
        if "footnote" in rel_val or href_val.startswith("#footnote") or href_val.startswith("#fn") or node_id.startswith("note-"):
            return
        # Skip superscript footnote links (e.g. <sup><a>1</a></sup> or <span class="easy-footnote">)
        if name == "sup" or "easy-footnote" in cls_str or "footnote" in cls_str:
            txt = node.get_text("", strip=True)
            if re.fullmatch(r"\[?\d+\]?", txt):
                return

        if name == "img":
            flush_inline(is_heading=in_heading)
            src = _extract_img_url(node)
            if src and _is_content_image(src):
                alt = _clean_text(node.get("alt") or "")
                items.append({"type": "image", "url": src, "alt": alt})
            return

        if name == "br":
            inline_buf.append(" ")
            return

        if name in HEADING_TAGS:
            flush_inline(is_heading=in_heading)
            for child in node.children:
                visit(child, in_heading=True)
            flush_inline(is_heading=True)
            return

        if name in BLOCK_TAGS:
            flush_inline(is_heading=in_heading)
            for child in node.children:
                visit(child, in_heading=in_heading)
            flush_inline(is_heading=in_heading)
            return

        # Inline tags (a, em, strong, span, b, i, etc.)
        for child in node.children:
            visit(child, in_heading=in_heading)

    for child in root.children:
        visit(child, in_heading=False)
    flush_inline(is_heading=False)

    # Trim trailing promo/boilerplate or raw URL Sources bibliography if encountered
    trimmed: List[Dict[str, Any]] = []
    for it in items:
        if it["type"] in ("paragraph", "heading"):
            low = it["text"].lower().strip()
            if any(m in low for m in STOP_MARKERS) or low in {"sources", "sources:"}:
                break
        trimmed.append(it)

    # Promote short standalone bold-like section titles that WBW puts in <p> (optional gentle heuristic)
    return trimmed


def _download_as_webp(url: str, dest_path: Path, max_width: int = 1200) -> bool:
    try:
        if dest_path.is_file() and dest_path.stat().st_size > 512:
            return True
        raw = _fetch_bytes(url, timeout=20)
        with Image.open(io.BytesIO(raw)) as im:
            # Preserve transparency if RGBA/LA/P with alpha, else RGB
            if im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info):
                im = im.convert("RGBA")
            else:
                im = im.convert("RGB")
            if im.width > max_width:
                ratio = max_width / float(im.width)
                im = im.resize((max_width, max(1, int(im.height * ratio))), Image.Resampling.LANCZOS)
            if im.height > 15500:
                ratio = 15500 / float(im.height)
                im = im.resize((max(1, int(im.width * ratio)), 15500), Image.Resampling.LANCZOS)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            im.save(dest_path, format="WEBP", quality=82, method=4)
        return True
    except Exception as e:
        print(f"[wbw_scraper] Image download warning ({url}): {e}")
        return False


def scrape_wbw_article(
    url: str,
    chapter_num: int,
    work_dir: Path,
    images_rel_dir: str = "images",
    max_workers: int = 10,
) -> Dict[str, Any]:
    """
    Scrape a Wait But Why article into:
      - ch{N}_canonical_sentences.json (with elem_idx + after_figures metadata)
      - localized WebP images under work_dir / images_rel_dir /
      - returns summary dict with title, canonical_path, figures_path, stats.
    """
    html_bytes = _fetch_bytes(url, timeout=20)
    html_text = html_bytes.decode("utf-8", errors="replace")
    try:
        soup = BeautifulSoup(html_text, "html5lib")
    except Exception:
        soup = BeautifulSoup(html_text, "html.parser")

    # Title
    h1 = soup.find("h1")
    title = _clean_text(h1.get_text(" ", strip=True)) if h1 else ""
    if not title and soup.title:
        title = _clean_text(soup.title.get_text(" ", strip=True).split("—")[0])

    entry = soup.find("div", class_="entry-content")
    if not entry:
        raise RuntimeError(f"Could not locate div.entry-content on {url}")

    items = _walk_entry_nodes(entry)

    # Deduplicate consecutive identical images and prepare download list
    work_dir = Path(work_dir).resolve()
    images_dir = work_dir / images_rel_dir
    images_dir.mkdir(parents=True, exist_ok=True)

    img_tasks: List[Tuple[int, str, Path, str]] = []
    fig_counter = 0
    for idx, it in enumerate(items):
        if it["type"] == "image":
            fig_counter += 1
            fname = f"ch{chapter_num}_fig_{fig_counter:03d}.webp"
            dest = images_dir / fname
            rel_src = f"{images_rel_dir}/{fname}"
            it["rel_src"] = rel_src
            img_tasks.append((idx, it["url"], dest, rel_src))

    ok_map: Dict[int, bool] = {}
    if img_tasks:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futs = {pool.submit(_download_as_webp, u, p): i for i, u, p, _ in img_tasks}
            for fut in as_completed(futs):
                ok_map[futs[fut]] = fut.result()

    # Build canonical_sentences + figures_by_elem_idx
    canonical: List[Dict[str, Any]] = []
    figures_by_elem: Dict[int, List[Dict[str, str]]] = {}

    elem_idx = 0
    sent_counter = 0
    last_elem_idx = -1

    for idx, it in enumerate(items):
        t = it["type"]
        if t == "image":
            if ok_map.get(idx, False):
                figures_by_elem.setdefault(last_elem_idx, []).append({
                    "src": it["rel_src"],
                    "alt": it.get("alt", ""),
                })
            continue

        if t == "divider":
            elem_idx += 1
            sent_counter += 1
            canonical.append({
                "id": f"s{sent_counter:04d}",
                "text": "* * *",
                "elem_idx": elem_idx,
                "is_heading": False,
            })
            last_elem_idx = elem_idx
            continue

        if t == "heading":
            elem_idx += 1
            sent_counter += 1
            canonical.append({
                "id": f"s{sent_counter:04d}",
                "text": it["text"],
                "elem_idx": elem_idx,
                "is_heading": True,
            })
            last_elem_idx = elem_idx
            continue

        if t == "paragraph":
            elem_idx += 1
            sents = _split_sentences(it["text"])
            for s_txt in sents:
                sent_counter += 1
                canonical.append({
                    "id": f"s{sent_counter:04d}",
                    "text": s_txt,
                    "elem_idx": elem_idx,
                    "is_heading": False,
                })
            last_elem_idx = elem_idx

    canonical_path = work_dir / f"ch{chapter_num}_canonical_sentences.json"
    figures_path = work_dir / f"ch{chapter_num}_figures.json"

    canonical_path.write_text(json.dumps(canonical, ensure_ascii=False, indent=2), encoding="utf-8")
    # JSON keys must be strings
    figures_json = {str(k): v for k, v in figures_by_elem.items()}
    figures_path.write_text(json.dumps(figures_json, ensure_ascii=False, indent=2), encoding="utf-8")

    total_words = sum(len(s["text"].split()) for s in canonical)
    total_figs = sum(len(v) for v in figures_by_elem.values())

    return {
        "title": title,
        "url": url,
        "chapter_num": chapter_num,
        "canonical_path": str(canonical_path),
        "figures_path": str(figures_path),
        "sentences": len(canonical),
        "paragraphs": elem_idx,
        "words": total_words,
        "figures_downloaded": total_figs,
        "figures_attempted": len(img_tasks),
    }


if __name__ == "__main__":
    import argparse
    p = argparse.ArgumentParser(description="Scrape Wait But Why article with localized WebP figures")
    p.add_argument("url")
    p.add_argument("--chapter", type=int, default=1)
    p.add_argument("--out-dir", required=True)
    args = p.parse_args()
    res = scrape_wbw_article(args.url, args.chapter, Path(args.out_dir))
    print(json.dumps(res, ensure_ascii=False, indent=2))
