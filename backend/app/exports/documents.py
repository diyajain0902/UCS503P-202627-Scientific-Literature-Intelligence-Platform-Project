"""Rendering and export of writing documents (proposals, literature reviews, manuscripts).

Section text stores citations as markers ``[[cite:<paper_id>,<paper_id>]]`` so the citation style
can change at any time. Rendering resolves markers to in-text citations and builds the reference
list from the papers actually cited (numeric styles number by first appearance; author-date
styles sort alphabetically). A marker that points at a paper no longer available renders as
``[citation unavailable]``: it is never silently dropped or replaced.

Exports: DOCX (python-docx), PDF (PyMuPDF Story) and LaTeX (zip with main.tex + references.bib)
for four templates: ``generic`` (article), ``ieee`` (IEEEtran), ``acm`` (acmart) and ``springer``
(llncs). The LaTeX output compiles with a standard TeX distribution that has those classes; SLIP
does not compile it.
"""

import io
import re
import zipfile
from dataclasses import dataclass
from typing import Any

from docx import Document as DocxDocument
from docx.shared import Pt

from app.exports.tables import esc, html_to_pdf
from app.references.formats import (
    NUMERIC_STYLES,
    Ref,
    format_reference,
    in_text,
    make_citekey,
    sort_bibliography,
    to_bibtex,
)

MARKER = re.compile(r"\[\[cite:([0-9a-fA-F,\- ]+)\]\]")
TEMPLATES = ("generic", "ieee", "acm", "springer")


@dataclass
class Rendered:
    title: str
    abstract: str | None
    keywords: list[str]
    authors: list[str]
    sections: list[dict[str, Any]]
    """[{heading, paragraphs: [str]}] with in-text citations resolved."""
    references: list[dict[str, str]]
    """[{paper_id, text, html, citekey}] in bibliography order."""
    missing: list[str]
    citekeys: dict[str, str]


def cited_ids(text: str) -> list[str]:
    out: list[str] = []
    for match in MARKER.finditer(text or ""):
        for pid in match.group(1).split(","):
            pid = pid.strip()
            if pid and pid not in out:
                out.append(pid)
    return out


def render(doc: dict[str, Any], refs: dict[str, Ref], style: str) -> Rendered:
    """``doc``: {title, abstract, keywords, authors, sections:[{heading, content}]}."""
    order: list[str] = []
    for section in doc["sections"]:
        for pid in cited_ids(section.get("content") or ""):
            if pid not in order:
                order.append(pid)
    available = [pid for pid in order if pid in refs]
    missing = [pid for pid in order if pid not in refs]
    if style in NUMERIC_STYLES:
        ordered = available
    else:
        by_ref = {id(refs[pid]): pid for pid in available}
        ordered = [by_ref[id(r)] for r in sort_bibliography([refs[p] for p in available], style)]
    numbers = {pid: n for n, pid in enumerate(ordered if style in NUMERIC_STYLES else available, 1)}
    taken: set[str] = set()
    citekeys = {pid: refs[pid].citekey or make_citekey(refs[pid], taken) for pid in ordered}

    def replace(match: re.Match[str]) -> str:
        ids = [p.strip() for p in match.group(1).split(",") if p.strip()]
        parts: list[str | None] = []
        for pid in ids:
            if pid not in refs:
                parts.append(None)
                continue
            parts.append(in_text(refs[pid], style, numbers.get(pid)))
        if any(p is None for p in parts) and all(p is None for p in parts):
            return "[citation unavailable]"
        known = [p for p in parts if p]
        if style in NUMERIC_STYLES:
            known.sort(key=lambda c: int(re.sub(r"\D", "", c) or 0))
        if style == "ieee":
            joined = ", ".join(known)
        elif style == "vancouver":
            joined = "(" + ", ".join(p.strip("()") for p in known) + ")"
        else:
            joined = "(" + "; ".join(p[1:-1] for p in known) + ")"
        if len(known) < len(parts):
            joined += " [citation unavailable]"
        return joined

    sections = []
    for section in doc["sections"]:
        text = MARKER.sub(replace, section.get("content") or "")
        text = re.sub(r"\s+([.,;:])", r"\1", text)
        paragraphs = [" ".join(p.split()) for p in re.split(r"\n\s*\n", text) if p.strip()]
        sections.append({"heading": section.get("heading") or "", "paragraphs": paragraphs})
    references = [
        {
            "paper_id": pid,
            "citekey": citekeys[pid],
            "text": format_reference(refs[pid], style, numbers.get(pid)),
            "html": format_reference(refs[pid], style, numbers.get(pid), html=True),
        }
        for pid in ordered
    ]
    return Rendered(
        doc.get("title") or "Untitled",
        doc.get("abstract"),
        list(doc.get("keywords") or []),
        list(doc.get("authors") or []),
        sections,
        references,
        missing,
        citekeys,
    )


