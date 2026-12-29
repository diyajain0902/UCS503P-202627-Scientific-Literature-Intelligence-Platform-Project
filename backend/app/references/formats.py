"""Reference formatting and interchange: six citation styles and BibTeX / RIS / CSL-JSON.

A reference is a plain ``Ref`` (CSL-like). Formatters only print fields that exist: a missing
volume or page range is left out, never invented. "n.d." (no date) is printed where a style
requires a year and none is known, as the styles themselves prescribe.

Style rules implemented (journal article, conference paper, book, preprint/report, web):

* APA 7: up to 20 authors (then 19 ... last), sentence-style title as stored, italic journal and
  volume, DOI as https://doi.org/ URL.
* IEEE: initials first, more than 6 authors -> first author "et al.", numeric in-text [n].
* MLA 9: first author inverted, 3+ authors -> "et al.", title in quotes.
* Harvard (Cite Them Right): initials without spaces, 'single-quoted' article titles.
* Vancouver (ICMJE/NLM): "Family AB", more than 6 authors -> first 6 + "et al.", numeric (n).
* Chicago 17 author-date: first author inverted, up to 10 authors (then 7 + "et al.").
"""

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any

STYLES = ("apa", "ieee", "mla", "harvard", "vancouver", "chicago")
NUMERIC_STYLES = ("ieee", "vancouver")
FORMATS = ("bibtex", "ris", "csl-json")

ENTRY_TYPES = (
    "article",
    "inproceedings",
    "book",
    "incollection",
    "misc",
    "techreport",
    "phdthesis",
    "mastersthesis",
    "preprint",
    "webpage",
)


@dataclass
class Ref:
    title: str
    authors: list[dict[str, str]] = field(default_factory=list)
    entry_type: str = "article"
    year: int | None = None
    journal: str | None = None
    booktitle: str | None = None
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    publisher: str | None = None
    doi: str | None = None
    url: str | None = None
    arxiv_id: str | None = None
    abstract: str | None = None
    citekey: str | None = None
    tags: list[str] = field(default_factory=list)
    extra: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---- names -------------------------------------------------------------------------------------

_PARTICLES = {
    "van",
    "von",
    "der",
    "den",
    "de",
    "del",
    "della",
    "di",
    "da",
    "du",
    "la",
    "le",
    "dos",
    "das",
    "ten",
    "ter",
    "bin",
    "al",
}


def parse_name(raw: str) -> dict[str, str]:
    """``Family, Given`` / ``Given Family`` / ``{Organisation}`` -> CSL name."""
    name = " ".join(raw.split()).strip()
    if not name:
        return {}
    if name.startswith("{") and name.endswith("}"):
        return {"literal": name[1:-1].strip()}
    if "," in name:
        family, _, given = name.partition(",")
        return _clean_name({"family": family.strip(), "given": given.strip()})
    parts = name.split(" ")
    if len(parts) == 1:
        return {"family": parts[0]}
    index = len(parts) - 1
    while index > 1 and parts[index - 1].lower() in _PARTICLES:
        index -= 1
    return _clean_name({"family": " ".join(parts[index:]), "given": " ".join(parts[:index])})


def _clean_name(name: dict[str, str]) -> dict[str, str]:
    return {k: v for k, v in name.items() if v}


def _initials(given: str, sep: str = " ", dot: bool = True) -> str:
    out = []
    for part in re.split(r"[\s]+", given.strip()):
        if not part:
            continue
        hyphen = part.split("-")
        letters = [h[0].upper() + ("." if dot else "") for h in hyphen if h]
        out.append("-".join(letters))
    return sep.join(out)


def _family(a: dict[str, str]) -> str:
    return a.get("family") or a.get("literal") or ""


def _inverted(a: dict[str, str], initials: bool, sep: str = " ") -> str:
    if "literal" in a:
        return a["literal"]
    given = a.get("given", "")
    if not given:
        return a.get("family", "")
    return f"{a.get('family', '')}, {_initials(given, sep) if initials else given}"


def _direct(a: dict[str, str], initials: bool) -> str:
    if "literal" in a:
        return a["literal"]
    given = a.get("given", "")
    if not given:
        return a.get("family", "")
    return f"{_initials(given) if initials else given} {a.get('family', '')}"


