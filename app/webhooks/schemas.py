"""What clients receive about events, in a webhook or in GET /v1/events."""

from typing import Literal

from pydantic import BaseModel
from sqlalchemy import Row

from app.common.ids import expense_public_id
from app.common.schemas import ListParams, Timestamp

ResultType = Literal["expense.invoiced", "expense.failed"]


class EventListParams(ListParams):
    type: ResultType | None = None


class RelatedObject(BaseModel):
    id: str
    type: Literal["expense"] = "expense"
    url: str


class Event(BaseModel):
    """It has only our own IDs, so it carries no fiscal data."""

    id: str
    object: Literal["event"] = "event"
    type: ResultType
    created: Timestamp
    related_object: RelatedObject

    @classmethod
    def from_row(cls, row: Row) -> "Event":
        expense_id = expense_public_id(row.expense_id)
        return cls(
            id=f"evt_{row.id.hex}",
            type=row.type,
            created=row.created_at,
            related_object=RelatedObject(id=expense_id, url=f"/v1/expenses/{expense_id}"),
        )