# ---- DOCX --------------------------------------------------------------------------------------


def to_docx(r: Rendered) -> bytes:
    document = DocxDocument()
    normal = document.styles["Normal"]
    normal.font.name = "Times New Roman"
    normal.font.size = Pt(11)
    document.add_heading(r.title, level=0)
    if r.authors:
        document.add_paragraph(", ".join(r.authors))
    if r.abstract:
        document.add_heading("Abstract", level=1)
        document.add_paragraph(r.abstract)
    if r.keywords:
        p = document.add_paragraph()
        p.add_run("Keywords: ").bold = True
        p.add_run(", ".join(r.keywords))
    for section in r.sections:
        if section["heading"]:
            document.add_heading(section["heading"], level=1)
        for paragraph in section["paragraphs"]:
            document.add_paragraph(paragraph)
    if r.references:
        document.add_heading("References", level=1)
        for ref in r.references:
            document.add_paragraph(ref["text"])
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


# ---- PDF ---------------------------------------------------------------------------------------

_DOC_CSS = """
body { font-family: serif; font-size: 10.5pt; color: #111; }
h1 { font-size: 17pt; margin: 0 0 6pt 0; text-align: center; }
h2 { font-size: 12.5pt; margin: 12pt 0 4pt 0; }
p { line-height: 1.4; margin: 0 0 6pt 0; text-align: justify; }
.meta { text-align: center; color: #333; }
.ref { font-size: 9.5pt; margin-bottom: 3pt; }
"""


def to_pdf(r: Rendered) -> bytes:
    parts = [f"<h1>{esc(r.title)}</h1>"]
    if r.authors:
        parts.append(f"<p class='meta'>{esc(', '.join(r.authors))}</p>")
    if r.abstract:
        parts.append(f"<h2>Abstract</h2><p>{esc(r.abstract)}</p>")
    if r.keywords:
        parts.append(f"<p><b>Keywords:</b> {esc(', '.join(r.keywords))}</p>")
    for section in r.sections:
        if section["heading"]:
            parts.append(f"<h2>{esc(section['heading'])}</h2>")
        parts.extend(f"<p>{esc(p)}</p>" for p in section["paragraphs"])
    if r.references:
        parts.append("<h2>References</h2>")
        parts.extend(f"<p class='ref'>{ref['html']}</p>" for ref in r.references)
    return html_to_pdf("".join(parts), css=_DOC_CSS)


# ---- LaTeX -------------------------------------------------------------------------------------

