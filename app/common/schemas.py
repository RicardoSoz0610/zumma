"""Types and shapes that every endpoint shares."""

from datetime import UTC, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, PlainSerializer


def check_text(value: str) -> str:
    if "\x00" in value:  # PostgreSQL cannot store it.
        raise ValueError("it contains a null character")
    return value


def check_not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("it is blank")
    return value


Text = Annotated[str, AfterValidator(check_text)]
Name = Annotated[Text, Field(min_length=1, max_length=255), AfterValidator(check_not_blank)]
Timestamp = Annotated[
    datetime,
    PlainSerializer(lambda value: value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")),
]


class ListParams(BaseModel):
    """An unknown filter is an error. Ignoring it would return everything."""

    model_config = ConfigDict(extra="forbid")

    limit: Annotated[int, Field(ge=1, le=100)] = 10
    starting_after: str | None = None
    created_gte: Annotated[AwareDatetime | None, Field(alias="created[gte]")] = None
    created_lt: Annotated[AwareDatetime | None, Field(alias="created[lt]")] = None


class Page[Item](BaseModel):
    object: Literal["list"] = "list"
    url: str
    has_more: bool
    data: list[Item]
