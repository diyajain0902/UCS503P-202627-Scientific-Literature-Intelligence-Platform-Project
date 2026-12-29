"""Builds the expansion's feature services on a container and registers background handlers.

Kept apart from ``container.py`` so the composition root stays readable; every service here is
constructed from the container's shared infrastructure (sessions, search, LLM, extractor, jobs).
Services live in ``container.extras`` and are fetched through the typed accessors below.
"""

from typing import TYPE_CHECKING, Any

from app.core.errors import DependencyUnavailableError

if TYPE_CHECKING:
    from app.container import Container
    from app.discovery.service import DiscoveryService
    from app.references.service import ReferenceService
    from app.services.alerts import AlertService
    from app.services.claims import ClaimService
    from app.services.graph import GraphService
    from app.services.matrix import MatrixService
    from app.services.research import ResearchService
    from app.services.writing import WritingService


def build_platform_services(container: "Container") -> None:
    from app.discovery.service import DiscoveryService, build_providers
    from app.references.service import ReferenceService
    from app.services.alerts import AlertScheduler, AlertService, Mailer
    from app.services.claims import ClaimService
    from app.services.graph import GraphService
    from app.services.matrix import MatrixService
    from app.services.research import ResearchService
    from app.services.writing import WritingService

    extras = container.extras
    if "discovery" not in extras:
        arxiv_search = container.ingestion.search_arxiv if container.arxiv is not None else None
        providers = build_providers(
            container.settings, arxiv_search, extras.get("discovery_transport")
        )
        extras["discovery"] = DiscoveryService(
            container.session_factory,
            providers,
            container.embedder,
            container.access,
            container.ingestion,
        )
    if "references" not in extras:
        extras["references"] = ReferenceService(container.session_factory, container.access)
    if "matrix" not in extras:
        extras["matrix"] = MatrixService(
            container.session_factory, container.access, container.extractor, container.background
        )
    if "research" not in extras:
        extras["research"] = ResearchService(
            container.session_factory,
            container.access,
            container.search,
            container.extractor,
            container.llm,
            container.embedder,
            container.background,
            extras.get("discovery"),
        )
    if "writing" not in extras:
        extras["writing"] = WritingService(
            container.session_factory,
            container.access,
            container.search,
            container.llm,
            container.background,
        )
    if "graph" not in extras:
        extras["graph"] = GraphService(
            container.session_factory, container.access, container.embedder, container.background
        )
    if "claims" not in extras:
        extras["claims"] = ClaimService(
            container.session_factory,
            container.access,
            container.search,
            container.llm,
            container.background,
            extras.get("discovery"),
        )
    if "mailer" not in extras:
        extras["mailer"] = Mailer(container.settings)
    if "alerts" not in extras:
        extras["alerts"] = AlertService(
            container.session_factory,
            extras["discovery"],
            extras["mailer"],
            container.settings.public_base_url,
        )
    if container.settings.alerts_enabled and "scheduler" not in extras:
        extras["scheduler"] = AlertScheduler(
            extras["alerts"], container.settings.alerts_interval_minutes
        )


def _get(container: "Container", name: str) -> Any:
    service = container.extras.get(name)
    if service is None:
        raise DependencyUnavailableError(f"The {name} service is not configured")
    return service


def discovery(container: "Container") -> "DiscoveryService":
    service: DiscoveryService = _get(container, "discovery")
    return service


def references(container: "Container") -> "ReferenceService":
    service: ReferenceService = _get(container, "references")
    return service


def matrix(container: "Container") -> "MatrixService":
    service: MatrixService = _get(container, "matrix")
    return service


def research(container: "Container") -> "ResearchService":
    service: ResearchService = _get(container, "research")
    return service


def writing(container: "Container") -> "WritingService":
    service: WritingService = _get(container, "writing")
    return service


def alerts(container: "Container") -> "AlertService":
    service: AlertService = _get(container, "alerts")
    return service


def graph(container: "Container") -> "GraphService":
    service: GraphService = _get(container, "graph")
    return service


def claims(container: "Container") -> "ClaimService":
    service: ClaimService = _get(container, "claims")
    return service
