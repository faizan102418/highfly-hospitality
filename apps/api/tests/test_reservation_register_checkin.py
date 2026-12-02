import unittest
from datetime import date, timedelta
from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.db import Base
from app.main import check_in_reservation, reservation_register
from app.models import BusinessDateState, Guest, Reservation, ReservationRoom, Role, Room, RoomType, User
from app.pms_core import Stay
from app.tenancy import Property
from tenant_test_support import ensure_test_property, ensure_test_property_access


class ReservationRegisterCheckInTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)
        self.db = Session(self.engine)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.close)
        self.property = ensure_test_property(self.db)
        self.other = Property(organization_id=self.property.organization_id, name="Other hotel", code="OTHER", slug="other")
        role = Role(name="admin")
        self.db.add_all([role, self.other])
        self.db.flush()
        self.user = User(username="reception-test", password_hash="unused", role_id=role.id)
        self.guest = Guest(property_id=self.property.id, full_name="Amina Khan")
        self.other_guest = Guest(property_id=self.other.id, full_name="Amina Khan")
        room_type = RoomType(property_id=self.property.id, name="Standard", base_rate=Decimal("100"))
        self.db.add_all([self.user, self.guest, self.other_guest, room_type])
        self.db.flush()
        ensure_test_property_access(self.db, self.user.id, self.property.id)
        self.room = Room(property_id=self.property.id, room_type_id=room_type.id, number="S-101", status="reserved")
        self.day = date(2034, 4, 8)
        self.db.add_all([self.room, BusinessDateState(property_id=self.property.id, current_business_date=self.day)])
        self.db.flush()

    def reservation(self, guest, day=None, status="reserved"):
        day = day or self.day
        record = Reservation(property_id=guest.property_id, guest_id=guest.id, check_in=day,
                             check_out=day + timedelta(days=2), status=status)
        self.db.add(record)
        self.db.flush()
        return record

    def register(self, **kwargs):
        params = dict(q=None, scope="all", guest_id=None, limit=25, offset=0, db=self.db, user=self.user)
        return reservation_register(**(params | kwargs))

    def test_pagination_and_filters_are_property_scoped(self):
        first = self.reservation(self.guest)
        second = self.reservation(self.guest)
        self.reservation(self.guest, status="checked_out")
        self.reservation(self.other_guest)
        self.db.add(ReservationRoom(reservation_id=second.id, room_id=self.room.id))
        self.db.flush()
        first_page = self.register(q="Amina", scope="active", limit=1)
        second_page = self.register(q="Amina", scope="active", limit=1, offset=1)
        self.assertEqual(first_page["total"], 2)
        self.assertEqual(first_page["items"][0].id, second.id)
        self.assertEqual(second_page["items"][0].id, first.id)
        self.assertEqual(self.register(q="S-101")["items"][0].id, second.id)
        self.assertEqual(self.register(guest_id=self.other_guest.id)["total"], 0)
        self.assertEqual(self.register(guest_id=self.guest.id, scope="history")["total"], 1)

    def test_check_in_uses_property_business_date_and_records_timestamp(self):
        reservation = self.reservation(self.guest)
        self.db.add(ReservationRoom(reservation_id=reservation.id, room_id=self.room.id))
        stay = Stay(reservation_id=reservation.id, room_id=self.room.id, guest_id=self.guest.id,
                    status="reserved", check_in=reservation.check_in, check_out=reservation.check_out,
                    agreed_rate=Decimal("100"))
        self.db.add(stay)
        self.db.flush()
        self.room.status = "dirty"
        with self.assertRaises(HTTPException) as blocked:
            check_in_reservation(reservation.id, self.db, self.user)
        self.assertEqual(blocked.exception.status_code, 409)
        self.assertEqual(reservation.status, "reserved")
        self.room.status = "reserved"
        checked_in = check_in_reservation(reservation.id, self.db, self.user)
        self.assertEqual(checked_in.status, "checked_in")
        self.assertEqual(self.room.status, "occupied")
        self.assertIsNotNone(reservation.checked_in_at)
        self.assertEqual(reservation.checked_in_at, stay.actual_check_in)
        with self.assertRaises(HTTPException) as duplicate:
            check_in_reservation(reservation.id, self.db, self.user)
        self.assertEqual(duplicate.exception.status_code, 409)
