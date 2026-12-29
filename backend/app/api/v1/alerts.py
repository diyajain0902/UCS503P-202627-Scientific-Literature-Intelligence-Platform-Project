"""Alerts (subscriptions) and in-app notifications."""

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Response, status
from pydantic import BaseModel, Field

from app.api.v1.deps import ERRORS, AIUserDep, ContainerDep, UserDep
from app.services.platform import alerts

router = APIRouter(tags=["alerts"], responses={**ERRORS, 409: ERRORS[404]})


class SubscriptionIn(BaseModel):
    kind: Literal["topic", "keyword", "author", "paper_citations"]
    value: str = Field(min_length=2, max_length=400)
    label: str | None = Field(default=None, max_length=300)


class SubscriptionUpdate(BaseModel):
    active: bool | None = None
    label: str | None = Field(default=None, max_length=300)


class MarkRead(BaseModel):
    ids: list[uuid.UUID] | None = Field(default=None, max_length=500)


@router.get("/alerts")
def list_alerts(container: ContainerDep, user: UserDep) -> list[dict[str, Any]]:
    return alerts(container).subscriptions(user.id)


@router.post("/alerts", status_code=status.HTTP_201_CREATED)
def subscribe(body: SubscriptionIn, container: ContainerDep, user: UserDep) -> dict[str, Any]:
    return alerts(container).subscribe(user.id, body.kind, body.value, body.label)


@router.patch("/alerts/{sub_id}")
def update_alert(
    sub_id: uuid.UUID, body: SubscriptionUpdate, container: ContainerDep, user: UserDep
) -> dict[str, Any]:
    return alerts(container).update_subscription(user.id, sub_id, body.active, body.label)


@router.delete("/alerts/{sub_id}", status_code=status.HTTP_204_NO_CONTENT)
def unsubscribe(sub_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    alerts(container).unsubscribe(user.id, sub_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/alerts/check")
def check_now(
    container: ContainerDep, user: AIUserDep, sub_id: uuid.UUID | None = None
) -> dict[str, Any]:
    return alerts(container).check(user.id, sub_id)


@router.get("/notifications")
def notifications(
    container: ContainerDep, user: UserDep, unread_only: bool = False, limit: int = 50
) -> dict[str, Any]:
    return alerts(container).notifications(user.id, unread_only, limit)


@router.post("/notifications/read")
def mark_read(body: MarkRead, container: ContainerDep, user: UserDep) -> dict[str, int]:
    return {"updated": alerts(container).mark_read(user.id, body.ids)}


@router.delete("/notifications/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_notification(note_id: uuid.UUID, container: ContainerDep, user: UserDep) -> Response:
    alerts(container).delete_notification(user.id, note_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
