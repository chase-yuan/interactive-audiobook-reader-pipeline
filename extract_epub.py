"""
Module: extract_epub.py
Description: Unabridged 1-Sentence-1-Card EPUB Sentence Extractor with abbreviation and parenthetical protection.
"""

from __future__ import annotations

import zipfile
import re
import json
from pathlib import PurePosixPath
from html.parser import HTMLParser
from artifact_io import atomic_write_json

ABBR_TITLES = [
    "Mr", "Mrs", "Ms", "Dr", "Prof", "Sr", "Jr", "Rev", "Hon", "Gen", "Col", "Maj", "Capt", "Lt", "Sgt", "Cpl", "Pvt",
    "Gov", "Sen", "Rep", "Pres", "Sec", "Amb", "Insp", "Det", "St", "Mt", "Ft", "Mme", "Mlle", "Esq", "Ph.D", "M.D", "B.A", "M.A",
    "Jan", "Feb", "Mar", "Apr", "Aug", "Sept", "Oct", "Nov", "Dec"
]

def strip_footnote_residues(text: str) -> str:
    """Strip academic footnote / endnote citation residues and OCR line-wrap artifacts.
    
    1. Curly-brace references e.g. {7}, {8}, {114}, {x}, {viii}
    2. Attached bracket footnote citations e.g. 'word[1]', 'end.[23]'
    3. Broken PDF/OCR line-wrap hyphens e.g. 'pref- erentially' -> 'preferentially'
    4. Stray spaces before punctuation e.g. 'Homo sapiens ,' -> 'Homo sapiens,'
    """
    if not text:
        return ""
    # Strip curly-brace references (both numeric citations {7} and Roman numeral footnotes {x}, {viii})
    text = re.sub(r'\{[a-zA-Z0-9ivxlcdm]+\}', '', text)
    # Strip bracket footnote numbers attached to words or punctuation: e.g. word[1], 'sentence.[23]'
    text = re.sub(r'(?<=[a-zA-Z0-9\.,!?;:\'\"”’])\[[0-9]+\]', '', text)
    # Heal PDF/OCR line-wrap hyphens (e.g. 'pref- erentially', 'Command- ments') while preserving suspended compounds ('self- and')
    _COMPOUND_CONNECTORS = {"and", "or", "to", "of", "in", "on", "for", "with", "as", "by", "at"}
    text = re.sub(
        r'\b([a-zA-Z]{3,})-\s+([a-z]{2,})\b',
        lambda m: m.group(0) if m.group(2) in _COMPOUND_CONNECTORS else f"{m.group(1)}{m.group(2)}",
        text,
    )
    # Remove stray space before comma/semicolon/colon (e.g. 'Homo sapiens ,')
    text = re.sub(r'\s+([,;:])', r'\1', text)
    # Collapse multiple spaces
    text = re.sub(r'[ \t]+', ' ', text)
    return text.strip()


def is_print_instruction_noise(text: str) -> bool:
    """
    Detect non-narrated print-only survey prompts, layout bracket instructions,
    or survey choice percentage indicators.
    e.g. '(The percentage of people choosing each option is shown in brackets.)'
    """
    clean = text.strip()
    return bool(re.match(
        r"^\s*[\(\[]\s*(?:the\s+)?(?:percentage|proportion|number|results?|fractions?|options?)\b.*[\)\]]$",
        clean,
        re.IGNORECASE,
    ))