def _join(items: list[str], last_sep: str, sep: str = ", ") -> str:
    """``last_sep`` goes before the final item (it carries its own comma when a style wants one)."""
    if len(items) <= 1:
        return "".join(items)
    return sep.join(items[:-1]) + last_sep + items[-1]


# ---- formatting helpers ------------------------------------------------------------------------

_I_OPEN, _I_CLOSE = "\x01", "\x02"
_ELLIPSIS = "\x03"  # APA's spaced ellipsis, restored after punctuation clean-up


def _it(text: str | None) -> str:
    return f"{_I_OPEN}{text}{_I_CLOSE}" if text else ""


def _render(marked: str, html: bool) -> str:
    marked = re.sub(r"\s+([,.;:])", r"\1", " ".join(marked.split()))
    marked = re.sub(r"([.?!])\.", r"\1", marked)
    marked = marked.replace("..", ".").replace(_ELLIPSIS, ". . .")
    if not html:
        return marked.replace(_I_OPEN, "").replace(_I_CLOSE, "")
    escaped = marked.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return escaped.replace(_I_OPEN, "<i>").replace(_I_CLOSE, "</i>")


def _end(text: str) -> str:
    text = text.strip()
    return text if not text or text[-1] in ".?!" else f"{text}."


def _doi_url(ref: Ref) -> str:
    if ref.doi:
        return f"https://doi.org/{ref.doi}"
    if ref.arxiv_id:
        return f"https://arxiv.org/abs/{ref.arxiv_id}"
    return ref.url or ""


def _container(ref: Ref) -> str | None:
    if ref.entry_type in ("inproceedings", "incollection"):
        return ref.booktitle or ref.journal
    if ref.entry_type in ("preprint",) and not ref.journal and ref.arxiv_id:
        return "arXiv"
    return ref.journal or ref.booktitle


def _pages(ref: Ref, dash: str = "\u2013") -> str | None:
    return ref.pages.replace("--", dash).replace("-", dash) if ref.pages else None


# ---- styles ------------------------------------------------------------------------------------


def _apa(ref: Ref) -> str:
    names = [_inverted(a, True) for a in ref.authors]
    if len(names) > 20:
        authors = ", ".join(names[:19]) + f", {_ELLIPSIS} " + names[-1]
    else:
        authors = _join(names, ", & ")
    year = f"({ref.year or 'n.d.'})."
    title = _end(ref.title)
    container = _container(ref)
    pages = _pages(ref)
    if ref.entry_type == "book":
        source = _end(ref.publisher or "")
        title = _it(_end(ref.title))
    elif ref.entry_type in ("inproceedings", "incollection") and container:
        span = f" (pp. {pages})" if pages else ""
        source = f"In {_it(container)}{span}." + (
            f" {_end(ref.publisher)}" if ref.publisher else ""
        )
    elif container:
        vol = f", {_it(ref.volume)}" if ref.volume else ""
        issue = f"({ref.issue})" if ref.issue else ""
        span = f", {pages}" if pages else ""
        source = f"{_it(container)}{vol}{issue}{span}."
    else:
        source = ""
    lead = f"{authors} {year}" if authors else f"{title} {year}"
    body = f"{lead} {title if authors else ''} {source} {_doi_url(ref)}"
    return body


def _ieee(ref: Ref) -> str:
    names = [_direct(a, True) for a in ref.authors]
    if len(names) > 6:
        authors = f"{names[0]} {_it('et al.')}"
    else:
        authors = _join(names, ", and " if len(names) > 2 else " and ")
    container = _container(ref)
    pages = _pages(ref)
    parts = []
    if ref.entry_type == "book":
        head = f"{authors}, " if authors else ""
        publisher = ", ".join(p for p in (ref.publisher, str(ref.year) if ref.year else "") if p)
        return f"{head}{_it(_end(ref.title))} {_end(publisher) if publisher else ''}"
    else:
        parts.append(f"\u201c{ref.title},\u201d")
        if container:
            prefix = "in " if ref.entry_type in ("inproceedings", "incollection") else ""
            parts.append(f"{prefix}{_it(container)}")
        if ref.volume:
            parts.append(f"vol. {ref.volume}")
        if ref.issue:
            parts.append(f"no. {ref.issue}")
        if pages:
            parts.append(f"pp. {pages}" if "\u2013" in pages else f"p. {pages}")
    if ref.year:
        parts.append(str(ref.year))
    head = f"{authors}, " if authors else ""
    tail = (
        f", doi: {ref.doi}."
        if ref.doi
        else (
            f". [Online]. Available: {ref.url or _doi_url(ref)}"
            if (ref.url or ref.arxiv_id)
            else "."
        )
    )
    body = ", ".join(p for p in parts if p).replace(",\u201d,", ",\u201d")
    return f"{head}{body}{tail}"


