"""Source-verification helpers used by evidence, claim and gap pipelines.

A model may cite a passage label it was given, yet misread it. Pipelines that make strong
statements (SUPPORTED, CONTRADICTED, "papers report X") therefore also ask for the exact quote the
judgment rests on, and the server checks that the quote really occurs in that passage. A quote that
cannot be found downgrades the judgment instead of being trusted.
"""

import re
import unicodedata
from difflib import SequenceMatcher

_SPACE = re.compile(r"\s+")
_HYPHEN_BREAK = re.compile(r"(\w)-\s+(\w)")
_PLAIN = {
    chr(0x2019): "'",
    chr(0x2018): "'",
    chr(0x201C): '"',
    chr(0x201D): '"',
    chr(0x2013): "-",
    chr(0x2014): "-",
}
_WORD = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    text = _HYPHEN_BREAK.sub(r"\1\2", text)
    for fancy, plain in _PLAIN.items():
        text = text.replace(fancy, plain)
    return _SPACE.sub(" ", text).strip().lower()


def words(text: str) -> list[str]:
    return _WORD.findall(normalize(text))


def quote_found(quote: str, passage: str, min_ratio: float = 0.85) -> bool:
    """True if ``quote`` (at least 3 words) appears in ``passage``, allowing small differences
    from PDF extraction (hyphenation, ligatures, spacing) but not paraphrase."""
    q = words(quote)
    if len(q) < 3:
        return False
    p = words(passage)
    if not p:
        return False
    q_text, p_text = " ".join(q), " ".join(p)
    if q_text in p_text:
        return True
    matcher = SequenceMatcher(None, p, q, autojunk=False)
    matched = sum(block.size for block in matcher.get_matching_blocks())
    return matched / len(q) >= min_ratio and _contiguous_enough(matcher, len(q))


def _contiguous_enough(matcher: SequenceMatcher[str], quote_len: int) -> bool:
    """Reject quotes stitched from words scattered over the passage."""
    blocks = [b for b in matcher.get_matching_blocks() if b.size]
    if not blocks:
        return False
    span = blocks[-1].a + blocks[-1].size - blocks[0].a
    return span <= quote_len * 1.5 + 3


def numbers_in(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?%?", text))