def split_into_atomic_sentences(text: str, footnote_map: dict[str, str] | None = None, return_metadata: bool = False):
    protected = strip_footnote_residues(text)
    # 1. Protect titles, honorifics, and months with trailing dot
    for title in ABBR_TITLES:
        safe_key = f"__ABBR_{title.replace('.', '_')}__"
        protected = re.sub(rf"\b{re.escape(title)}\.", safe_key, protected)

    # 2. Protect single capital initials (e.g. "J. Elon Haldeman", "W. E. B. Du Bois", "J. K. Rowling")
    protected = re.sub(r"\b([A-Z])\.", r"\1__INITIAL_DOT__", protected)

    # 2.5. Protect enumeration prefixes (e.g. "1. ", "2. ", "a. ", "b. ", "10. ") at start of text or after whitespace/grouping
    protected = re.sub(r"(^|[\s\(\[\{])(\d{1,2}|[a-zA-Z])\.(?=\s+[\"\'“‘\(]?[A-Z0-9])", r"\1\2__ENUM_DOT__", protected)

    # 3. Protect decimal numbers (e.g. 3.14, 10.5)
    protected = re.sub(r"(\d+)\.(\d+)", r"\1__NUM_DOT__\2", protected)

    # 4. Protect common latin and reference shorthand ONLY when not followed by a sentence break
    protected = re.sub(
        r"\b(e\.g|i\.e|vs|etc|al|fig|figs|pp|vol|vols|no|nos|ch|sec|ed|eds|ibid|cf|ca)\.(?!\s+(?:[\"\'“‘\(]?[A-Z0-9]|__ABBR_))",
        r"__\1_DOT__",
        protected,
        flags=re.IGNORECASE,
    )

    # 5. Protect a.m./p.m. ONLY when inside a sentence (not followed by a capital letter / abbreviation placeholder)
    protected = re.sub(r"\b(a\.m|p\.m)\.(?!\s+(?:[\"\'“‘\(]?[A-Z0-9]|__ABBR_))", r"__\1_DOT__", protected, flags=re.IGNORECASE)

    # Split pattern for terminal punctuation + quotes/parens/footnote asterisks + space + (capital OR abbreviation placeholder)
    pattern = re.compile(r"((?:__ATTACH_NOTE_[\w-]+__\s*)?[.!?]+[\"\'”’\)\*]*(?:\s*__ATTACH_NOTE_[\w-]+__)?)\s+(?=[\"\'“‘\(]?(?:[A-Z0-9]|__ABBR_))")
    tokens = pattern.split(protected)
    sentences = []

    i = 0
    while i < len(tokens):
        part = tokens[i]
        if i + 1 < len(tokens):
            part += tokens[i + 1]
            i += 2
        else:
            i += 1
        part = part.strip()
        if not part:
            continue

        # Extract pending substantive footnotes attached to this sentence
        pending_notes = []
        def _note_extract(m):
            fid = m.group(1)
            if footnote_map and fid in footnote_map:
                pending_notes.append(footnote_map[fid])
            return ""

        part = re.sub(r'__ATTACH_NOTE_([\w-]+)__', _note_extract, part)

        # Restore titles
        for title in ABBR_TITLES:
            safe_key = f"__ABBR_{title.replace('.', '_')}__"
            part = part.replace(safe_key, f"{title}.")

        part = part.replace("__INITIAL_DOT__", ".")
        part = part.replace("__ENUM_DOT__", ".")
        part = part.replace("__NUM_DOT__", ".")
        part = re.sub(r"__([a-zA-Z\._]+)_DOT__", lambda m: m.group(1).replace("_", ".") + ".", part)
        part = strip_footnote_residues(part)
        part = re.sub(r"[ \t]+", " ", part).strip()

        # Omit print survey instruction text
        if is_print_instruction_noise(part):
            part = ""

        if part:
            sentences.append({"text": part, "is_footnote": False} if return_metadata else part)

        for note in pending_notes:
            for ns in split_into_atomic_sentences(note, footnote_map=None, return_metadata=False):
                if ns:
                    sentences.append({"text": ns, "is_footnote": True} if return_metadata else ns)

    return sentences

