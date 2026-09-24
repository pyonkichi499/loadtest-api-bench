import uuid

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    age: Mapped[int] = mapped_column(Integer, nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)


class UserSchema(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str = Field(json_schema_extra={"format": "uuid"})
    name: str
    age: int
    email: str = Field(json_schema_extra={"format": "email"})


class StatsSchema(BaseModel):
    count: int
    avg_age: float | None


class HealthResponse(BaseModel):
    status: str


class ErrorResponse(BaseModel):
    detail: str
