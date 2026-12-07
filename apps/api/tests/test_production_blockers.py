import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

from app.auth import create_access_token, get_current_user, verify_password
from app.db import Base, engine
from app.main import create_reservation
from app.models import BusinessDateState, DepositTransaction, Guest, ReservationRoom, Role, Room, RoomType, User
from app.night_audit import close_day, download_pack
from app.reservation_workflows import ReservationRoomSetup, ReservationWorkflowCreate, create_reservation_workflow
from app.schemas import ReservationCreate
from app.staff import StaffCreate, StaffUpdate, create_staff, list_staff, update_staff
from app.tenancy import Property
from tenant_test_support import ensure_test_property, ensure_test_property_access


def fixture(db):
    suffix = uuid4().hex[:8]
    property_ = ensure_test_property(db)
    for name in ("admin", "reception", "housekeeping"):
        if db.scalar(select(Role).where(Role.name == name)) is None:
            db.add(Role(name=name))
    db.flush()
    admin_role = db.scalar(select(Role.id).where(Role.name == "admin"))
    user = User(username=f"release-{suffix}", password_hash="unused", role_id=admin_role)
    guest = Guest(property_id=property_.id, full_name=f"Test Guest {suffix}")
    room_type = RoomType(property_id=property_.id, name=f"Standard {suffix}", base_rate=Decimal("100"))
    db.add_all([user, guest, room_type])
    db.flush()
    ensure_test_property_access(db, user.id, property_.id)
    room = Room(property_id=property_.id, room_type_id=room_type.id, number=f"R-{suffix}", status="available")
    db.add(room)
    db.commit()
    return user, guest, room


class ReleaseBlockerTests(unittest.TestCase):
    def setUp(self):
        local = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(local)
        self.db = Session(local)
        self.addCleanup(local.dispose)
        self.addCleanup(self.db.close)
        self.user, self.guest, self.room = fixture(self.db)

    def test_staff_reset_disable_and_other_property_boundary(self):
        staff = create_staff(StaffCreate(username="reception-one", password="initial-password", role="reception"), self.db, self.user)
        account = self.db.get(User, staff.id)
        credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=create_access_token(account))
        self.assertEqual(get_current_user(credentials, self.db).id, account.id)
        property_ = ensure_test_property(self.db)
        other = Property(organization_id=property_.organization_id, name="Other hotel", code="OTHER", slug="other")
        other_admin = User(username="other-admin", password_hash="unused", role_id=self.user.role_id)
        self.db.add_all([other, other_admin])
        self.db.flush()
        ensure_test_property_access(self.db, other_admin.id, other.id)
        self.assertEqual(list_staff(self.db, other_admin), [])
        with self.assertRaises(HTTPException) as denied:
            update_staff(staff.id, StaffUpdate(disabled=True), self.db, other_admin)
        self.assertEqual(denied.exception.status_code, 404)
        self.assertFalse(account.disabled)
        update_staff(staff.id, StaffUpdate(password="different-password"), self.db, self.user)
        self.assertTrue(verify_password("different-password", account.password_hash))
        with self.assertRaises(HTTPException):
            get_current_user(credentials, self.db)
        new_credentials = HTTPAuthorizationCredentials(scheme="Bearer", credentials=create_access_token(account))
        self.assertTrue(update_staff(staff.id, StaffUpdate(disabled=True), self.db, self.user).disabled)
        with self.assertRaises(HTTPException):
            get_current_user(new_credentials, self.db)

    def test_reservation_with_deposit_records_received_amount(self):
        day = date.today() + timedelta(days=1)
        self.db.add(BusinessDateState(property_id=self.guest.property_id, current_business_date=date.today()))
        self.db.commit()
        create_reservation_workflow(ReservationWorkflowCreate(
            guest_id=self.guest.id, check_in=day, check_out=day + timedelta(days=1),
            rooms=[ReservationRoomSetup(room_id=self.room.id, agreed_rate=Decimal("100"))],
            deposit_received=Decimal("25"),
        ), self.db, self.user)
        self.assertEqual(self.db.scalar(select(DepositTransaction.amount)), Decimal("25.00"))

    def test_daily_close_serves_all_exports_from_database(self):
        property_ = ensure_test_property(self.db)
        day = date(2030, 8, 1)
        self.db.add(BusinessDateState(property_id=property_.id, current_business_date=day))
        self.db.commit()
        result = close_day(None, self.db, self.user)
        self.assertEqual(result["next_business_date"], day + timedelta(days=1))
        for kind, prefix in {"json": b"{", "xlsx": b"PK", "pdf": b"%PDF"}.items():
            export = download_pack(day, result["pack"][kind], self.user, self.db)
            self.assertTrue(export.body.startswith(prefix))


@unittest.skipUnless(engine.dialect.name == "postgresql", "Requires disposable PostgreSQL")
class BookingConcurrencyTests(unittest.TestCase):
    def test_legacy_and_workflow_cannot_book_the_same_room_concurrently(self):
        with Session(engine) as db:
            user, guest, room = fixture(db)
            ids = user.id, guest.id, room.id
        day = date.today() + timedelta(days=2)
        start = Barrier(2, timeout=10)

        def attempt(use_legacy):
            with Session(engine) as db:
                actor = db.get(User, ids[0])
                start.wait()
                try:
                    booking = dict(guest_id=ids[1], check_in=day, check_out=day + timedelta(days=1))
                    if use_legacy:
                        create_reservation(ReservationCreate(**booking, room_ids=[ids[2]]), db, actor)
                    else:
                        create_reservation_workflow(ReservationWorkflowCreate(
                            **booking, rooms=[ReservationRoomSetup(room_id=ids[2], agreed_rate=Decimal("100"))],
                        ), db, actor)
                    return 201
                except HTTPException as exc:
                    return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, (True, False)))
        self.assertEqual(sorted(results), [201, 409])
        with Session(engine) as db:
            count = db.scalar(select(func.count()).select_from(ReservationRoom).where(ReservationRoom.room_id == ids[2]))
            self.assertEqual(count, 1)