class ChapterParser(HTMLParser):
    BLOCK_TAGS = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote", "div", "tr", "th", "td"}

    def __init__(self):
        super().__init__()
        self.elements = []
        self.stack = []  # list of (tag, attrs_dict, text_chunks)
        self.ignored_tags = []
        self.table_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        cls = attrs_dict.get("class", "").lower()
        elem_id = attrs_dict.get("id", "").lower()
        epub_type = attrs_dict.get("epub:type", "").lower()

        if tag in ("table", "thead", "tbody", "tfoot"):
            self.table_depth += 1

        is_footnote_or_noise = (
            tag in ("sup", "sub")
            or any(w in cls.split() or w == cls for w in ["caption", "photocredit", "photo-credit", "illustr", "pagebreak", "footnote", "noteref", "endnote", "fn-ref", "fn_ref", "fn"])
            or any(w in cls for w in ["caption", "photocredit", "photo-credit", "illustr", "pagebreak", "footnote", "noteref", "endnote", "fn-ref", "fn_ref"])
            or elem_id.startswith("page_")
            or elem_id.startswith("page-")
            or elem_id.startswith("fn")
            or elem_id.startswith("footnote")
            or elem_id.startswith("ft-")
            or epub_type in ("pagebreak", "noteref", "footnote", "endnote", "biblioentry")
            or any(w in epub_type for w in ["footnote", "noteref", "endnote"])
        )

        if (
            self.ignored_tags
            or tag in ["figure", "figcaption"]
            or is_footnote_or_noise
        ):
            self.ignored_tags.append(tag)
            return

        if tag == "img":
            return

        if tag == "br":
            if self.stack:
                self.stack[-1][2].append(" ")
            return

        if tag in self.BLOCK_TAGS:
            # If we are already inside a block tag and have accumulated text, flush it before nesting subblock
            if self.stack and self.stack[-1][2]:
                text = "".join(self.stack[-1][2]).strip()
                if text:
                    parent_tag, parent_attrs, _ = self.stack[-1]
                    p_cls = parent_attrs.get("class", "").lower()
                    is_tab = self.table_depth > 0 or parent_tag in ("table", "tr", "th", "td") or any(w in p_cls for w in ["table", "tabular"])
                    self.elements.append({
                        "tag": parent_tag,
                        "class": parent_attrs.get("class", ""),
                        "text": re.sub(r"\s+", " ", text),
                        "is_tabular": is_tab,
                    })
                self.stack[-1][2].clear()

            self.stack.append((tag, attrs_dict, []))

    def handle_endtag(self, tag):
        if tag in ("table", "thead", "tbody", "tfoot"):
            self.table_depth = max(0, self.table_depth - 1)

        if self.ignored_tags:
            if tag == self.ignored_tags[-1]:
                self.ignored_tags.pop()
            return

        if self.stack and tag == self.stack[-1][0]:
            popped_tag, popped_attrs, text_chunks = self.stack.pop()
            text = "".join(text_chunks).strip()
            if text:
                p_cls = popped_attrs.get("class", "").lower()
                is_tab = self.table_depth > 0 or popped_tag in ("table", "tr", "th", "td") or any(w in p_cls for w in ["table", "tabular"])
                self.elements.append({
                    "tag": popped_tag,
                    "class": popped_attrs.get("class", ""),
                    "text": re.sub(r"\s+", " ", text),
                    "is_tabular": is_tab,
                })

    def handle_data(self, data):
        if self.stack and not self.ignored_tags:
            self.stack[-1][2].append(data)


def is_publisher_promo_element(el: dict) -> bool:
    """Detect third-party eBook aggregator promotional headers, footers, and license boilerplate."""
    txt = el.get("text", "").strip().lower()
    promo_markers = [
        "www.globalgreyebooks.com",
        "global grey ebooks",
        "produced by global grey",
        "end of the project gutenberg",
        "project gutenberg license",
        "distributed by standard ebooks",
        "download more free ebooks at",
    ]
    return any(marker in txt for marker in promo_markers)


def is_title_text(txt: str) -> bool:
    if not txt:
        return False
    words = [w for w in re.findall(r"[a-zA-Z0-9'’]+", txt)]
    if not words or len(words) > 12:
        return False
    if re.search(r"[.!?…]$", txt.strip()):
        return False
    if re.search(r"-\s*$", txt.strip()):
        return False
    if txt.startswith(("Part ", "Chapter ", "Section ", "Appendix ", "Preface ", "Introduction ", "Book ", "Prologue", "Epilogue", "Table ", "Figure ")):
        return True
    minor_words = {
        "a", "an", "the", "and", "but", "or", "for", "nor", "on", "in", "at",
        "to", "from", "by", "with", "of", "off", "out", "as", "into", "over",
        "up", "down", "vs", "versus", "v"
    }
    _SENTENCE_STARTERS = {
        "however", "therefore", "moreover", "furthermore", "meanwhile",
        "nevertheless", "instead", "consequently", "thus", "if", "when",
        "although"
    }
    if len(words) == 1 and words[0].lower() in _SENTENCE_STARTERS:
        return False
    cap_count = 0
    significant_count = 0
    for w in words:
        if w.lower() in minor_words:
            continue
        significant_count += 1
        if w[0].isupper():
            cap_count += 1
    if significant_count > 0 and cap_count == significant_count:
        return True
    if txt.isupper():
        return True
    return False


