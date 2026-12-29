"""Registers the expansion's API routers (kept apart from main.py for readability)."""

from fastapi import FastAPI


def include_platform_routers(app: FastAPI) -> None:
    from app.api.v1 import (
        alerts,
        discovery,
        knowledge,
        matrix,
        organise,
        references,
        research,
        writing,
    )

    for module in (organise, discovery, references, matrix, research, writing, alerts, knowledge):
        app.include_router(module.router, prefix="/api/v1")