def _mla(ref: Ref) -> str:
    a = ref.authors
    if not a:
        authors = ""
    elif len(a) == 1:
        authors = _inverted(a[0], False)
    elif len(a) == 2:
        authors = f"{_inverted(a[0], False)}, and {_direct(a[1], False)}"
    else:
        authors = f"{_inverted(a[0], False)}, et al"
    container = _container(ref)
    parts = []
    if container:
        parts.append(_it(container))
    if ref.volume:
        parts.append(f"vol. {ref.volume}")
    if ref.issue:
        parts.append(f"no. {ref.issue}")
    if ref.entry_type == "book" and ref.publisher:
        parts.append(ref.publisher)
    if ref.year:
        parts.append(str(ref.year))
    pages = _pages(ref)
    if pages:
        parts.append(f"pp. {pages}")
    title = _it(_end(ref.title)) if ref.entry_type == "book" else f"\u201c{_end(ref.title)}\u201d"
    link = _doi_url(ref)
    source = _end(", ".join(parts)) if parts else ""
    return f"{_end(authors)} {title} {source} {_end(link) if link else ''}"


def _harvard(ref: Ref) -> str:
    names = [_inverted(a, True, sep="") for a in ref.authors]
    authors = _join(names, " and ")
    year = f"({ref.year or 'no date'})"
    container = _container(ref)
    pages = _pages(ref)
    if ref.entry_type == "book":
        title = _it(_end(ref.title))
        source = _end(ref.publisher or "")
    else:
        title = f"\u2018{ref.title}\u2019,"
        bits = [_it(container) if container else ""]
        vol = (ref.volume or "") + (f"({ref.issue})" if ref.issue else "")
        if vol:
            bits.append(vol)
        if pages:
            bits.append(f"pp. {pages}")
        source = _end(", ".join(b for b in bits if b))
    link = (
        f"doi: {ref.doi}."
        if ref.doi
        else (f"Available at: {_doi_url(ref)}." if _doi_url(ref) else "")
    )
    lead = f"{authors} {year}" if authors else f"{ref.title} {year}"
    return f"{lead} {title if authors else ''} {source} {link}"


def _vancouver(ref: Ref) -> str:
    def name(a: dict[str, str]) -> str:
        if "literal" in a:
            return a["literal"]
        return f"{a.get('family', '')} {_initials(a.get('given', ''), sep='', dot=False)}".strip()

    names = [name(a) for a in ref.authors]
    authors = ", ".join(names[:6]) + (", et al" if len(names) > 6 else "")
    container = _container(ref)
    pages = ref.pages.replace("--", "-") if ref.pages else None
    if ref.entry_type == "book":
        tail = _end(
            f"{ref.publisher}; {ref.year}"
            if ref.publisher and ref.year
            else (ref.publisher or str(ref.year or ""))
        )
        body = f"{_end(ref.title)} {tail}"
    else:
        where = ""
        if ref.year:
            where = str(ref.year)
        if ref.volume:
            where += f";{ref.volume}"
        if ref.issue:
            where += f"({ref.issue})"
        if pages:
            where += f":{pages}"
        container_text = f"{_end(container)} " if container else ""
        if ref.entry_type in ("inproceedings", "incollection"):
            year = f"{ref.year}." if ref.year else ""
            span = f" p. {pages}." if pages else ""
            body = f"{_end(ref.title)} In: {container_text}{year}{span}"
        else:
            body = f"{_end(ref.title)} {container_text}{_end(where) if where else ''}"
    link = (
        f"doi:{ref.doi}"
        if ref.doi
        else (f"Available from: {_doi_url(ref)}" if _doi_url(ref) else "")
    )
    return f"{_end(authors) if authors else ''} {body} {link}"