def is_heading_element(el: dict) -> bool:
    tag = el.get("tag", "").lower()
    if tag.startswith("h") and len(tag) <= 2 and tag[1:].isdigit():
        return True
    if tag in ("header", "hgroup"):
        return True
    role = el.get("role", "").lower()
    if role in ("heading", "doc-subtitle", "doc-chapter"):
        return True

    cls = el.get("class", "").lower()
    classes = set(cls.split())
    heading_patterns = {"h", "h1", "h2", "h3", "h4", "h5", "h6", "cn", "ct", "pn", "pt", "partnum", "parttitle", "fm-co1", "title", "chapter-title", "heading", "subheading", "section-title", "part-title", "unit-title", "book-title"}
    has_heading_class = bool(classes & heading_patterns or any(p in cls for p in ["chapter-head", "chap-title", "section-head", "subhead"]))

    txt = el.get("text", "").strip()
    if re.match(r"^[IVXLCDM]+\.?$", txt):
        return True

    is_short = len(txt.split()) <= 18 and not re.search(r"[.!?…].*[.!?…]", txt)
    if is_short and has_heading_class:
        return True

    # Detect speech, lecture, or numbered section headings e.g. "Talk 11: ...", "Rule 3: ...", "Figure 6", "Table 2"
    if re.match(r"^(Talk|Speech|Lecture|Chapter|Part|Section|Rule|Principle|Figure|Table)\s+\d+\b", txt, re.IGNORECASE) and len(txt.split()) <= 25:
        return True

    # Purely decorative typographical divider or symbol ornament (e.g. "•", "***", "---", "◆")
    if not re.search(r"[a-zA-Z0-9\u4e00-\u9fa5]", txt):
        return True

    return is_title_text(txt)


def clean_and_merge_elements(elements):
    """
    Clean and merge adjacent block elements:
    1. Reconnect words broken by trailing hyphens across elements:
       e.g. '...oversimplifi-' + 'cation...' -> '...oversimplification...'
    2. Merge lines that do not end with terminal punctuation ([.!?…”"’)]):
       soft line wraps in print editions.
    3. Drop duplicate consecutive identical headers/footers.
    """
    if not elements:
        return []

    # Step 1: Filter out duplicate consecutive identical text (running headers/footers)
    deduped = []
    prev_txt = None
    for el in elements:
        txt = el.get("text", "").strip()
        if not txt:
            continue
        if txt == prev_txt and len(txt) < 100:
            continue
        deduped.append(dict(el))
        prev_txt = txt

    if not deduped:
        return []

    # Step 2: Merge elements
    merged = []
    curr = deduped[0]

    for next_el in deduped[1:]:
        curr_tag = curr.get("tag", "p")
        next_tag = next_el.get("tag", "p")
        curr_txt = curr.get("text", "").strip()
        next_txt = next_el.get("text", "").strip()

        # Case A: Trailing hyphen at the end of curr_txt: e.g. "oversimplifi-" or "Homo-"
        if re.search(r"\b[a-zA-Z]+-\s*$", curr_txt):
            base = re.sub(r"-\s*$", "", curr_txt)
            curr["text"] = base + next_txt
            continue

        next_starts_lower = bool(re.match(r"^\s*[\"“‘'(\[]*[a-z]", next_txt))

        is_curr_heading = is_heading_element(curr)
        is_next_heading = is_heading_element(next_el)

        # An element followed by a lowercase continuation cannot be an isolated heading
        if next_starts_lower:
            is_curr_heading = False

        # Never merge headings with non-headings, or headings with other headings
        if is_curr_heading or is_next_heading:
            merged.append(curr)
            curr = next_el
            continue

        # Never merge tabular elements with non-tabular prose
        if bool(curr.get("is_tabular")) != bool(next_el.get("is_tabular")):
            merged.append(curr)
            curr = next_el
            continue

        # Case C: Check if curr_txt is a title or header
        is_title = is_title_text(curr_txt)

        curr_has_terminal = bool(re.search(r"[.!?…”\"’)]$", curr_txt))

        # Hard ceiling on soft-wrap merges to prevent mega-sentence bloat in unpunctuated lists/tables
        is_too_long = len(curr_txt.split()) >= 40 or len(curr_txt) >= 280

        # Cross-element continuation allows lowercase continuations across block boundaries,
        # bounded by a safety ceiling (max 300 words / 2000 chars) to prevent runaway sentence bloat.
        is_continuation_ceiling = len(curr_txt.split()) >= 300 or len(curr_txt) >= 2000

        is_lowercase_continuation = next_starts_lower and not is_continuation_ceiling
        is_soft_wrap = (not curr_has_terminal and not is_title) and not is_too_long

        if is_lowercase_continuation or is_soft_wrap:
            curr["text"] = curr_txt + " " + next_txt
        else:
            merged.append(curr)
            curr = next_el

    merged.append(curr)
    for m in merged:
        m["text"] = strip_footnote_residues(m["text"])
    return [m for m in merged if m["text"]]


