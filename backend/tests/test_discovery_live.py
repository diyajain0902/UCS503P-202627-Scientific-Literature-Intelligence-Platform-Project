"""Live checks of each discovery adapter against the real public APIs (``-m network``).

Only a generic query and a public DOI are sent. Not run in CI by default; run manually with
``uv run pytest -m network tests/test_discovery_live.py``. CORE runs only when SLIP_CORE_API_KEY
is set.
"""

import os

import pytest

from app.core.errors import UpstreamError
from app.discovery.models import DiscoveryQuery
from app.discovery.providers import (
    CoreProvider,
    CrossrefProvider,
    EuropePMCProvider,
    HttpProvider,
    OpenAlexProvider,
    PubMedProvider,
    SemanticScholarProvider,
)

pytestmark = pytest.mark.network

QUERY = DiscoveryQuery(text="graph neural networks", page_size=5)
PUBLIC_DOI = "10.1038/nature14539"  # LeCun, Bengio & Hinton, "Deep learning", Nature 2015


@pytest.mark.parametrize(
    "provider_cls",
    [
        OpenAlexProvider,
        CrossrefProvider,
        PubMedProvider,
        EuropePMCProvider,
        SemanticScholarProvider,
    ],
)
def test_live_search(provider_cls: type[HttpProvider]) -> None:
    provider = provider_cls(20)
    try:
        results = provider.search(QUERY)  # type: ignore[attr-defined]
    except UpstreamError as exc:
        if "rate limit" in exc.message:
            pytest.skip(f"{provider.name}: {exc.message}")
        raise
    finally:
        provider.close()
    assert results, f"{provider.name} returned nothing"
    assert all(r.title for r in results)
    assert any(r.year for r in results)


@pytest.mark.parametrize("provider_cls", [OpenAlexProvider, CrossrefProvider])
def test_live_doi_lookup(provider_cls: type[HttpProvider]) -> None:
    provider = provider_cls(20)
    try:
        found = provider.lookup({"doi": PUBLIC_DOI})  # type: ignore[attr-defined]
    except UpstreamError as exc:
        if "rate limit" in exc.message:
            pytest.skip(f"{provider.name}: {exc.message}")
        raise
    finally:
        provider.close()
    assert found is not None and found.ids["doi"] == PUBLIC_DOI
    assert "deep learning" in found.title.lower()


def test_live_core() -> None:
    key = os.environ.get("SLIP_CORE_API_KEY")
    if not key:
        pytest.skip("SLIP_CORE_API_KEY not set")
    provider = CoreProvider(20, api_key=key)
    try:
        assert provider.search(QUERY)
    finally:
        provider.close()


def test_live_semantic_scholar_lookup_and_citations() -> None:
    """S2 does not index every DOI (it 404s on some), so look up an arXiv paper it does hold."""
    provider = SemanticScholarProvider(20, api_key=os.environ.get("SLIP_SEMANTIC_SCHOLAR_API_KEY"))
    try:
        found = provider.lookup({"arxiv": "1706.03762"})
        assert found is not None and "attention" in found.title.lower()
        assert found.ids["arxiv"] == "1706.03762"
        citing = provider.edges({"arxiv": "1706.03762"}, "citations", 5)
        assert citing and all(p.title for p in citing)
    except UpstreamError as exc:
        if "rate limit" in exc.message:
            pytest.skip(exc.message)
        raise
    finally:
        provider.close()
