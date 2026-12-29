# ruff: noqa: RUF001 (citation styles require typographic dashes and quotes)
"""Citation styles and BibTeX / RIS / CSL-JSON interchange (synthetic references)."""

import pytest

from app.references.formats import (
    STYLES,
    Ref,
    detect_format,
    format_reference,
    in_text,
    make_citekey,
    parse_bibtex,
    parse_csl_json,
    parse_name,
    parse_ris,
    sort_bibliography,
    to_bibtex,
    to_csl_json,
    to_ris,
)

ARTICLE = Ref(
    title="Graph attention for synthetic protein folding",
    authors=[
        parse_name("Ada Lovelace"),
        parse_name("Turing, Alan Mathison"),
        parse_name("Grace van der Hopper"),
    ],
    year=2023,
    journal="Journal of Synthetic Biology",
    volume="12",
    issue="3",
    pages="100-110",
    doi="10.1234/synthetic.1",
)

EXPECTED = {
    "apa": "Lovelace, A., Turing, A. M., & van der Hopper, G. (2023). Graph attention for "
    "synthetic protein folding. Journal of Synthetic Biology, 12(3), 100–110. "
    "https://doi.org/10.1234/synthetic.1",
    "ieee": "[1] A. Lovelace, A. M. Turing, and G. van der Hopper, “Graph attention for "
    "synthetic protein folding,” Journal of Synthetic Biology, vol. 12, no. 3, "
    "pp. 100–110, 2023, doi: 10.1234/synthetic.1.",
    "mla": "Lovelace, Ada, et al. “Graph attention for synthetic protein folding.” "
    "Journal of Synthetic Biology, vol. 12, no. 3, 2023, pp. 100–110. "
    "https://doi.org/10.1234/synthetic.1.",
    "harvard": "Lovelace, A., Turing, A.M. and van der Hopper, G. (2023) ‘Graph attention "
    "for synthetic protein folding’, Journal of Synthetic Biology, 12(3), "
    "pp. 100–110. doi: 10.1234/synthetic.1.",
    "vancouver": "1. Lovelace A, Turing AM, van der Hopper G. Graph attention for synthetic "
    "protein folding. Journal of Synthetic Biology. 2023;12(3):100-110. "
    "doi:10.1234/synthetic.1",
    "chicago": "Lovelace, Ada, Alan Mathison Turing, and Grace van der Hopper. 2023. “Graph "
    "attention for synthetic protein folding.” Journal of Synthetic Biology "
    "12 (3): 100–110. https://doi.org/10.1234/synthetic.1.",
}


@pytest.mark.parametrize("style", STYLES)
def test_article_in_each_style(style: str) -> None:
    assert format_reference(ARTICLE, style, 1) == EXPECTED[style]


def test_html_italicises_and_escapes() -> None:
    ref = Ref(
        title="Q&A systems", authors=[parse_name("Ada Lovelace")], year=2020, journal="Journal <X>"
    )
    assert "<i>Journal &lt;X&gt;</i>" in format_reference(ref, "apa", html=True)
    assert "Q&amp;A" in format_reference(ref, "apa", html=True)


def test_missing_fields_are_omitted_not_invented() -> None:
    bare = Ref(title="Untitled draft notes on graphs")
    for style in STYLES:
        text = format_reference(bare, style, 1)
        assert "vol." not in text and "pp." not in text and "doi" not in text.lower()
    assert "(n.d.)" in format_reference(bare, "apa")
    assert in_text(bare, "apa") == "(“Untitled draft notes on graphs”, n.d.)"


def test_in_text_citations() -> None:
    two = Ref(title="T", authors=[parse_name("Ada Lovelace"), parse_name("Alan Turing")], year=2020)
    assert in_text(two, "apa") == "(Lovelace & Turing, 2020)"
    assert in_text(two, "harvard") == "(Lovelace and Turing, 2020)"
    assert in_text(ARTICLE, "apa") == "(Lovelace et al., 2023)"
    assert in_text(ARTICLE, "mla") == "(Lovelace et al.)"
    assert in_text(ARTICLE, "ieee", 4) == "[4]" and in_text(ARTICLE, "vancouver", 4) == "(4)"
    with pytest.raises(ValueError):
        in_text(ARTICLE, "ieee")


