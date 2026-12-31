"""What clients send and receive about expenses. API.md describes it for them."""

import re
from datetime import date, datetime, timedelta, timezone
from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictInt,
    model_validator,
)
from sqlalchemy import Row

from app.common.ids import expense_public_id
from app.common.schemas import ListParams, Name, Text, Timestamp

# Cancun is where a day starts first in Mexico. It is UTC-5 all year.
EARLIEST_MEXICO = timezone(timedelta(hours=-5))
MAX_AMOUNT = 99_999_999_999


def check_date_format(value: object) -> object:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        raise ValueError("it must be YYYY-MM-DD")
    return value


def check_not_future(value: date) -> date:
    if value > datetime.now(EARLIEST_MEXICO).date():
        raise ValueError("it is in the future")
    return value


PurchaseDate = Annotated[date, BeforeValidator(check_date_format), AfterValidator(check_not_future)]
Status = Literal["received", "processing", "invoiced", "failed"]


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


class ExpenseListParams(ListParams):
    status: Status | None = None
    external_id: Text | None = None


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