def _chicago(ref: Ref) -> str:
    a = ref.authors
    names = [_inverted(a[0], False)] + [_direct(x, False) for x in a[1:]] if a else []
    if len(names) > 10:
        names = [*names[:7], "et al"]
        authors = ", ".join(names)
    else:
        authors = _join(names, ", and ")
    year = str(ref.year) if ref.year else "n.d."
    container = _container(ref)
    pages = _pages(ref)
    if ref.entry_type == "book":
        title = _it(_end(ref.title))
        source = _end(ref.publisher or "")
    else:
        title = f"\u201c{_end(ref.title)}\u201d"
        source = ""
        if container:
            if ref.entry_type in ("inproceedings", "incollection"):
                source = f"In {_it(container)}" + (f", {pages}" if pages else "")
            else:
                source = _it(container)
                if ref.volume:
                    source += f" {ref.volume}"
                if ref.issue:
                    source += f" ({ref.issue})"
                if pages:
                    source += f": {pages}"
            source = _end(source)
    link = _end(_doi_url(ref)) if _doi_url(ref) else ""
    lead = f"{_end(authors)} {year}." if authors else f"{title} {year}."
    return f"{lead} {title if authors else ''} {source} {link}"


_FORMATTERS = {
    "apa": _apa,
    "ieee": _ieee,
    "mla": _mla,
    "harvard": _harvard,
    "vancouver": _vancouver,
    "chicago": _chicago,
}


def format_reference(ref: Ref, style: str, number: int | None = None, html: bool = False) -> str:
    if style not in _FORMATTERS:
        raise ValueError(f"Unknown style {style!r}")
    text = _render(_FORMATTERS[style](ref), html)
    if style == "ieee" and number is not None:
        return f"[{number}] {text}"
    if style == "vancouver" and number is not None:
        return f"{number}. {text}"
    return text


def in_text(ref: Ref, style: str, number: int | None = None) -> str:
    """The in-text citation for one reference (numeric styles need its number)."""
    fams = [_family(a) for a in ref.authors if _family(a)]
    year = str(ref.year) if ref.year else ("n.d." if style != "harvard" else "no date")
    if style in NUMERIC_STYLES:
        if number is None:
            raise ValueError("numeric styles need the reference number")
        return f"[{number}]" if style == "ieee" else f"({number})"
    if not fams:
        short = ref.title if len(ref.title) <= 40 else ref.title[:40].rsplit(" ", 1)[0] + "\u2026"
        who = f"\u201c{short}\u201d"
    elif len(fams) == 1:
        who = fams[0]
    elif len(fams) == 2:
        joiner = " & " if style == "apa" else " and "
        who = f"{fams[0]}{joiner}{fams[1]}"
    elif style == "chicago" and len(fams) == 3:
        who = f"{fams[0]}, {fams[1]}, and {fams[2]}"
    else:
        who = f"{fams[0]} et al."
    if style == "mla":
        return f"({who})"
    if style == "chicago":
        return f"({who} {year})"
    return f"({who}, {year})"


def sort_bibliography(refs: list[Ref], style: str) -> list[Ref]:
    """Numeric styles keep citation order; the others sort by first author, year, title."""
    if style in NUMERIC_STYLES:
        return list(refs)
    return sorted(
        refs,
        key=lambda r: (
            (_family(r.authors[0]) if r.authors else r.title).lower(),
            r.year or 0,
            r.title.lower(),
        ),
    )


# ---- citekeys ----------------------------------------------------------------------------------


def make_citekey(ref: Ref, taken: set[str]) -> str:
    family = _family(ref.authors[0]) if ref.authors else ""
    word = next(
        (
            w
            for w in re.findall(r"[A-Za-z]+", ref.title)
            if w.lower() not in {"a", "an", "the", "on", "of", "in", "for", "and", "to"}
        ),
        "",
    )
    base = re.sub(r"[^A-Za-z0-9]", "", f"{family}{ref.year or ''}{word}".lower()) or "ref"
    key, n = base[:100], 0
    while key in taken:
        key = f"{base[:98]}{chr(ord('a') + n % 26)}{'' if n < 26 else n // 26}"
        n += 1
    taken.add(key)
    return key


# ---- BibTeX ------------------------------------------------------------------------------------

