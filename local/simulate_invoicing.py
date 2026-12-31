"""Plays the part of the invoicing process, which already exists in production.

It takes every expense without a result and reports one. The merchant "Unknown Store" fails.
"""

import os

import httpx
from sqlalchemy import create_engine, select

from app.common.config import get_settings
from app.common.ids import expense_public_id
from app.common.tables import expenses


def main() -> None:
    engine = create_engine(get_settings().database_url)
    with engine.connect() as connection:
        waiting = connection.execute(
            select(expenses)
            .where(expenses.c.status.in_(["received", "processing"]))
            .order_by(expenses.c.created_at)
        ).all()
    engine.dispose()

    with httpx.Client(base_url=os.environ["INTERNAL_URL"], timeout=15) as internal:

        def report(expense, **change) -> None:
            path = f"/internal/v1/expenses/{expense_public_id(expense.id)}/status"
            body = {"company_id": str(expense.company_id)} | change
            internal.post(path, json=body).raise_for_status()

        for expense in waiting:
            if expense.status == "received":
                report(expense, status="processing")
            if expense.merchant == "Unknown Store":
                report(
                    expense,
                    status="failed",
                    failure_code="merchant_not_found",
                    failure_message="We could not find this merchant. Check its name.",
                )
            else:
                report(expense, status="invoiced", invoice_id=f"inv_{expense.id.hex}")
    print(f"{len(waiting)} expenses processed")


if __name__ == "__main__":
    main()
