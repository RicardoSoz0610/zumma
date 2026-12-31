from typing import Annotated
from uuid import UUID

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select

from app.common.credentials import hash_api_key
from app.common.errors import ApiError
from app.common.web import Engine

bearer = HTTPBearer(auto_error=False, description="Your secret key")


async def authenticate(
    engine: Engine, credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]
) -> UUID:
    """The company of a request comes from its key, and from nowhere else.

    There is no cache, so a revoked key stops working at once.
    """
    company_id = None
    if credentials:
        lookup = select(func.company_for_api_key(hash_api_key(credentials.credentials)))
        async with engine.connect() as connection:
            company_id = await connection.scalar(lookup)
    if company_id is None:
        raise ApiError(
            401,
            "api_key_invalid",
            "The API key is missing, wrong or revoked.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return company_id


CompanyId = Annotated[UUID, Depends(authenticate)]
