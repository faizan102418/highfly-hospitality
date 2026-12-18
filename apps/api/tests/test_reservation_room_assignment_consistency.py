"""Reservation room edits must preserve the stay-to-room and room-state invariants."""

import unittest
from unittest.mock import MagicMock
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db import Base
from app.models import AuditLog, BusinessDateState, Guest, Reservation, ReservationRoom, Role, Room, RoomType, User
from app.pms_core import Stay
from app.tenancy import Property
from app.reservation_workflows import RoomAssignmentsUpdate, StayRoomAssignment, lock_reservation_stays, replace_reservation_rooms
from tenant_test_support import ensure_test_property, ensure_test_property_access


class ReservationRoomAssignmentConsistencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=cls.engine)

    @classmethod
    def tearDownClass(cls):
        cls.engine.dispose()

    def setUp(self):
        self.db = Session(self.engine)
        self.property = ensure_test_property(self.db)
        suffix = uuid4().hex[:10]
        role = Role(name=f"room-assignment-{suffix}")
        self.db.add(role)
        self.db.flush()
        self.user = User(username=f"room-assignment-{suffix}", password_hash="test", role_id=role.id)
        self.db.add(self.user)
        self.db.flush()
        ensure_test_property_access(self.db, self.user.id, self.property.id)
        self.guest = Guest(property_id=self.property.id, full_name="Room assignment guest")
        self.room_type = RoomType(property_id=self.property.id, name=f"Room assignment type {suffix}", base_rate=Decimal("100.00"))
        self.db.add_all([self.guest, self.room_type])
        self.db.flush()
        self.rooms = []
        for index in range(1, 5):
            room = Room(property_id=self.property.id, room_type_id=self.room_type.id, number=f"RA-{suffix}-{index}", status="reserved" if index <= 2 else "available")
            self.db.add(room)
            self.rooms.append(room)
        self.db.flush()
        self.reservation = Reservation(
            property_id=self.property.id,
            guest_id=self.guest.id,
            check_in=date.today(),
            check_out=date.today() + timedelta(days=2),
            status="reserved",
        )
        self.db.add(self.reservation)
        business_date_state = self.db.scalar(
            select(BusinessDateState).where(
                BusinessDateState.property_id == self.property.id
            )
        )
        if business_date_state is None:
            self.db.add(
                BusinessDateState(
                    property_id=self.property.id,
                    current_business_date=date.today(),
                )
            )
        else:
            business_date_state.current_business_date = date.today()
        self.db.flush()

    def add_stay(self, room):
        stay = Stay(
            reservation_id=self.reservation.id,
            room_id=room.id,
            guest_id=self.guest.id,
            status="reserved",
            check_in=self.reservation.check_in,
            check_out=self.reservation.check_out,
            agreed_rate=Decimal("100.00"),
        )
        self.db.add(stay)
        self.db.add(ReservationRoom(reservation_id=self.reservation.id, room_id=room.id))
        self.db.flush()
        return stay

    def invoke(self, room_ids, stay_room_assignments=None):
        payload = RoomAssignmentsUpdate(
            room_ids=room_ids,
            stay_room_assignments=stay_room_assignments,
        )
        return replace_reservation_rooms(self.reservation.id, payload, self.db, self.user)

    def tearDown(self):
        self.db.rollback()
        self.db.close()



    def test_reservation_stay_lock_helper_uses_ordered_refreshed_row_locks(self):
        db = MagicMock()
        db.scalars.return_value.all.return_value = []
        self.assertEqual(lock_reservation_stays(db, 41), [])
        statement = db.scalars.call_args.args[0]
        self.assertIsNotNone(statement._for_update_arg)
        self.assertTrue(statement.get_execution_options().get("populate_existing"))
        self.assertIn("ORDER BY stays.id", str(statement))

    def test_empty_room_assignment_payload_is_rejected_by_schema(self):
        with self.assertRaises(ValidationError):
            RoomAssignmentsUpdate(room_ids=[])

    def test_single_stay_room_replacement_updates_both_assignment_records(self):
        stay = self.add_stay(self.rooms[0])
        result = self.invoke([self.rooms[2].id])
        self.assertEqual(stay.room_id, self.rooms[2].id)
        self.assertEqual(
            self.db.scalars(select(ReservationRoom.room_id).where(ReservationRoom.reservation_id == self.reservation.id)).all(),
            [self.rooms[2].id],
        )
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "available")
        self.assertEqual(self.db.get(Room, self.rooms[2].id).status, "reserved")
        self.assertEqual(result["stay_room_assignments"], {stay.id: self.rooms[2].id})


    def test_explicit_mapping_can_swap_stays_between_existing_rooms(self):
        first = self.add_stay(self.rooms[0])
        second = self.add_stay(self.rooms[1])
        self.invoke(
            [self.rooms[0].id, self.rooms[1].id],
            [
                StayRoomAssignment(stay_id=first.id, room_id=self.rooms[1].id),
                StayRoomAssignment(stay_id=second.id, room_id=self.rooms[0].id),
            ],
        )
        self.assertEqual(first.room_id, self.rooms[1].id)
        self.assertEqual(second.room_id, self.rooms[0].id)
        self.assertEqual(
            set(self.db.scalars(select(ReservationRoom.room_id).where(
                ReservationRoom.reservation_id == self.reservation.id
            )).all()),
            {self.rooms[0].id, self.rooms[1].id},
        )

    def test_multi_stay_replacement_requires_explicit_stay_mapping(self):
        first = self.add_stay(self.rooms[0])
        second = self.add_stay(self.rooms[1])
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([self.rooms[2].id, self.rooms[3].id])
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertIn("stay_room_assignments", rejected.exception.detail)
        self.assertEqual(first.room_id, self.rooms[0].id)
        self.assertEqual(second.room_id, self.rooms[1].id)


    def test_repeating_identical_explicit_mapping_is_idempotent(self):
        first = self.add_stay(self.rooms[0])
        second = self.add_stay(self.rooms[1])
        mapping = [
            StayRoomAssignment(stay_id=first.id, room_id=self.rooms[2].id),
            StayRoomAssignment(stay_id=second.id, room_id=self.rooms[3].id),
        ]
        self.invoke([self.rooms[2].id, self.rooms[3].id], mapping)
        self.invoke([self.rooms[2].id, self.rooms[3].id], mapping)
        self.assertEqual(first.room_id, self.rooms[2].id)
        self.assertEqual(second.room_id, self.rooms[3].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "available")
        self.assertEqual(self.db.get(Room, self.rooms[1].id).status, "available")

    def test_multi_stay_replacement_applies_explicit_mapping(self):
        first = self.add_stay(self.rooms[0])
        second = self.add_stay(self.rooms[1])
        result = self.invoke(
            [self.rooms[2].id, self.rooms[3].id],
            [
                StayRoomAssignment(stay_id=first.id, room_id=self.rooms[3].id),
                StayRoomAssignment(stay_id=second.id, room_id=self.rooms[2].id),
            ],
        )
        self.assertEqual(first.room_id, self.rooms[3].id)
        self.assertEqual(second.room_id, self.rooms[2].id)
        self.assertEqual(set(result["room_ids"]), {self.rooms[2].id, self.rooms[3].id})
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "available")
        self.assertEqual(self.db.get(Room, self.rooms[1].id).status, "available")
        self.assertEqual(self.db.get(Room, self.rooms[2].id).status, "reserved")
        self.assertEqual(self.db.get(Room, self.rooms[3].id).status, "reserved")

    def test_multi_stay_mapping_must_cover_every_stay_once(self):
        first = self.add_stay(self.rooms[0])
        self.add_stay(self.rooms[1])
        with self.assertRaises(HTTPException) as rejected:
            self.invoke(
                [self.rooms[2].id, self.rooms[3].id],
                [StayRoomAssignment(stay_id=first.id, room_id=self.rooms[2].id)],
            )
        self.assertEqual(rejected.exception.status_code, 400)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "reserved")
        self.assertEqual(self.db.get(Room, self.rooms[2].id).status, "available")


    def test_unknown_stay_id_in_explicit_mapping_is_rejected(self):
        first = self.add_stay(self.rooms[0])
        self.add_stay(self.rooms[1])
        with self.assertRaises(HTTPException) as rejected:
            self.invoke(
                [self.rooms[2].id, self.rooms[3].id],
                [
                    StayRoomAssignment(stay_id=first.id, room_id=self.rooms[2].id),
                    StayRoomAssignment(stay_id=999999, room_id=self.rooms[3].id),
                ],
            )
        self.assertEqual(rejected.exception.status_code, 400)
        self.assertEqual(first.room_id, self.rooms[0].id)


    def test_explicit_mapping_must_assign_each_requested_room_exactly_once(self):
        first = self.add_stay(self.rooms[0])
        second = self.add_stay(self.rooms[1])
        with self.assertRaises(HTTPException) as rejected:
            self.invoke(
                [self.rooms[2].id, self.rooms[3].id],
                [
                    StayRoomAssignment(stay_id=first.id, room_id=self.rooms[2].id),
                    StayRoomAssignment(stay_id=second.id, room_id=self.rooms[1].id),
                ],
            )
        self.assertEqual(rejected.exception.status_code, 400)
        self.assertEqual(first.room_id, self.rooms[0].id)
        self.assertEqual(second.room_id, self.rooms[1].id)

    def test_mapping_room_ids_must_match_requested_reservation_rooms(self):
        first = self.add_stay(self.rooms[0])
        with self.assertRaises(HTTPException) as rejected:
            self.invoke(
                [self.rooms[2].id],
                [StayRoomAssignment(stay_id=first.id, room_id=self.rooms[3].id)],
            )
        self.assertEqual(rejected.exception.status_code, 400)
        self.assertEqual(first.room_id, self.rooms[0].id)


    def test_multiple_stays_cannot_share_one_existing_room_link(self):
        first = self.add_stay(self.rooms[0])
        second = self.add_stay(self.rooms[1])
        second.room_id = self.rooms[0].id
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([self.rooms[2].id, self.rooms[3].id])
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(first.room_id, self.rooms[0].id)
        self.assertEqual(second.room_id, self.rooms[0].id)

    def test_inconsistent_legacy_stay_room_link_is_rejected_without_mutation(self):
        stay = self.add_stay(self.rooms[0])
        stay.room_id = self.rooms[1].id
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([self.rooms[2].id])
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(stay.room_id, self.rooms[1].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "reserved")


    def test_legacy_reservation_without_stays_preserves_old_dirty_room(self):
        self.db.add(ReservationRoom(reservation_id=self.reservation.id, room_id=self.rooms[0].id))
        self.rooms[0].status = "dirty"
        self.db.flush()
        self.invoke([self.rooms[2].id])
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "dirty")
        self.assertEqual(self.db.get(Room, self.rooms[2].id).status, "reserved")

    def test_legacy_reservation_without_stays_can_still_change_room_links(self):
        self.db.add(ReservationRoom(reservation_id=self.reservation.id, room_id=self.rooms[0].id))
        self.db.flush()
        result = self.invoke([self.rooms[2].id])
        self.assertEqual(result["room_ids"], [self.rooms[2].id])
        self.assertEqual(
            self.db.scalars(select(ReservationRoom.room_id).where(ReservationRoom.reservation_id == self.reservation.id)).all(),
            [self.rooms[2].id],
        )

    def test_same_multi_stay_room_set_can_be_resubmitted_without_mapping(self):
        first = self.add_stay(self.rooms[0])
        second = self.add_stay(self.rooms[1])
        result = self.invoke([self.rooms[1].id, self.rooms[0].id])
        self.assertEqual(set(result["room_ids"]), {self.rooms[0].id, self.rooms[1].id})
        self.assertEqual(first.room_id, self.rooms[0].id)
        self.assertEqual(second.room_id, self.rooms[1].id)



    def test_replacement_preserves_occupied_state_on_released_source_room(self):
        stay = self.add_stay(self.rooms[0])
        self.rooms[0].status = "occupied"
        self.db.flush()
        self.invoke([self.rooms[2].id])
        self.assertEqual(stay.room_id, self.rooms[2].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "occupied")

    def test_old_dirty_room_state_is_not_reset_during_replacement(self):
        stay = self.add_stay(self.rooms[0])
        self.rooms[0].status = "dirty"
        self.db.flush()
        self.invoke([self.rooms[2].id])
        self.assertEqual(stay.room_id, self.rooms[2].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "dirty")

    def test_old_out_of_order_room_state_is_not_reset_during_replacement(self):
        stay = self.add_stay(self.rooms[0])
        self.rooms[0].status = "out_of_order"
        self.db.flush()
        self.invoke([self.rooms[2].id])
        self.assertEqual(stay.room_id, self.rooms[2].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "out_of_order")

    def test_dirty_target_room_is_rejected_without_changing_stay_or_links(self):
        stay = self.add_stay(self.rooms[0])
        self.rooms[2].status = "dirty"
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([self.rooms[2].id])
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(stay.room_id, self.rooms[0].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "reserved")

    def test_out_of_order_target_room_is_rejected_without_changing_stay_or_links(self):
        stay = self.add_stay(self.rooms[0])
        self.rooms[2].status = "out_of_order"
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([self.rooms[2].id])
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(stay.room_id, self.rooms[0].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "reserved")

    def test_duplicate_stay_ids_in_mapping_are_rejected(self):
        first = self.add_stay(self.rooms[0])
        self.add_stay(self.rooms[1])
        with self.assertRaises(HTTPException) as rejected:
            self.invoke(
                [self.rooms[2].id, self.rooms[3].id],
                [
                    StayRoomAssignment(stay_id=first.id, room_id=self.rooms[2].id),
                    StayRoomAssignment(stay_id=first.id, room_id=self.rooms[3].id),
                ],
            )
        self.assertEqual(rejected.exception.status_code, 400)

    def test_duplicate_room_ids_in_mapping_are_rejected(self):
        first = self.add_stay(self.rooms[0])
        second = self.add_stay(self.rooms[1])
        with self.assertRaises(HTTPException) as rejected:
            self.invoke(
                [self.rooms[2].id, self.rooms[3].id],
                [
                    StayRoomAssignment(stay_id=first.id, room_id=self.rooms[2].id),
                    StayRoomAssignment(stay_id=second.id, room_id=self.rooms[2].id),
                ],
            )
        self.assertEqual(rejected.exception.status_code, 400)

    def test_room_mapping_cannot_be_supplied_without_stay_records(self):
        self.db.add(ReservationRoom(reservation_id=self.reservation.id, room_id=self.rooms[0].id))
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.invoke(
                [self.rooms[2].id],
                [StayRoomAssignment(stay_id=9999, room_id=self.rooms[2].id)],
            )
        self.assertEqual(rejected.exception.status_code, 409)

    def test_room_change_does_not_reset_old_room_when_it_is_not_reserved(self):
        stay = self.add_stay(self.rooms[0])
        self.rooms[0].status = "maintenance"
        self.db.flush()
        self.invoke([self.rooms[2].id])
        self.assertEqual(stay.room_id, self.rooms[2].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "maintenance")

    def test_future_reservation_replacement_does_not_reserve_target_early(self):
        stay = self.add_stay(self.rooms[0])
        self.reservation.check_in = date.today() + timedelta(days=10)
        stay.check_in = self.reservation.check_in
        stay.check_out = self.reservation.check_out + timedelta(days=10)
        self.reservation.check_out = stay.check_out
        self.db.flush()
        self.invoke([self.rooms[2].id])
        self.assertEqual(self.db.get(Room, self.rooms[2].id).status, "available")



    def test_pre_reserved_non_conflicting_target_remains_reserved(self):
        stay = self.add_stay(self.rooms[0])
        self.rooms[2].status = "reserved"
        self.db.flush()
        self.invoke([self.rooms[2].id])
        self.assertEqual(stay.room_id, self.rooms[2].id)
        self.assertEqual(self.db.get(Room, self.rooms[2].id).status, "reserved")

    def test_occupied_target_room_is_rejected_without_partial_assignment(self):
        stay = self.add_stay(self.rooms[0])
        self.rooms[2].status = "occupied"
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([self.rooms[2].id])
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(stay.room_id, self.rooms[0].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "reserved")
        self.assertEqual(self.db.get(Room, self.rooms[2].id).status, "occupied")

    def test_unknown_operational_room_state_is_rejected_as_target(self):
        stay = self.add_stay(self.rooms[0])
        self.rooms[2].status = "maintenance"
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([self.rooms[2].id])
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(stay.room_id, self.rooms[0].id)
        self.assertEqual(self.db.get(Room, self.rooms[2].id).status, "maintenance")

    def test_room_overlap_with_another_reservation_is_rejected(self):
        stay = self.add_stay(self.rooms[0])
        other_reservation = Reservation(
            property_id=self.property.id,
            guest_id=self.guest.id,
            check_in=self.reservation.check_in,
            check_out=self.reservation.check_out,
            status="reserved",
        )
        self.db.add(other_reservation)
        self.db.flush()
        self.db.add(ReservationRoom(reservation_id=other_reservation.id, room_id=self.rooms[2].id))
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([self.rooms[2].id])
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(stay.room_id, self.rooms[0].id)
        self.assertEqual(self.db.get(Room, self.rooms[2].id).status, "available")

    def test_missing_target_room_is_rejected_without_partial_assignment(self):
        stay = self.add_stay(self.rooms[0])
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([999999])
        self.assertEqual(rejected.exception.status_code, 400)
        self.assertEqual(stay.room_id, self.rooms[0].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "reserved")

    def test_duplicate_requested_room_ids_are_rejected_before_stay_mutation(self):
        stay = self.add_stay(self.rooms[0])
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([self.rooms[2].id, self.rooms[2].id])
        self.assertEqual(rejected.exception.status_code, 400)
        self.assertEqual(stay.room_id, self.rooms[0].id)

    def test_same_single_stay_room_is_idempotent(self):
        stay = self.add_stay(self.rooms[0])
        result = self.invoke([self.rooms[0].id])
        self.assertEqual(stay.room_id, self.rooms[0].id)
        self.assertEqual(result["stay_room_assignments"], {stay.id: self.rooms[0].id})
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "reserved")


    def test_room_from_another_property_is_rejected_without_stay_mutation(self):
        stay = self.add_stay(self.rooms[0])
        other_property = Property(
            organization_id=self.property.organization_id,
            name=f"Other room property {uuid4().hex[:8]}",
            code=f"OR-{uuid4().hex[:6]}",
            slug=f"other-room-{uuid4().hex[:8]}",
        )
        self.db.add(other_property)
        self.db.flush()
        other_type = RoomType(
            property_id=other_property.id,
            name=f"Other room type {uuid4().hex[:8]}",
            base_rate=Decimal("100.00"),
        )
        self.db.add(other_type)
        self.db.flush()
        foreign_room = Room(
            property_id=other_property.id,
            room_type_id=other_type.id,
            number=f"FOREIGN-{uuid4().hex[:8]}",
            status="available",
        )
        self.db.add(foreign_room)
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.invoke([foreign_room.id])
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(stay.room_id, self.rooms[0].id)
        self.assertEqual(self.db.get(Room, self.rooms[0].id).status, "reserved")

    def test_audit_records_previous_and_new_stay_room_assignments(self):
        stay = self.add_stay(self.rooms[0])
        self.invoke([self.rooms[2].id])
        audit = self.db.scalar(select(AuditLog).where(
            AuditLog.entity_type == "reservation",
            AuditLog.entity_id == str(self.reservation.id),
            AuditLog.action == "room_allocation_update",
        ).order_by(AuditLog.id.desc()))
        self.assertIsNotNone(audit)
        self.assertIn(str(self.rooms[0].id), audit.details)
        self.assertIn(str(self.rooms[2].id), audit.details)
        self.assertIn(str(stay.id), audit.details)


if __name__ == "__main__":
    unittest.main()
