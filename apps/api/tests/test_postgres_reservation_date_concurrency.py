"""PostgreSQL concurrency coverage for overlapping reservation date amendments."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from decimal import Decimal
from threading import Barrier
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import BusinessDateState, Guest, Reservation, ReservationRoom, Role, Room, RoomType, User
from app.models import StayRateSegment
from app.pms_core import Stay
from app.reservation_workflows import ReservationUpdate, update_reservation
from app.tenancy import PropertyUserAccess
from tenant_test_support import ensure_test_property


class PostgreSQLReservationDateConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if engine.dialect.name != "postgresql":
            raise unittest.SkipTest("HMS_DATABASE_URL is not PostgreSQL")

    def test_concurrent_date_amendments_cannot_overlap_one_room(self):
        suffix = uuid4().hex[:10]
        start = date.today() + timedelta(days=40)
        with Session(engine) as db:
            property_ = ensure_test_property(db)
            business = db.scalar(select(BusinessDateState).where(
                BusinessDateState.property_id == property_.id
            ))
            if business is None:
                db.add(BusinessDateState(
                    property_id=property_.id,
                    current_business_date=date.today(),
                ))
            else:
                business.current_business_date = date.today()
            role = db.scalar(select(Role).where(Role.name == "admin"))
            if role is None:
                role = Role(name="admin")
                db.add(role)
                db.flush()
            user = User(username=f"date-race-{suffix}", password_hash="test", role_id=role.id)
            guest = Guest(property_id=property_.id, full_name=f"Date race guest {suffix}")
            room_type = RoomType(
                property_id=property_.id,
                name=f"Date race type {suffix}",
                base_rate=Decimal("100.00"),
            )
            db.add_all([user, guest, room_type])
            db.flush()
            db.add(PropertyUserAccess(
                user_id=user.id,
                property_id=property_.id,
                access_scope="property",
                is_primary=True,
            ))
            room = Room(
                property_id=property_.id,
                room_type_id=room_type.id,
                number=f"DR-{suffix}",
                status="reserved",
            )
            db.add(room)
            db.flush()

            first = Reservation(
                property_id=property_.id,
                guest_id=guest.id,
                check_in=start,
                check_out=start + timedelta(days=1),
                status="reserved",
            )
            second = Reservation(
                property_id=property_.id,
                guest_id=guest.id,
                check_in=start + timedelta(days=3),
                check_out=start + timedelta(days=4),
                status="reserved",
            )
            db.add_all([first, second])
            db.flush()
            stays = [
                Stay(
                    reservation_id=first.id, room_id=room.id, guest_id=guest.id,
                    status="reserved", check_in=first.check_in, check_out=first.check_out,
                    agreed_rate=Decimal("100.00"), deposit_required=Decimal("100.00"),
                ),
                Stay(
                    reservation_id=second.id, room_id=room.id, guest_id=guest.id,
                    status="reserved", check_in=second.check_in, check_out=second.check_out,
                    agreed_rate=Decimal("100.00"), deposit_required=Decimal("100.00"),
                ),
            ]
            db.add_all(stays)
            db.flush()
            for stay in stays:
                db.add(StayRateSegment(
                    stay_id=stay.id,
                    from_date=stay.check_in,
                    to_date=stay.check_out,
                    rate=Decimal("100.00"),
                    source="reservation",
                ))
            db.add_all([
                ReservationRoom(reservation_id=first.id, room_id=room.id),
                ReservationRoom(reservation_id=second.id, room_id=room.id),
            ])
            db.commit()
            user_id = user.id
            reservation_ids = [first.id, second.id]

        barrier = Barrier(2)

        def amend(index):
            with Session(engine) as db:
                user = db.get(User, user_id)
                barrier.wait(timeout=15)
                try:
                    if index == 0:
                        update_reservation(
                            reservation_ids[index],
                            ReservationUpdate(check_out=start + timedelta(days=3)),
                            db,
                            user,
                        )
                    else:
                        update_reservation(
                            reservation_ids[index],
                            ReservationUpdate(check_in=start + timedelta(days=2)),
                            db,
                            user,
                        )
                    return "success"
                except HTTPException as exc:
                    db.rollback()
                    return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(amend, [0, 1]))

        self.assertEqual(outcomes.count("success"), 1, repr(outcomes))
        self.assertEqual(outcomes.count(409), 1, repr(outcomes))
        with Session(engine) as db:
            rows = db.scalars(
                select(Reservation).where(Reservation.id.in_(reservation_ids))
            ).all()
            ordered = sorted(rows, key=lambda item: item.check_in)
            self.assertLessEqual(ordered[0].check_out, ordered[1].check_in)
            stays = db.scalars(
                select(Stay).where(Stay.reservation_id.in_(reservation_ids))
            ).all()
            for stay in stays:
                parent = db.get(Reservation, stay.reservation_id)
                self.assertEqual(stay.check_in, parent.check_in)
                self.assertEqual(stay.check_out, parent.check_out)