_LATEX_ACCENTS = {
    "'": {
        "a": "\u00e1",
        "e": "\u00e9",
        "i": "\u00ed",
        "o": "\u00f3",
        "u": "\u00fa",
        "A": "\u00c1",
        "E": "\u00c9",
        "O": "\u00d3",
        "c": "\u0107",
        "n": "\u0144",
    },
    "`": {"a": "\u00e0", "e": "\u00e8", "i": "\u00ec", "o": "\u00f2", "u": "\u00f9"},
    '"': {
        "a": "\u00e4",
        "o": "\u00f6",
        "u": "\u00fc",
        "A": "\u00c4",
        "O": "\u00d6",
        "U": "\u00dc",
        "e": "\u00eb",
        "i": "\u00ef",
    },
    "^": {"a": "\u00e2", "e": "\u00ea", "i": "\u00ee", "o": "\u00f4", "u": "\u00fb"},
    "~": {"a": "\u00e3", "n": "\u00f1", "o": "\u00f5", "N": "\u00d1"},
    "c": {"c": "\u00e7", "C": "\u00c7"},
}
_BIBTEX_TYPES = {
    "article": "article",
    "inproceedings": "inproceedings",
    "conference": "inproceedings",
    "proceedings": "misc",
    "book": "book",
    "incollection": "incollection",
    "inbook": "incollection",
    "phdthesis": "phdthesis",
    "mastersthesis": "mastersthesis",
    "techreport": "techreport",
    "misc": "misc",
    "online": "webpage",
    "electronic": "webpage",
    "unpublished": "misc",
}


def _delatex(value: str) -> str:
    def accent(match: re.Match[str]) -> str:
        mark, letter = match.group(1), match.group(2)
        return _LATEX_ACCENTS.get(mark, {}).get(letter, letter)

    value = re.sub(r"\\([`'\"^~c])\s*\{?\\?([A-Za-z])\}?", accent, value)
    value = value.replace("\\&", "&").replace("\\%", "%").replace("\\_", "_").replace("\\$", "$")
    value = value.replace("\\#", "#").replace("--", "\u2013").replace("~", " ")
    value = re.sub(r"\\[a-zA-Z]+\s*", "", value)
    return " ".join(value.replace("{", "").replace("}", "").split())


def _read_value(text: str, i: int) -> tuple[str, int]:
    while i < len(text) and text[i].isspace():
        i += 1
    if i >= len(text):
        return "", i
    if text[i] == "{":
        depth, start = 0, i
        while i < len(text):
            if text[i] == "{" and (i == 0 or text[i - 1] != "\\"):
                depth += 1
            elif text[i] == "}" and text[i - 1] != "\\":
                depth -= 1
                if depth == 0:
                    return text[start + 1 : i], i + 1
            i += 1
        raise ValueError("Unbalanced braces")
    if text[i] == '"':
        start = i + 1
        i += 1
        depth = 0
        while i < len(text):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
            elif text[i] == '"' and depth == 0:
                return text[start:i], i + 1
            i += 1
        raise ValueError("Unterminated string")
    match = re.match(r"[A-Za-z0-9_.:\-]+", text[i:])
    if not match:
        raise ValueError("Expected a value")
    return match.group(0), i + match.end()


def parse_bibtex(text: str) -> tuple[list[Ref], list[str]]:
    """Tolerant BibTeX reader: returns references and per-entry error messages."""
    refs: list[Ref] = []
    errors: list[str] = []
    strings: dict[str, str] = {}
    for match in re.finditer(r"@\s*([A-Za-z]+)\s*[{(]", text):
        kind = match.group(1).lower()
        i = match.end()
        if kind in ("comment", "preamble"):
            continue
        try:
            if kind == "string":
                name_match = re.match(r"\s*([A-Za-z0-9_]+)\s*=", text[i:])
                if name_match:
                    value, _ = _read_value(text, i + name_match.end())
                    strings[name_match.group(1).lower()] = value
                continue
            key_match = re.match(r"\s*([^,\s]+)\s*,", text[i:])
            if not key_match:
                raise ValueError("missing citekey")
            citekey = key_match.group(1)
            i += key_match.end()
            fields: dict[str, str] = {}
            while i < len(text):
                field_match = re.match(r"\s*([A-Za-z][A-Za-z0-9_\-]*)\s*=", text[i:])
                if not field_match:
                    break
                i += field_match.end()
                pieces = []
                while True:
                    value, i = _read_value(text, i)
                    pieces.append(
                        strings.get(value.lower(), value)
                        if re.fullmatch(r"[A-Za-z_][\w]*", value)
                        else value
                    )
                    hash_match = re.match(r"\s*#", text[i:])
                    if not hash_match:
                        break
                    i += hash_match.end()
                fields[field_match.group(1).lower()] = "".join(pieces)
                comma = re.match(r"\s*,", text[i:])
                if not comma:
                    break
                i += comma.end()
            refs.append(_ref_from_bibtex(kind, citekey, fields))
        except ValueError as exc:
            errors.append(f"Entry near character {match.start()}: {exc}")
    return refs, errors


