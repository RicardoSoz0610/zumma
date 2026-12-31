"""Public service. The only one that clients can reach."""

from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.common.auth import CompanyId
from app.common.errors import ErrorBody
from app.common.schemas import Page
from app.common.web import Engine, create_service
from app.expenses.schemas import Expense, ExpenseCreate, ExpenseListParams
from app.expenses.service import create_expense, get_expense, list_expenses
from app.webhooks.events import list_events
from app.webhooks.schemas import Event, EventListParams

router = APIRouter(prefix="/v1", responses={"4XX": {"model": ErrorBody}})


@router.post(
    "/expenses",
    status_code=201,
    responses={200: {"model": Expense, "description": "You already sent it"}},
)
async def post_expense(
    company_id: CompanyId, engine: Engine, data: ExpenseCreate, response: Response
) -> Expense:
    row, created = await create_expense(engine, company_id, data)
    response.status_code = 201 if created else 200
    return Expense.from_row(row)


@router.get("/expenses")
async def get_expenses(
    company_id: CompanyId, engine: Engine, params: Annotated[ExpenseListParams, Query()]
) -> Page[Expense]:
    rows, has_more = await list_expenses(engine, company_id, params)
    return Page(url="/v1/expenses", has_more=has_more, data=[Expense.from_row(row) for row in rows])


@router.get("/expenses/{expense_id}")
async def get_one_expense(company_id: CompanyId, engine: Engine, expense_id: str) -> Expense:
    return Expense.from_row(await get_expense(engine, company_id, expense_id))


@router.get("/events")
async def get_events(
    company_id: CompanyId, engine: Engine, params: Annotated[EventListParams, Query()]
) -> Page[Event]:
    rows, has_more = await list_events(engine, company_id, params)
    return Page(url="/v1/events", has_more=has_more, data=[Event.from_row(row) for row in rows])


app = create_service("Expenses API")
app.include_router(router)
