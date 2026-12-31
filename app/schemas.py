"""What clients send and receive. API.md describes it for them."""

import re
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    StrictInt,
    model_validator,
)
from sqlalchemy import Row

# Cancun is where a day starts first in Mexico. It is UTC-5 all year.
EARLIEST_MEXICO = timezone(timedelta(hours=-5))
MAX_AMOUNT = 99_999_999_999


def check_text(value: str) -> str:
    if "\x00" in value:  # PostgreSQL cannot store it.
        raise ValueError("it contains a null character")
    return value


def check_not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("it is blank")
    return value


def check_date_format(value: object) -> object:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("it must be YYYY-MM-DD")
    return value


def check_not_future(value: date) -> date:
    if value > datetime.now(EARLIEST_MEXICO).date():
        raise ValueError("it is in the future")
    return value


Text = Annotated[str, AfterValidator(check_text)]
Name = Annotated[Text, Field(min_length=1, max_length=255), AfterValidator(check_not_blank)]
PurchaseDate = Annotated[date, BeforeValidator(check_date_format), AfterValidator(check_not_future)]
Timestamp = Annotated[
    datetime,
    PlainSerializer(lambda value: value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")),
]
Status = Literal["received", "processing", "invoiced", "failed"]


ResultType = Literal["expense.invoiced", "expense.failed"]


class ExpenseCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    external_id: Name
    merchant: Name
    amount: Annotated[StrictInt, Field(gt=0, le=MAX_AMOUNT, description="In cents")]
    currency: Literal["mxn"] = "mxn"
    date: PurchaseDate
    metadata: Annotated[
        dict[
            Annotated[Text, Field(min_length=1, max_length=40)],
            Annotated[Text, Field(max_length=500)],
        ],
        Field(max_length=50),
    ] = {}


class Expense(BaseModel):
    id: str
    object: Literal["expense"] = "expense"
    external_id: str
    merchant: str
    amount: int
    currency: str
    date: date
    status: Status
    failure_code: str | None
    failure_message: str | None
    invoice_id: str | None
    metadata: dict[str, str]
    created: Timestamp

    @classmethod
    def from_row(cls, row: Row) -> "Expense":
        values = dict(row._mapping)
        return cls(**values | {"id": expense_public_id(row.id), "created": row.created_at})


class ListParams(BaseModel):
    """An unknown filter is an error. Ignoring it would return everything."""

    model_config = ConfigDict(extra="forbid")

    limit: Annotated[int, Field(ge=1, le=100)] = 10
    starting_after: str | None = None
    created_gte: Annotated[AwareDatetime | None, Field(alias="created[gte]")] = None
    created_lt: Annotated[AwareDatetime | None, Field(alias="created[lt]")] = None


class ExpenseListParams(ListParams):
    status: Status | None = None
    external_id: Text | None = None


class EventListParams(ListParams):
    type: ResultType | None = None


class Page[Item](BaseModel):
    object: Literal["list"] = "list"
    url: str
    has_more: bool
    data: list[Item]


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


class StatusChange(BaseModel):
    """What the invoicing process sends. It never reaches clients as it is."""

    model_config = ConfigDict(extra="forbid")

    company_id: UUID
    status: Literal["processing", "invoiced", "failed"]
    invoice_id: Name | None = None
    failure_code: Annotated[str, Field(pattern=r"^[a-z_]{1,64}$")] | None = None
    failure_message: Name | None = None

    @model_validator(mode="after")
    def check_details(self) -> "StatusChange":
        if (self.status == "invoiced") != (self.invoice_id is not None):
            raise ValueError("invoice_id goes with invoiced, and only with it")
        for detail in (self.failure_code, self.failure_message):
            if (self.status == "failed") != (detail is not None):
                raise ValueError(
                    "failure_code and failure_message go with failed, and only with it"
                )
        return self


def expense_public_id(expense_id: UUID) -> str:
    return f"exp_{expense_id.hex}"


def parse_public_id(prefix: str, value: str) -> UUID | None:
    """None if we could never have created this ID."""
    match = re.fullmatch(rf"{prefix}_([0-9a-f]{{32}})", value)
    return UUID(match[1]) if match else None