def test_author_limits() -> None:
    many = Ref(
        title="Big team", authors=[parse_name(f"Given{i} Family{i}") for i in range(25)], year=2020
    )
    assert "et al." in format_reference(many, "ieee", 1)
    assert format_reference(many, "vancouver", 1).count(",") == 6
    assert ". . . Family24, G." in format_reference(many, "apa")


def test_sorting_and_citekeys() -> None:
    b = Ref(title="Beta", authors=[parse_name("Zed Zulu")], year=2001)
    a = Ref(title="Alpha", authors=[parse_name("Ann Able")], year=2002)
    assert [r.title for r in sort_bibliography([b, a], "apa")] == ["Alpha", "Beta"]
    assert [r.title for r in sort_bibliography([b, a], "ieee")] == ["Beta", "Alpha"]
    taken: set[str] = set()
    assert make_citekey(ARTICLE, taken) == "lovelace2023graph"
    assert make_citekey(ARTICLE, taken) == "lovelace2023grapha"


BIBTEX = r"""
@string{jsb = "Journal of Synthetic Biology"}
@comment{ignored}
@Article{lovelace2023,
  author    = {Lovelace, Ada and Alan M. Turing and {The Synthetic Consortium}},
  title     = {{Graph} Attention for Synthetic Protein Folding},
  journal   = jsb,
  year      = 2023,
  volume    = {12}, number = {3}, pages = {100--110},
  doi       = {10.1234/synthetic.1},
  keywords  = {graphs, proteins},
  note      = {An extra field},
}
@inproceedings{gödel2020, title="On M{\"u}ller's {C}onjecture", author="M{\"u}ller, J{\"o}rg",
  booktitle={Proc. of Things}, year={2020}}
@misc{broken, author = {Nobody}}
"""


def test_bibtex_parse() -> None:
    refs, errors = parse_bibtex(BIBTEX)
    assert len(refs) == 2 and len(errors) == 1 and "no title" in errors[0]
    first, second = refs
    assert first.title == "Graph Attention for Synthetic Protein Folding"
    assert first.journal == "Journal of Synthetic Biology"
    assert first.authors == [
        {"family": "Lovelace", "given": "Ada"},
        {"family": "Turing", "given": "Alan M."},
        {"literal": "The Synthetic Consortium"},
    ]
    assert first.pages == "100-110" and first.issue == "3" and first.year == 2023
    assert first.tags == ["graphs", "proteins"] and first.extra == {"note": "An extra field"}
    assert second.entry_type == "inproceedings" and second.booktitle == "Proc. of Things"
    assert second.title == "On Müller's Conjecture"
    assert second.authors == [{"family": "Müller", "given": "Jörg"}]


@pytest.mark.parametrize("fmt", ["bibtex", "ris", "csl-json"])
def test_round_trip(fmt: str) -> None:
    writer = {"bibtex": to_bibtex, "ris": to_ris, "csl-json": to_csl_json}[fmt]
    reader = {"bibtex": parse_bibtex, "ris": parse_ris, "csl-json": parse_csl_json}[fmt]
    text = writer([ARTICLE])
    assert detect_format(text) == fmt
    refs, errors = reader(text)
    assert errors == [] and len(refs) == 1
    back = refs[0]
    for name in ("title", "authors", "year", "journal", "volume", "issue", "doi"):
        assert getattr(back, name) == getattr(ARTICLE, name), name
    assert back.pages == "100-110"


def test_ris_parse_and_errors() -> None:
    text = (
        "TY  - CONF\nAU  - Lovelace, Ada\nTI  - A talk\nT2  - Proc. X\nPY  - 2019/01/02\n"
        "SP  - 5\nEP  - 9\nER  - \nAU  - orphan\n"
    )
    refs, errors = parse_ris(text)
    assert refs[0].entry_type == "inproceedings" and refs[0].booktitle == "Proc. X"
    assert refs[0].pages == "5-9" and refs[0].year == 2019
    assert errors == ["Line 9: field before TY"]


def test_csl_json_errors() -> None:
    assert parse_csl_json("{not json")[1][0].startswith("Invalid JSON")
    refs, errors = parse_csl_json('[{"type": "book"}, {"title": "Ok", "type": "book"}]')
    assert len(refs) == 1 and errors == ["Item 1: no title"]