def _ref_from_bibtex(kind: str, citekey: str, f: dict[str, str]) -> Ref:
    title = _delatex(f.get("title", ""))
    if not title:
        raise ValueError(f"{citekey}: no title")
    authors = [
        parse_name(_delatex(a) if not a.strip().startswith("{") else a.strip())
        for a in re.split(r"\s+and\s+", f.get("author", ""))
        if a.strip()
    ]
    year_match = re.search(r"\d{4}", f.get("year", "") or f.get("date", ""))
    eprint = f.get("eprint") if f.get("archiveprefix", "").lower() == "arxiv" else None
    known = {
        "title",
        "author",
        "year",
        "date",
        "journal",
        "journaltitle",
        "booktitle",
        "volume",
        "number",
        "issue",
        "pages",
        "publisher",
        "doi",
        "url",
        "eprint",
        "archiveprefix",
        "abstract",
        "keywords",
    }
    return Ref(
        title=title,
        authors=[a for a in authors if a],
        entry_type=_BIBTEX_TYPES.get(kind, "misc"),
        year=int(year_match.group(0)) if year_match else None,
        journal=_delatex(f.get("journal") or f.get("journaltitle") or "") or None,
        booktitle=_delatex(f.get("booktitle", "")) or None,
        volume=f.get("volume") or None,
        issue=f.get("number") or f.get("issue") or None,
        pages=(f.get("pages") or "").replace("--", "-") or None,
        publisher=_delatex(f.get("publisher", "")) or None,
        doi=(f.get("doi") or "").strip() or None,
        url=f.get("url") or None,
        arxiv_id=eprint,
        abstract=_delatex(f.get("abstract", "")) or None,
        citekey=citekey,
        tags=[t.strip() for t in re.split(r"[,;]", f.get("keywords", "")) if t.strip()][:20],
        extra={k: v for k, v in f.items() if k not in known},
    )


def _bib_escape(value: str) -> str:
    return re.sub(r"([&%$#_])", r"\\\1", value)


def to_bibtex(refs: list[Ref]) -> str:
    taken: set[str] = set()
    entries = []
    for ref in refs:
        key = ref.citekey if ref.citekey and ref.citekey not in taken else make_citekey(ref, taken)
        taken.add(key)
        kind = {"preprint": "misc", "webpage": "misc"}.get(ref.entry_type, ref.entry_type)
        names = [
            a["literal"] and f"{{{a['literal']}}}"
            if "literal" in a
            else ", ".join(x for x in (a.get("family"), a.get("given")) if x)
            for a in ref.authors
        ]
        fields: list[tuple[str, str | None]] = [
            ("title", f"{{{_bib_escape(ref.title)}}}"),
            ("author", " and ".join(names) or None),
            ("journal", ref.journal if kind == "article" else None),
            (
                "booktitle",
                ref.booktitle
                or (ref.journal if kind in ("inproceedings", "incollection") else None),
            ),
            ("year", str(ref.year) if ref.year else None),
            ("volume", ref.volume),
            ("number", ref.issue),
            ("pages", ref.pages.replace("-", "--") if ref.pages else None),
            ("publisher", ref.publisher),
            ("doi", ref.doi),
            ("url", ref.url),
            ("eprint", ref.arxiv_id),
            ("archiveprefix", "arXiv" if ref.arxiv_id else None),
            ("keywords", ", ".join(ref.tags) or None),
        ]
        body = ",\n".join(
            f"  {name} = {{{_bib_escape(value) if name != 'title' else value}}}"
            for name, value in fields
            if value
        )
        entries.append(f"@{kind}{{{key},\n{body}\n}}")
    return "\n\n".join(entries) + ("\n" if entries else "")


