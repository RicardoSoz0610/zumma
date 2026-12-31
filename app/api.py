"""Public service. The only one that clients can reach."""

from fastapi import APIRouter, Response

from app.auth import CompanyId
from app.errors import ErrorBody
from app.expenses import create_expense
from app.schemas import Expense, ExpenseCreate
from app.service import Engine, create_service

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


app = create_service("Expenses API")
app.include_router(router)