_TEX_SPECIAL = {
    "\\": r"\textbackslash{}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "{": r"\{",
    "}": r"\}",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}


def tex(text: str) -> str:
    return "".join(_TEX_SPECIAL.get(ch, ch) for ch in text)


_PREAMBLE = {
    "generic": (
        "\\documentclass[11pt]{article}\n\\usepackage[utf8]{inputenc}\n"
        "\\usepackage[T1]{fontenc}\n\\usepackage{natbib}\n\\usepackage{hyperref}\n",
        "plainnat",
    ),
    "ieee": (
        "\\documentclass[conference]{IEEEtran}\n\\usepackage[utf8]{inputenc}\n\\usepackage{cite}\n",
        "IEEEtran",
    ),
    "acm": ("\\documentclass[sigconf]{acmart}\n", "ACM-Reference-Format"),
    "springer": ("\\documentclass{llncs}\n\\usepackage[utf8]{inputenc}\n", "splncs04"),
}


def to_latex(doc: dict[str, Any], refs: dict[str, Ref], template: str) -> bytes:
    """A zip with main.tex and references.bib; citations become \\cite{key}."""
    if template not in TEMPLATES:
        raise ValueError(f"Unknown template {template!r}")
    order: list[str] = []
    for section in doc["sections"]:
        for pid in cited_ids(section.get("content") or ""):
            if pid not in order and pid in refs:
                order.append(pid)
    taken: set[str] = set()
    keys = {}
    for pid in order:
        ref = refs[pid]
        key = make_citekey(ref, taken)
        keys[pid] = key
        ref.citekey = key

    def cite(raw_ids: str) -> str:
        ids = [p.strip() for p in raw_ids.split(",") if p.strip()]
        known = [keys[p] for p in ids if p in keys]
        missing = len(known) < len(ids)
        out = f"\\cite{{{','.join(known)}}}" if known else ""
        return out + (" [citation unavailable]" if missing else "")

    preamble, bibstyle = _PREAMBLE[template]
    authors = doc.get("authors") or []
    lines = [preamble, f"\\title{{{tex(doc.get('title') or 'Untitled')}}}"]
    if template == "springer":
        lines.append(f"\\author{{{' \\and '.join(tex(a) for a in authors) or 'Author'}}}")
        lines.append("\\institute{Institution}")
    elif template == "acm":
        lines += [f"\\author{{{tex(a)}}}" for a in (authors or ["Author"])]
    else:
        lines.append(f"\\author{{{' \\and '.join(tex(a) for a in authors) or 'Author'}}}")
    body = ["\\begin{document}"]
    abstract = doc.get("abstract")
    if template == "acm":
        if abstract:
            body.insert(0, f"\\begin{{abstract}}\n{tex(abstract)}\n\\end{{abstract}}")
        body.append("\\maketitle")
    else:
        body.append("\\maketitle")
        if abstract:
            body.append(f"\\begin{{abstract}}\n{tex(abstract)}\n\\end{{abstract}}")
    keywords = doc.get("keywords") or []
    if keywords:
        if template == "ieee":
            body.append(
                f"\\begin{{IEEEkeywords}}\n{tex(', '.join(keywords))}\n\\end{{IEEEkeywords}}"
            )
        elif template == "springer":
            body.append(f"\\keywords{{{' \\and '.join(tex(k) for k in keywords)}}}")
        else:
            body.append(f"\\noindent\\textbf{{Keywords:}} {tex(', '.join(keywords))}")
    for section in doc["sections"]:
        content = section.get("content") or ""
        pieces = MARKER.split(content)
        rebuilt = []
        for index, piece in enumerate(pieces):
            if index % 2:  # odd pieces are the captured paper ids of a marker
                rebuilt.append(cite(piece))
            else:
                rebuilt.append(tex(piece))
        heading = section.get("heading") or ""
        if heading:
            body.append(f"\\section{{{tex(heading)}}}")
        body.append(
            "\n\n".join(" ".join(p.split()) for p in "".join(rebuilt).split("\n\n") if p.strip())
        )
    if order:
        body.append(f"\\bibliographystyle{{{bibstyle}}}\n\\bibliography{{references}}")
    body.append("\\end{document}")
    main = "\n".join(lines) + "\n\n" + "\n\n".join(body) + "\n"
    bib = to_bibtex([refs[pid] for pid in order])
    readme = (
        "Generated by SLIP. Compile with: pdflatex main && bibtex main && pdflatex main && "
        f"pdflatex main\nTemplate: {template} (requires the class file used in main.tex).\n"
        "Check the references.bib entries: fields that SLIP did not know are left out.\n"
    )
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("main.tex", main)
        archive.writestr("references.bib", bib)
        archive.writestr("README.txt", readme)
    return out.getvalue()
