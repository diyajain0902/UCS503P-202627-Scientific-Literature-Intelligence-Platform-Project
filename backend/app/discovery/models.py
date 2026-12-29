"""Provider-neutral records for academic discovery, identifier normalisation and deduplication.

Deduplication (Feature 1): records describing the same work are merged when they share any
identifier (DOI, arXiv ID, PubMed ID, PMCID, OpenAlex ID, Semantic Scholar ID, CORE ID), or when
their normalised titles match, their years differ by at most one, and their author surnames
overlap. Provider-specific identifiers and provenance are preserved on the merged record.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from typing import Any

ID_KEYS = ("doi", "arxiv", "pmid", "pmcid", "openalex", "s2", "core")

_DOI = re.compile(r"10\.\d{4,9}/\S+", re.IGNORECASE)
_ARXIV_NEW = re.compile(r"(\d{4}\.\d{4,5})(v\d+)?$")
_ARXIV_DOI = re.compile(r"^10\.48550/arxiv\.(.+)$", re.IGNORECASE)
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
_TAG = re.compile(r"<[^>]+>")


def normalize_doi(raw: str | None) -> str | None:
    if not raw:
        return None
    match = _DOI.search(raw.strip())
    if not match:
        return None
    return match.group(0).rstrip(".,;)").lower()


def normalize_arxiv(raw: str | None) -> str | None:
    if not raw:
        return None
    text = raw.strip()
    for prefix in (
        "arxiv:",
        "https://arxiv.org/abs/",
        "http://arxiv.org/abs/",
        "https://arxiv.org/pdf/",
    ):
        if text.lower().startswith(prefix):
            text = text[len(prefix) :]
    text = text.removesuffix(".pdf")
    match = _ARXIV_NEW.search(text)
    if match:
        return match.group(1)
    return text if "/" in text and len(text) < 40 else None


def arxiv_from_doi(doi: str | None) -> str | None:
    match = _ARXIV_DOI.match(doi or "")
    return normalize_arxiv(match.group(1)) if match else None


def normalize_title(title: str | None) -> str:
    text = unicodedata.normalize("NFKD", title or "").encode("ascii", "ignore").decode()
    return _NON_ALNUM.sub(" ", text.lower()).strip()


def strip_markup(text: str | None) -> str | None:
    """Crossref abstracts are JATS XML; keep the text only."""
    if not text:
        return None
    cleaned = " ".join(_TAG.sub(" ", text).split())
    return cleaned or None


def surname(name: str) -> str:
    name = name.strip()
    if "," in name:
        return normalize_title(name.split(",")[0])
    parts = name.split()
    return normalize_title(parts[-1]) if parts else ""


@dataclass
class DiscoveredPaper:
    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    publication_date: str | None = None
    venue: str | None = None
    venue_type: str | None = None
    """``journal``, ``conference``, ``repository`` or None when unknown."""
    publication_type: str | None = None
    abstract: str | None = None
    citation_count: int | None = None
    reference_count: int | None = None
    url: str | None = None
    pdf_url: str | None = None
    open_access: bool | None = None
    fields: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    institutions: list[str] = field(default_factory=list)
    volume: str | None = None
    issue: str | None = None
    pages: str | None = None
    publisher: str | None = None
    ids: dict[str, str] = field(default_factory=dict)
    providers: list[str] = field(default_factory=list)
    provider_ranks: dict[str, int] = field(default_factory=dict)
    citation_counts: dict[str, int] = field(default_factory=dict)
    """Citation count reported by each provider (they differ; shown with their source)."""
    relation: str | None = None
    """Set by citation discovery: ``cites``, ``cited_by``, ``similar`` or ``author_work``."""
    relevance: float | None = None
    explanation: str | None = None
    in_library: str | None = None
    """Paper ID if this work is already in the user's library."""

    def __post_init__(self) -> None:
        clean: dict[str, str] = {}
        for key, value in self.ids.items():
            if not value:
                continue
            if key == "doi":
                normalized = normalize_doi(value)
                if normalized:
                    clean["doi"] = normalized
                    arxiv = arxiv_from_doi(normalized)
                    if arxiv:
                        clean.setdefault("arxiv", arxiv)
            elif key == "arxiv":
                normalized = normalize_arxiv(value)
                if normalized:
                    clean["arxiv"] = normalized
            else:
                clean[key] = str(value).strip()
        self.ids = clean
        self.title = " ".join((self.title or "").split())
        self.authors = [" ".join(a.split()) for a in self.authors if a and a.strip()][:100]
        self.abstract = strip_markup(self.abstract)

    @property
    def key(self) -> str:
        """Stable identity used for feedback, notifications and the UI."""
        for name in ("doi", "arxiv", "pmid", "openalex", "s2", "pmcid", "core"):
            if name in self.ids:
                return f"{name}:{self.ids[name]}"
        return f"title:{normalize_title(self.title)[:200]}:{self.year or ''}"

    @property
    def surnames(self) -> set[str]:
        return {s for s in (surname(a) for a in self.authors) if s}

    def missing_fields(self) -> list[str]:
        return [
            name
            for name in ("authors", "year", "venue", "abstract", "doi")
            if (name == "doi" and "doi" not in self.ids)
            or (name != "doi" and not getattr(self, name))
        ]

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["key"] = self.key
        data["missing_fields"] = self.missing_fields()
        return data


