"""PostgreSQL race coverage for competing reservation room replacements."""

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
from app.pms_core import Stay
from app.reservation_workflows import RoomAssignmentsUpdate, StayRoomAssignment, replace_reservation_rooms
from app.tenancy import PropertyUserAccess
from tenant_test_support import ensure_test_property


class PostgreSQLRoomAssignmentConcurrencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if engine.dialect.name != "postgresql":
            raise unittest.SkipTest("HMS_DATABASE_URL is not PostgreSQL")

    def test_only_one_reservation_can_claim_a_shared_replacement_room(self):
        suffix = uuid4().hex[:10]
        with Session(engine) as db:
            property_ = ensure_test_property(db)
            business_state = db.scalar(select(BusinessDateState).where(
                BusinessDateState.property_id == property_.id
            ))
            if business_state is None:
                business_state = BusinessDateState(
                    property_id=property_.id,
                    current_business_date=date.today(),
                )
                db.add(business_state)
            else:
                business_state.current_business_date = date.today()

            role = db.scalar(select(Role).where(Role.name == "admin"))
            if role is None:
                role = Role(name="admin")
                db.add(role)
                db.flush()
            user = User(username=f"room-race-{suffix}", password_hash="test", role_id=role.id)
            db.add(user)
            db.flush()
            db.add(PropertyUserAccess(
                user_id=user.id,
                property_id=property_.id,
                access_scope="property",
                is_primary=True,
            ))
            guest = Guest(property_id=property_.id, full_name=f"Room race guest {suffix}")
            room_type = RoomType(
                property_id=property_.id,
                name=f"Room race type {suffix}",
                base_rate=Decimal("100.00"),
            )
            db.add_all([guest, room_type])
            db.flush()
            source_rooms = [
                Room(property_id=property_.id, room_type_id=room_type.id, number=f"RR-{suffix}-{i}", status="reserved")
                for i in range(1, 3)
            ]
            target = Room(
                property_id=property_.id,
                room_type_id=room_type.id,
                number=f"RR-{suffix}-TARGET",
                status="available",
            )
            db.add_all([*source_rooms, target])
            db.flush()
            reservations = []
            stays = []
            for index, source in enumerate(source_rooms):
                reservation = Reservation(
                    property_id=property_.id,
                    guest_id=guest.id,
                    check_in=date.today(),
                    check_out=date.today() + timedelta(days=2),
                    status="reserved",
                )
                db.add(reservation)
                db.flush()
                stay = Stay(
                    reservation_id=reservation.id,
                    room_id=source.id,
                    guest_id=guest.id,
                    status="reserved",
                    check_in=reservation.check_in,
                    check_out=reservation.check_out,
                    agreed_rate=Decimal("100.00"),
                )
                db.add_all([
                    stay,
                    ReservationRoom(reservation_id=reservation.id, room_id=source.id),
                ])
                reservations.append(reservation)
                stays.append(stay)
            db.commit()
            user_id = user.id
            property_id = property_.id
            reservation_ids = [item.id for item in reservations]
            stay_ids = [item.id for item in stays]
            source_room_ids = [item.id for item in source_rooms]
            target_id = target.id

        barrier = Barrier(2)

        def attempt(index):
            with Session(engine) as db:
                user = db.get(User, user_id)
                barrier.wait(timeout=10)
                try:
                    replace_reservation_rooms(
                        reservation_ids[index],
                        RoomAssignmentsUpdate(
                            room_ids=[target_id],
                            stay_room_assignments=[
                                StayRoomAssignment(stay_id=stay_ids[index], room_id=target_id)
                            ],
                        ),
                        db,
                        user,
                    )
                    return "success"
                except HTTPException as exc:
                    db.rollback()
                    return exc.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, [0, 1]))

        self.assertEqual(results.count("success"), 1)
        self.assertEqual(results.count(409), 1)
        with Session(engine) as db:
            target_assignments = db.scalars(
                select(ReservationRoom.reservation_id).where(ReservationRoom.room_id == target_id)
            ).all()
            self.assertEqual(len(target_assignments), 1)
            assigned_stays = db.scalars(
                select(Stay).where(Stay.id.in_(stay_ids), Stay.room_id == target_id)
            ).all()
            self.assertEqual(len(assigned_stays), 1)
            self.assertEqual(db.get(Room, target_id).status, "reserved")