# ---- RIS ---------------------------------------------------------------------------------------

_RIS_TYPES = {
    "JOUR": "article",
    "JFULL": "article",
    "MGZN": "article",
    "CONF": "inproceedings",
    "CPAPER": "inproceedings",
    "BOOK": "book",
    "CHAP": "incollection",
    "THES": "phdthesis",
    "RPRT": "techreport",
    "ELEC": "webpage",
    "WEB": "webpage",
    "GEN": "misc",
    "UNPB": "preprint",
}
_RIS_OUT = {
    "article": "JOUR",
    "inproceedings": "CPAPER",
    "book": "BOOK",
    "incollection": "CHAP",
    "phdthesis": "THES",
    "mastersthesis": "THES",
    "techreport": "RPRT",
    "webpage": "ELEC",
    "preprint": "UNPB",
    "misc": "GEN",
}


def parse_ris(text: str) -> tuple[list[Ref], list[str]]:
    refs: list[Ref] = []
    errors: list[str] = []
    current: dict[str, list[str]] | None = None
    for number, line in enumerate(text.splitlines(), 1):
        match = re.match(r"^([A-Z][A-Z0-9])  -\s?(.*)$", line.rstrip())
        if not match:
            continue
        tag, value = match.group(1), match.group(2).strip()
        if tag == "TY":
            current = {"TY": [value]}
        elif current is None:
            errors.append(f"Line {number}: field before TY")
        elif tag == "ER":
            try:
                refs.append(_ref_from_ris(current))
            except ValueError as exc:
                errors.append(f"Record ending line {number}: {exc}")
            current = None
        else:
            current.setdefault(tag, []).append(value)
    if current is not None:
        errors.append("Last record has no ER line")
    return refs, errors


def _ref_from_ris(r: dict[str, list[str]]) -> Ref:
    def first(*tags: str) -> str | None:
        for tag in tags:
            if r.get(tag):
                return r[tag][0] or None
        return None

    title = first("TI", "T1", "CT", "BT")
    if not title:
        raise ValueError("no title")
    kind = _RIS_TYPES.get((first("TY") or "GEN").upper(), "misc")
    year_text = first("PY", "Y1", "DA") or ""
    year_match = re.search(r"\d{4}", year_text)
    sp, ep = first("SP"), first("EP")
    container = first("T2", "JO", "JF", "JA", "J2")
    return Ref(
        title=title,
        authors=[parse_name(a) for a in r.get("AU", []) + r.get("A1", []) if a],
        entry_type=kind,
        year=int(year_match.group(0)) if year_match else None,
        journal=container if kind not in ("inproceedings", "incollection") else None,
        booktitle=container if kind in ("inproceedings", "incollection") else None,
        volume=first("VL"),
        issue=first("IS"),
        pages=f"{sp}-{ep}" if sp and ep else sp,
        publisher=first("PB"),
        doi=first("DO"),
        url=first("UR"),
        abstract=first("AB", "N2"),
        tags=r.get("KW", [])[:20],
    )


def to_ris(refs: list[Ref]) -> str:
    out = []
    for ref in refs:
        lines = [f"TY  - {_RIS_OUT.get(ref.entry_type, 'GEN')}", f"TI  - {ref.title}"]
        for a in ref.authors:
            name = a.get("literal") or ", ".join(x for x in (a.get("family"), a.get("given")) if x)
            lines.append(f"AU  - {name}")
        container = _container(ref)
        for tag, value in (
            ("PY", str(ref.year) if ref.year else None),
            ("T2", container),
            ("VL", ref.volume),
            ("IS", ref.issue),
            ("PB", ref.publisher),
            ("DO", ref.doi),
            ("UR", ref.url or _doi_url(ref) or None),
            ("AB", ref.abstract),
        ):
            if value:
                lines.append(f"{tag}  - {value}")
        if ref.pages:
            sp, _, ep = ref.pages.replace("--", "-").partition("-")
            lines.append(f"SP  - {sp}")
            if ep:
                lines.append(f"EP  - {ep}")
        lines += [f"KW  - {t}" for t in ref.tags]
        lines.append("ER  - ")
        out.append("\n".join(lines))
    return "\n\n".join(out) + ("\n" if out else "")