def discover_substantive_footnotes(zf: zipfile.ZipFile) -> dict[str, str]:
    """Discover author substantive footnotes (e.g. marked with Roman numerals {i}, {x}, or standard EPUB footnotes) from the EPUB."""
    footnote_map = {}
    for name in zf.namelist():
        if not name.endswith((".html", ".xhtml", ".htm")):
            continue
        try:
            content = zf.read(name).decode("utf-8", errors="ignore")
        except Exception:
            continue
        # Find block elements (blockquote, p, div, li)
        bqs = re.findall(r'<(?:blockquote|p|div|li)[\s\S]*?</(?:blockquote|p|div|li)>', content, flags=re.IGNORECASE)
        for b in bqs:
            m_id = re.search(r'id=[\"\'](filepos\d+|fn\w+|note\w+|ft-[^\"\']+|footnote[^\"\']+)[\"\']', b, flags=re.IGNORECASE)
            if not m_id:
                m_id = re.search(r'<a[^>]+id=[\"\'](filepos\d+|fn\w+|note\w+|ft-[^\"\']+|footnote[^\"\']+)[\"\']', b, flags=re.IGNORECASE)
            if not m_id:
                continue
            fid = m_id.group(1)
            clean = re.sub(r'<[^>]+>', ' ', b)
            m_roman = re.search(r'\{([ivxlcdm]+)\}', clean, flags=re.IGNORECASE)
            if m_roman:
                text = re.sub(r'\{[a-z0-9ivxlcdm]+\}', '', clean, flags=re.IGNORECASE)
                text = re.sub(r'\s+', ' ', text).strip()
                if text:
                    footnote_map[fid] = text
            elif 'class="fn"' in b or "class='fn'" in b or 'class="footnote"' in b or "class='footnote'" in b:
                clean = re.sub(r'^[\s*†‡§¶#\d._-]+', '', clean).strip()
                clean = re.sub(r'\s+', ' ', clean).strip()
                if clean:
                    sents = [
                        s.strip() for s in split_into_atomic_sentences(clean)
                        if s.strip() and not re.match(r"^[\(\[]?(?:see|cf\.?|ibid\.?|a list of laureates|https?://|this (?:topic|design|issue) is)\b", s.strip(), re.IGNORECASE)
                    ]
                    clean = " ".join(sents).strip()
                    if clean:
                        footnote_map[fid] = clean
    return footnote_map


