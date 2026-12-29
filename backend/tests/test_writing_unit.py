"""Pure functions behind writing, claim verification and document export."""

import io
import zipfile
from typing import Any

import docx

from app.db.platform_models import ClaimVerdict as V
from app.exports.documents import cited_ids, render, tex, to_docx, to_latex
from app.references.formats import Ref, parse_name
from app.services.claims import (
    combine,
    extract_claims,
    parse_reference_list,
    split_references,
)
from app.services.writing import _merge_sections, _timeline, quality_report

A = "11111111-1111-1111-1111-111111111111"
B = "22222222-2222-2222-2222-222222222222"
REFS = {
    A: Ref(title="Graph things", authors=[parse_name("Ada Lovelace")], year=2020, journal="J X"),
    B: Ref(title="Tree things", authors=[parse_name("Zed Zulu")], year=2019, journal="J Y"),
}
DOC = {
    "id": "d",
    "version": 1,
    "kind": "manuscript",
    "title": "T & 50%",
    "abstract": None,
    "keywords": [],
    "authors": ["Ann Author"],
    "workspace_id": None,
    "project_id": None,
    "sections": [
        {
            "heading": "Intro",
            "content": f"First [[cite:{B}]].\n\nBoth "
            f"[[cite:{A},{B}]] and gone [[cite:33333333-3333-3333-3333-333333333333]].",
        }
    ],
}


def test_render_numeric_and_author_date() -> None:
    ieee = render(DOC, REFS, "ieee")
    assert ieee.sections[0]["paragraphs"] == [
        "First [1].",
        "Both [1], [2] and gone [citation unavailable].",
    ]
    assert [r["text"][:3] for r in ieee.references] == ["[1]", "[2]"]
    assert ieee.missing == ["33333333-3333-3333-3333-333333333333"]
    apa = render(DOC, REFS, "apa")
    assert "(Lovelace, 2020; Zulu, 2019)" in apa.sections[0]["paragraphs"][1]
    assert apa.references[0]["text"].startswith("Lovelace")  # alphabetical
    assert cited_ids(DOC["sections"][0]["content"])[0] == B  # type: ignore[index]


def test_docx_and_latex_exports() -> None:
    word = docx.Document(io.BytesIO(to_docx(render(DOC, REFS, "apa"))))
    assert "T & 50%" in [p.text for p in word.paragraphs]
    archive = zipfile.ZipFile(io.BytesIO(to_latex(DOC, REFS, "springer")))
    main = archive.read("main.tex").decode()
    assert "\\documentclass{llncs}" in main and "T \\& 50\\%" in main
    assert "\\cite{" in main and "[citation unavailable]" in main
    assert archive.read("references.bib").decode().count("@article{") == 2
    assert tex("a_b#c$") == "a\\_b\\#c\\$"


def test_claim_extraction_and_reference_parsing() -> None:
    body, refs = split_references(
        "Depth helps [1, 3-4]. Smith et al. (2019) disagree. Others agree (Lee & Kim, 2018; "
        "Wu, 2020a). No citation here at all, so it is skipped.\n\nREFERENCES\n\n"
        "[1] A. Author, “A study of depth in graphs,” J. X, 2020, doi:10.1234/abcd.5.\n"
        "[3] B. Other. Paper three. arXiv:2101.00001, 2021.\n[4] C. Last. Four. 2019."
    )
    claims, uncited = extract_claims(body)
    assert uncited == 1
    assert [c["number"] for c in claims[0]["citations"]] == [1, 3, 4]
    assert claims[0]["claim"] == "Depth helps."
    assert claims[1]["citations"][0] == {
        "kind": "author_year",
        "author": "Smith",
        "year": 2019,
        "text": "Smith et al. (2019)",
    }
    assert claims[1]["claim"] == "Smith et al. disagree."
    assert {(c["author"], c["year"]) for c in claims[2]["citations"]} == {
        ("Lee", 2018),
        ("Wu", 2020),
    }
    assert claims[2]["claim"] == "Others agree."
    parsed = parse_reference_list(refs)
    assert [r["number"] for r in parsed] == [1, 3, 4]
    assert (
        parsed[0]["doi"] == "10.1234/abcd.5" and parsed[0]["title"] == "A study of depth in graphs"
    )
    assert parsed[1]["arxiv_id"] == "2101.00001" and parsed[2]["year"] == 2019


def test_combine_verdicts() -> None:
    assert combine([V.SUPPORTED, V.NOT_ENOUGH_EVIDENCE], [0.8, 0.5]) == (V.SUPPORTED, 0.8)
    assert combine([V.SUPPORTED, V.CONTRADICTED], [0.8, 0.7])[0] == V.PARTIALLY_SUPPORTED
    assert combine([V.CONTRADICTED, V.CITATION_MISMATCH], [0.7, 0.6])[0] == V.CONTRADICTED
    assert combine([V.CITATION_NOT_FOUND], [0.9])[0] == V.CITATION_NOT_FOUND
    assert (
        combine([V.CITATION_MISMATCH, V.CITATION_NOT_FOUND], [0.6, 0.9])[0] == V.CITATION_MISMATCH
    )
    assert combine([], [])[0] == V.NOT_ENOUGH_EVIDENCE


def test_merge_keeps_edits_and_timeline_template() -> None:
    old: list[dict[str, Any]] = [
        {"id": "1", "key": "background", "content": "mine", "edited": True},
        {"id": "2", "key": "problem", "content": "old"},
        {"id": "3", "key": None, "content": "manual"},
    ]
    new: list[dict[str, Any]] = [
        {"id": "x", "key": "background", "content": "gen"},
        {"id": "y", "key": "problem", "content": "gen2"},
    ]
    merged = _merge_sections(old, new, [])
    assert [s["content"] for s in merged] == ["mine", "gen2", "manual"]
    assert merged[1]["id"] == "2"
    assert _merge_sections(old, new, ["1"])[0]["content"] == "gen"
    timeline = _timeline("Timeline", 24, "t")["content"].split("\n\n")
    assert (
        timeline[0].startswith("Months 1\u20134")
        and timeline[-1].endswith("dissemination.")
        and "\u201324:" in timeline[-1]
    )


def test_quality_report_flags_without_scoring() -> None:
    doc = {
        **DOC,
        "kind": "proposal",
        "sections": [
            {"heading": "Background", "kind": "manual", "content": " ".join(["word"] * 50)},
            {
                "heading": "Problem",
                "kind": "grounded",
                "content": "Generated text. [unsupported: no valid source cited]",
            },
            {"heading": "Empty", "content": ""},
        ],
    }
    report = quality_report(doc, {}, {})
    types = {i["type"] for i in report["issues"]}
    assert {"structure", "uncited", "unsupported", "empty", "long_sentence"} <= types
    assert "not a plagiarism score" in report["note"]