# ---- CSL-JSON ----------------------------------------------------------------------------------

_CSL_TYPES = {
    "article-journal": "article",
    "article": "article",
    "paper-conference": "inproceedings",
    "book": "book",
    "chapter": "incollection",
    "thesis": "phdthesis",
    "report": "techreport",
    "webpage": "webpage",
    "post-weblog": "webpage",
    "manuscript": "preprint",
}
_CSL_OUT = {
    "article": "article-journal",
    "inproceedings": "paper-conference",
    "book": "book",
    "incollection": "chapter",
    "phdthesis": "thesis",
    "mastersthesis": "thesis",
    "techreport": "report",
    "webpage": "webpage",
    "preprint": "article",
    "misc": "document",
}


def parse_csl_json(text: str) -> tuple[list[Ref], list[str]]:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return [], [f"Invalid JSON: {exc.msg} (line {exc.lineno})"]
    items = data if isinstance(data, list) else [data]
    refs, errors = [], []
    for index, item in enumerate(items):
        if not isinstance(item, dict) or not item.get("title"):
            errors.append(f"Item {index + 1}: no title")
            continue
        parts = ((item.get("issued") or {}).get("date-parts") or [[None]])[0]
        kind = _CSL_TYPES.get(str(item.get("type")), "misc")
        container = item.get("container-title")
        refs.append(
            Ref(
                title=str(item["title"]),
                authors=[
                    {k: str(v) for k, v in a.items() if k in ("family", "given", "literal") and v}
                    for a in item.get("author") or []
                    if isinstance(a, dict)
                ],
                entry_type=kind,
                year=parts[0] if parts and isinstance(parts[0], int) else None,
                journal=container if kind not in ("inproceedings", "incollection") else None,
                booktitle=container if kind in ("inproceedings", "incollection") else None,
                volume=_s(item.get("volume")),
                issue=_s(item.get("issue")),
                pages=_s(item.get("page")),
                publisher=_s(item.get("publisher")),
                doi=_s(item.get("DOI")),
                url=_s(item.get("URL")),
                abstract=_s(item.get("abstract")),
                citekey=_s(item.get("id")),
            )
        )
    return refs, errors


def _s(value: Any) -> str | None:
    return str(value) if value not in (None, "") else None


def to_csl_json(refs: list[Ref]) -> str:
    items = []
    taken: set[str] = set()
    for ref in refs:
        item: dict[str, Any] = {
            "id": ref.citekey or make_citekey(ref, taken),
            "type": _CSL_OUT.get(ref.entry_type, "document"),
            "title": ref.title,
            "author": ref.authors,
        }
        for key, value in (
            ("container-title", _container(ref)),
            ("volume", ref.volume),
            ("issue", ref.issue),
            ("page", ref.pages),
            ("publisher", ref.publisher),
            ("DOI", ref.doi),
            ("URL", ref.url),
            ("abstract", ref.abstract),
        ):
            if value:
                item[key] = value
        if ref.year:
            item["issued"] = {"date-parts": [[ref.year]]}
        items.append(item)
    return json.dumps(items, ensure_ascii=False, indent=2)


def parse(text: str, fmt: str) -> tuple[list[Ref], list[str]]:
    if fmt == "bibtex":
        return parse_bibtex(text)
    if fmt == "ris":
        return parse_ris(text)
    if fmt == "csl-json":
        return parse_csl_json(text)
    raise ValueError(f"Unknown format {fmt!r}")


def serialise(refs: list[Ref], fmt: str) -> str:
    if fmt == "bibtex":
        return to_bibtex(refs)
    if fmt == "ris":
        return to_ris(refs)
    if fmt == "csl-json":
        return to_csl_json(refs)
    raise ValueError(f"Unknown format {fmt!r}")


def detect_format(text: str) -> str | None:
    stripped = text.lstrip()
    if stripped.startswith(("[", "{")):
        return "csl-json"
    if re.search(r"^TY  - ", text, re.M):
        return "ris"
    if re.search(r"@\s*[A-Za-z]+\s*[{(]", text):
        return "bibtex"
    return None
