from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.enums import PanelState, Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.blind import PanelDetail, PanelInput, PanelItem
from src.services import blind_panels


router = APIRouter(prefix="/blind-panels", tags=["Blind harmonic selection"])


@router.post("", response_model=PanelDetail, status_code=201)
def register(
    data: PanelInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"blind-register:{user['id']}", 20):
        raise Problem(429, "panel_limited", "Blind panel quota reached.")
    return blind_panels.register(data, user["id"], key)


@router.get("", response_model=list[PanelItem])
def list_panels(
    state: PanelState | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return blind_panels.list_panels(state, limit, offset)


@router.get("/{panel_id}", response_model=PanelDetail)
def detail(panel_id: UUID, _user=Depends(current_user)):
    return blind_panels.detail(panel_id)


@router.post("/{panel_id}/reveal", response_model=PanelDetail)
def reveal(panel_id: UUID, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"blind-reveal:{user['id']}", 20):
        raise Problem(429, "panel_limited", "Blind panel quota reached.")
    return blind_panels.reveal(panel_id, user["id"])