def extract_chapter_from_epub(epub_path, chapter_internal_path, out_json_path):
    if isinstance(chapter_internal_path, (list, tuple)):
        href_specs = list(chapter_internal_path)
    else:
        href_specs = [chapter_internal_path]

    for spec in href_specs:
        h = spec["href"] if isinstance(spec, dict) else (spec.split("::")[0] if isinstance(spec, str) and "::" in spec else spec)
        pure = PurePosixPath(h)
        if pure.is_absolute() or ".." in pure.parts:
            raise ValueError(f"Insecure chapter internal path: {h}")

    canonical_items = []
    s_idx = 0
    global_elem_idx = 0
    with zipfile.ZipFile(epub_path, 'r') as z:
        footnote_map = discover_substantive_footnotes(z)
        for spec in href_specs:
            if isinstance(spec, dict):
                h = spec["href"]
                start_marker = spec.get("start")
                stop_marker = spec.get("stop")
            elif isinstance(spec, str) and "::" in spec:
                parts = spec.split("::")
                h = parts[0]
                start_marker = None
                stop_marker = None
                for param in parts[1:]:
                    if param.startswith("start="):
                        start_marker = param[6:]
                    elif param.startswith("stop="):
                        stop_marker = param[5:]
            else:
                h = spec
                start_marker = None
                stop_marker = None

            raw_html = z.read(h).decode('utf-8')

            # Attach substantive footnote markers before stripping <sup> elements
            def _attach_note_repl(match):
                fid = match.group(1)
                if fid in footnote_map:
                    return f" __ATTACH_NOTE_{fid}__ "
                return " "

            raw_html = re.sub(
                r'(?:<a\s+id=[\"\'][^\"\']*[\"\']></a>\s*)?(?:<sup[^>]*>)?(?:<small[^>]*>)?<a[^>]+href=[\"\'][^\"\']*#(filepos\d+|fn\w+|note\w+|ft-[^\"\']+|footnote[^\"\']+)[\"\'][^>]*>[\s\S]*?</a>(?:</small>)?(?:</sup>)?',
                _attach_note_repl,
                raw_html,
                flags=re.IGNORECASE,
            )

            parser = ChapterParser()
            parser.feed(raw_html)
            cleaned_elements = clean_and_merge_elements(parser.elements)

            def _matches_marker(marker_str, element):
                if not marker_str:
                    return False
                m_clean = marker_str.strip().lower()
                el_txt = element.get('text', '').strip().lower()
                pattern = rf"(?<![a-z0-9]){re.escape(m_clean)}(?![a-z0-9])"
                if not re.search(pattern, el_txt):
                    return False
                # If marker is short (<= 3 words), prevent casual substring collisions in body text
                if len(m_clean.split()) <= 3:
                    return is_heading_element(element) or len(el_txt.split()) <= 25
                return True

            active = (start_marker is None)
            for el in cleaned_elements:
                tag = el['tag']
                txt = el['text']
                cls = el.get('class', '').lower()

                if not active and start_marker and _matches_marker(start_marker, el):
                    active = True
                elif active and stop_marker and _matches_marker(stop_marker, el):
                    break
                if not active:
                    continue

                if is_publisher_promo_element(el):
                    continue

                if not re.search(r"[a-zA-Z]", txt):
                    continue

                is_h = is_heading_element(el)
                
                is_tabular = bool(el.get("is_tabular")) or bool(re.search(r"Click (?:here )?for a larger image of this (?:table|chart|figure)", txt, re.IGNORECASE))
                if is_h:
                    canonical_items.append({
                        "id": f"s-{s_idx}",
                        "elem_idx": global_elem_idx,
                        "tag": tag,
                        "text": txt,
                        "is_heading": True,
                        "is_tabular": is_tabular
                    })
                    s_idx += 1
                    global_elem_idx += 1
                else:
                    sents = split_into_atomic_sentences(txt, footnote_map=footnote_map, return_metadata=True)
                    for item in sents:
                        s_text = item["text"] if isinstance(item, dict) else item
                        is_fn = item.get("is_footnote", False) if isinstance(item, dict) else False
                        canonical_items.append({
                            "id": f"s-{s_idx}",
                            "elem_idx": global_elem_idx,
                            "tag": tag,
                            "text": s_text,
                            "is_heading": False,
                            "is_tabular": is_tabular,
                            "is_footnote": is_fn,
                        })
                        s_idx += 1
                    global_elem_idx += 1
                
    atomic_write_json(out_json_path, canonical_items)
        
    print(f"Extracted {len(canonical_items)} canonical sentences from {chapter_internal_path} -> {out_json_path}")
    return canonical_items

if __name__ == "__main__":
    import sys
    if len(sys.argv) >= 4:
        extract_chapter_from_epub(sys.argv[1], sys.argv[2], sys.argv[3])
    else:
        print("Usage: python3 extract_epub.py <epub_path> <chapter_internal_path> <out_json_path>")
