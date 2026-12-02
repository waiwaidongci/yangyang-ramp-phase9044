from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums import PanelState


class PanelInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: UUID
    candidates: list[int] = Field(min_length=2, max_length=6)
    holdout_tides: int = Field(default=6, ge=1, le=60)


class PanelItem(BaseModel):
    id: UUID
    dataset_id: UUID
    candidates: list[int]
    holdout_ids: list[str]
    state: PanelState
    # 揭晓前恒为 None：盲测高度与成绩在揭晓前一律藏住。
    result: dict[str, Any] | None
    holdout_remaining: int | None
    suspended_reason: str | None
    created_at: datetime
    revealed_at: datetime | None


class PanelDetail(PanelItem):
    pass