# Merge priority: who is most trusted for each kind of field.
_BIBLIO_PRIORITY = [
    "crossref",
    "pubmed",
    "europepmc",
    "openalex",
    "semantic_scholar",
    "arxiv",
    "core",
]


def _priority(provider: str) -> int:
    return _BIBLIO_PRIORITY.index(provider) if provider in _BIBLIO_PRIORITY else 99


def same_work(a: DiscoveredPaper, b: DiscoveredPaper) -> bool:
    """Any shared identifier that matches means same work. A conflicting identifier means a
    different work, except arXiv DataCite DOIs (10.48550/arXiv...), which legitimately differ from
    the journal DOI of the published version; then the title rule decides."""
    conflict = False
    for key in ID_KEYS:
        if key in a.ids and key in b.ids:
            if a.ids[key].lower() == b.ids[key].lower():
                return True
            if key == "doi" and (arxiv_from_doi(a.ids["doi"]) or arxiv_from_doi(b.ids["doi"])):
                continue
            conflict = True
    if conflict:
        return False
    title_a, title_b = normalize_title(a.title), normalize_title(b.title)
    if not title_a or title_a != title_b or len(title_a) < 12:
        return False
    if a.year and b.year and abs(a.year - b.year) > 1:
        return False
    sa, sb = a.surnames, b.surnames
    return not sa or not sb or bool(sa & sb)


def merge(records: list[DiscoveredPaper]) -> DiscoveredPaper:
    """Merge records of one work: identifiers and provenance are unioned; bibliographic fields come
    from the highest-priority provider that has them; the longest abstract wins; open access is
    true if any provider says so."""
    ordered = sorted(records, key=lambda r: min((_priority(p) for p in r.providers), default=99))
    base = ordered[0]
    merged = DiscoveredPaper(title=base.title, ids={})
    for record in ordered:
        for key, value in record.ids.items():
            merged.ids.setdefault(key, value)
        for provider in record.providers:
            if provider not in merged.providers:
                merged.providers.append(provider)
        merged.provider_ranks.update(record.provider_ranks)
        merged.citation_counts.update(record.citation_counts)
        for name in (
            "year",
            "publication_date",
            "venue",
            "venue_type",
            "publication_type",
            "url",
            "pdf_url",
            "volume",
            "issue",
            "pages",
            "publisher",
            "relation",
            "reference_count",
        ):
            if getattr(merged, name) in (None, "") and getattr(record, name) not in (None, ""):
                setattr(merged, name, getattr(record, name))
        if not merged.authors and record.authors:
            merged.authors = list(record.authors)
        if record.abstract and len(record.abstract) > len(merged.abstract or ""):
            merged.abstract = record.abstract
        if record.open_access:
            merged.open_access = True
        elif merged.open_access is None and record.open_access is False:
            merged.open_access = False
        for name in ("fields", "keywords", "institutions"):
            values: list[str] = getattr(merged, name)
            for value in getattr(record, name):
                if value not in values:
                    values.append(value)
    counts = [c for c in merged.citation_counts.values() if c is not None]
    counts += [r.citation_count for r in records if r.citation_count is not None]
    merged.citation_count = max(counts) if counts else None
    return merged


def deduplicate(records: list[DiscoveredPaper]) -> list[DiscoveredPaper]:
    """Group records of the same work (union-find on ``same_work``) and merge each group.
    Output order follows the first appearance of each group."""
    parent = list(range(len(records)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for i in range(len(records)):
        for j in range(i + 1, len(records)):
            if find(i) != find(j) and same_work(records[i], records[j]):
                parent[find(j)] = find(i)
    groups: dict[int, list[DiscoveredPaper]] = {}
    for index, record in enumerate(records):
        groups.setdefault(find(index), []).append(record)
    return [merge(group) for group in groups.values()]


@dataclass(frozen=True)
class DiscoveryQuery:
    text: str
    mode: str = "all"
    """``all`` (natural language / keywords), ``title``, ``author``, ``doi`` or ``keywords``."""
    year_from: int | None = None
    year_to: int | None = None
    venue: str | None = None
    field: str | None = None
    publication_type: str | None = None
    """``article``, ``conference``, ``preprint``, ``review``, ``book`` (provider-mapped)."""
    open_access: bool = False
    min_citations: int | None = None
    author: str | None = None
    must_mention: tuple[str, ...] = ()
    """Extra terms (dataset, algorithm, methodology) that must appear in title or abstract."""
    sort: str = "relevance"
    page: int = 1
    page_size: int = 10
