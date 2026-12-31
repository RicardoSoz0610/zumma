"""Private service. The invoicing process reports results here."""

from fastapi import APIRouter

from app.errors import ErrorBody
from app.schemas import Expense, StatusChange
from app.service import Engine, create_service
from app.statuses import change_status

router = APIRouter(prefix="/internal/v1", responses={"4XX": {"model": ErrorBody}})


@router.post("/expenses/{expense_id}/status")
async def post_status(engine: Engine, expense_id: str, change: StatusChange) -> Expense:
    return Expense.from_row(await change_status(engine, expense_id, change))


app = create_service("Expenses internal API")
app.include_router(router)
