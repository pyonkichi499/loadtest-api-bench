import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from loadtest_api.dependencies import get_db_accessor
from loadtest_api.models.user import ErrorResponse, HealthResponse, StatsSchema, UserSchema
from loadtest_api.repositories.base import DBAccessor

router = APIRouter()


@router.get(
    "/health",
    response_model=HealthResponse,
    operation_id="healthCheck",
    summary="Health check endpoint",
    tags=["health"],
)
async def health_check() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get(
    "/users/search",
    response_model=list[UserSchema],
    operation_id="searchUsers",
    summary="Search users by name (partial match, no index)",
    tags=["users"],
)
async def search_users(
    name: Annotated[str, Query(min_length=1)],
    db: DBAccessor = Depends(get_db_accessor),
) -> list[UserSchema]:
    return await db.search_users(name=name)


@router.get(
    "/users/stats",
    response_model=StatsSchema,
    operation_id="getUserStats",
    summary="Get user statistics (COUNT, AVG)",
    tags=["users"],
)
async def get_user_stats(
    db: DBAccessor = Depends(get_db_accessor),
) -> StatsSchema:
    return await db.get_stats()


@router.get(
    "/users/{user_id}",
    response_model=UserSchema,
    operation_id="getUserById",
    summary="Get a user by ID (PK lookup)",
    tags=["users"],
    responses={404: {"model": ErrorResponse, "description": "User not found"}},
)
async def get_user_by_id(
    user_id: uuid.UUID,
    db: DBAccessor = Depends(get_db_accessor),
) -> UserSchema:
    # DB には小文字ハイフン区切りの文字列で保存しているため正規化して渡す
    user = await db.get_user_by_id(str(user_id))
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@router.get(
    "/users",
    response_model=list[UserSchema],
    operation_id="listUsers",
    summary="List users with limit",
    tags=["users"],
)
async def list_users(
    limit: Annotated[int, Query(ge=1, le=1000)] = 100,
    db: DBAccessor = Depends(get_db_accessor),
) -> list[UserSchema]:
    return await db.list_users(limit=limit)
