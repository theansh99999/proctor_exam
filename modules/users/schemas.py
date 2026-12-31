"""
modules/users/schemas.py
------------------------
Pydantic schemas for User management API v1.
"""
from pydantic import BaseModel, EmailStr, Field, field_validator
from typing import Optional

class UserCreateV1(BaseModel):
    email: EmailStr
    password: str = Field(..., min_length=8)

    @field_validator("password")
    @classmethod
    def _bcrypt_length(cls, value: str) -> str:
        # bcrypt ignores everything past 72 bytes; refuse it instead of silently
        # accepting a password whose tail is never checked.
        if len(value.encode("utf-8")) > 72:
            raise ValueError("Password is too long: only the first 72 bytes are hashed.")
        return value
    name: str = Field(..., min_length=1)
    role: str = Field("candidate", description="super_admin, org_admin, examiner, candidate")
    organization_id: Optional[int] = None

class UserUpdateV1(BaseModel):
    name: Optional[str] = None
    role: Optional[str] = None
    organization_id: Optional[int] = None

class UserOutV1(BaseModel):
    id: int
    email: EmailStr
    name: str
    role: str
    organization_id: Optional[int] = None

    class Config:
        from_attributes = True
