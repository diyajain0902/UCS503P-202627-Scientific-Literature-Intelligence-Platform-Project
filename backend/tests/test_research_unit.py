"""Pure helpers of the research service: entity names, evidence tallies, comparison caveats."""

from app.services.research import compare_methodology_rows, entities, summarise_evidence


def test_entities_find_identifiers_not_words() -> None:
    text = "We fine-tune BERT and ResNet-50 on ImageNet-1k and SynthMol-9. The AND of THE data."
    assert entities(text) == ["BERT", "ResNet-50", "ImageNet-1k", "SynthMol-9"]
    assert entities("") == []


def _finding(pid: str, stance: str, conditions: str = "Not reported") -> dict[str, object]:
    return {"paper_id": pid, "title": pid, "stance": stance, "conditions": conditions}


def test_evidence_tally_excludes_unverified() -> None:
    result = summarise_evidence(
        "q",
        [_finding("a", "supports"), _finding("b", "unverified"), _finding("c", "not_addressed")],
    )
    assert result["tally"]["with_evidence"] == 1 and result["tally"]["unverified"] == 1
    assert result["consensus"] == "1 of 1 papers with evidence support it."
    assert result["disagreements"] == []
    none = summarise_evidence("q", [_finding("a", "not_addressed")])
    assert none["consensus"].startswith("No analysed paper")


def test_same_conditions_disagreement() -> None:
    result = summarise_evidence(
        "q", [_finding("a", "supports", "X"), _finding("b", "contradicts", "x")]
    )
    assert "same reported conditions" in result["disagreements"][0]["explanation"]


def test_comparison_shares_names_and_flags_missing_text() -> None:
    def paper(pid: str, dataset: str | None, full: bool = True) -> dict[str, object]:
        fields = (
            {"dataset": {"status": "found", "value": dataset, "citations": []}} if dataset else {}
        )
        return {"paper_id": pid, "title": pid, "has_full_text": full, "fields": fields}

    result = compare_methodology_rows(
        [paper("a", "CIFAR-10 images"), paper("b", "CIFAR-10"), paper("c", None, full=False)]
    )
    assert result["shared"]["dataset"] == ["CIFAR-10"]
    assert not any("not directly comparable" in c for c in result["caveats"])
    assert any("no full text" in c for c in result["caveats"])
