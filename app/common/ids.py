"""The IDs clients see: a prefix that says what it is, and our UUID."""

import re
from uuid import UUID


def expense_public_id(expense_id: UUID) -> str:
    return f"exp_{expense_id.hex}"


def parse_public_id(prefix: str, value: str) -> UUID | None:
    """None if we could never have created this ID."""
    match = re.fullmatch(rf"{prefix}_([0-9a-f]{{32}})", value)
    return UUID(match[1]) if match else None
