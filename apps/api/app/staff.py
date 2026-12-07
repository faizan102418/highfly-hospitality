from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .auth import hash_password, require_roles
from .db import get_db
from .models import AuditLog, Role, User
from .tenancy import PropertyUserAccess, resolve_authorized_property

router = APIRouter(prefix="/api/staff", tags=["staff"])
StaffRole = Literal["reception", "housekeeping"]


class StaffCreate(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,80}$")
    password: str = Field(min_length=12, max_length=128)
    role: StaffRole


class StaffUpdate(BaseModel):
    password: str | None = Field(default=None, min_length=12, max_length=128)
    disabled: bool | None = None


class StaffResponse(BaseModel):
    id: int
    username: str
    role: StaffRole
    disabled: bool


def manageable_staff(property_id: int):
    shared_users = select(PropertyUserAccess.user_id).where(PropertyUserAccess.property_id != property_id)
    return (
        select(User, Role.name)
        .join(Role, Role.id == User.role_id)
        .join(PropertyUserAccess, PropertyUserAccess.user_id == User.id)
        .where(PropertyUserAccess.property_id == property_id, PropertyUserAccess.is_primary.is_(True),
               Role.name.in_(("reception", "housekeeping")), User.id.not_in(shared_users))
    )


def staff_response(user: User, role: str) -> StaffResponse:
    return StaffResponse(id=user.id, username=user.username, role=role, disabled=user.disabled)


@router.get("", response_model=list[StaffResponse])
def list_staff(db: Session = Depends(get_db), actor: User = Depends(require_roles("admin"))):
    property_ = resolve_authorized_property(db, actor.id)
    return [staff_response(user, role) for user, role in db.execute(manageable_staff(property_.id).order_by(User.username))]


@router.post("", response_model=StaffResponse, status_code=201)
def create_staff(payload: StaffCreate, db: Session = Depends(get_db), actor: User = Depends(require_roles("admin"))):
    property_ = resolve_authorized_property(db, actor.id)
    role = db.scalar(select(Role).where(Role.name == payload.role))
    if not role:
        raise HTTPException(status_code=503, detail="Staff role is not configured")
    staff = User(username=payload.username, password_hash=hash_password(payload.password), role_id=role.id)
    try:
        db.add(staff)
        db.flush()
        db.add(PropertyUserAccess(user_id=staff.id, property_id=property_.id, access_scope="property", is_primary=True))
        db.add(AuditLog(property_id=property_.id, user_id=actor.id, action="create_staff", entity_type="user", entity_id=str(staff.id)))
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="That username is unavailable")
    return staff_response(staff, role.name)


@router.patch("/{user_id}", response_model=StaffResponse)
def update_staff(user_id: int, payload: StaffUpdate, db: Session = Depends(get_db), actor: User = Depends(require_roles("admin"))):
    property_ = resolve_authorized_property(db, actor.id)
    row = db.execute(manageable_staff(property_.id).where(User.id == user_id).with_for_update(of=User)).one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Staff account not found")
    staff, role = row
    changed = payload.password is not None or (payload.disabled is not None and staff.disabled != payload.disabled)
    if changed:
        if payload.password is not None:
            staff.password_hash = hash_password(payload.password)
        if payload.disabled is not None:
            staff.disabled = payload.disabled
        staff.auth_version += 1
        db.add(AuditLog(property_id=property_.id, user_id=actor.id, action="update_staff", entity_type="user", entity_id=str(staff.id)))
        db.commit()
    return staff_response(staff, role)
