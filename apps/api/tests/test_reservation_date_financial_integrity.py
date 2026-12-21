"""Reservation date edits keep stay finance and rate periods aligned."""
import unittest
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4
from unittest.mock import patch

from fastapi import HTTPException
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from app.db import Base
from app.models import BusinessDateState, Folio, Guest, Reservation, ReservationRoom, Role, Room, RoomType, User
from app.models import StayRateSegment
from app.pms_core import Stay
from app.reservation_workflows import ExtendStay, ReservationUpdate, extend_stay, update_reservation
from app.tenancy import Property
from tenant_test_support import ensure_test_property, ensure_test_property_access


class ReservationDateFinancialIntegrityTests(unittest.TestCase):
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
        role = Role(name=f"date-integrity-{suffix}")
        self.db.add(role)
        self.db.flush()
        self.user = User(username=f"date-integrity-{suffix}", password_hash="test", role_id=role.id)
        self.db.add(self.user)
        self.db.flush()
        ensure_test_property_access(self.db, self.user.id, self.property.id)
        self.guest = Guest(property_id=self.property.id, full_name="Date integrity guest")
        self.room_type = RoomType(property_id=self.property.id, name=f"Date type {suffix}", base_rate=Decimal("125.00"))
        self.db.add_all([self.guest, self.room_type])
        self.db.flush()
        self.room = Room(property_id=self.property.id, room_type_id=self.room_type.id, number=f"DI-{suffix}", status="reserved")
        self.db.add(self.room)
        self.db.flush()
        self.start = date.today() + timedelta(days=10)
        self.end = self.start + timedelta(days=4)
        self.reservation = Reservation(
            property_id=self.property.id, guest_id=self.guest.id,
            check_in=self.start, check_out=self.end, status="reserved",
        )
        self.db.add(self.reservation)
        self.db.flush()
        self.db.add_all([
            ReservationRoom(reservation_id=self.reservation.id, room_id=self.room.id),
            Folio(reservation_id=self.reservation.id, status="open"),
        ])
        self.stay = Stay(
            reservation_id=self.reservation.id, room_id=self.room.id, guest_id=self.guest.id,
            status="reserved", check_in=self.start, check_out=self.end,
            agreed_rate=Decimal("125.00"), deposit_required=Decimal("500.00"),
        )
        self.db.add(self.stay)
        self.db.flush()
        self.segment = StayRateSegment(
            stay_id=self.stay.id, from_date=self.start, to_date=self.end,
            rate=Decimal("125.00"), source="reservation",
        )
        self.db.add(self.segment)
        business_date_state = self.db.scalar(
            select(BusinessDateState).where(
                BusinessDateState.property_id == self.property.id
            )
        )
        if business_date_state is None:
            self.db.add(BusinessDateState(
                property_id=self.property.id,
                current_business_date=date.today(),
            ))
        else:
            business_date_state.current_business_date = date.today()
        self.db.flush()

    def tearDown(self):
        self.db.rollback()
        self.db.close()

    def update(self, **kwargs):
        return update_reservation(self.reservation.id, ReservationUpdate(**kwargs), self.db, self.user)

    def test_extending_reservation_recalculates_required_deposit(self):
        new_end = self.end + timedelta(days=2)
        self.update(check_out=new_end)
        self.assertEqual(self.reservation.check_out, new_end)
        self.assertEqual(self.stay.check_out, new_end)
        self.assertEqual(self.stay.deposit_required, Decimal("750.00"))

    def test_shortening_reservation_recalculates_required_deposit(self):
        new_end = self.end - timedelta(days=1)
        self.update(check_out=new_end)
        self.assertEqual(self.stay.deposit_required, Decimal("375.00"))

    def test_moving_reserved_arrival_recalculates_required_deposit_and_segment_start(self):
        new_start = self.start + timedelta(days=1)
        self.update(check_in=new_start)
        self.assertEqual(self.stay.check_in, new_start)
        self.assertEqual(self.stay.deposit_required, Decimal("375.00"))
        self.assertEqual(self.segment.from_date, new_start)

    def test_single_rate_segment_tracks_both_changed_boundaries(self):
        new_start = self.start + timedelta(days=1)
        new_end = self.end + timedelta(days=1)
        self.update(check_in=new_start, check_out=new_end)
        self.assertEqual(self.segment.from_date, new_start)
        self.assertEqual(self.segment.to_date, new_end)

    def test_update_response_reports_new_reservation_dates(self):
        new_end = self.end + timedelta(days=1)
        result = self.update(check_out=new_end)
        self.assertEqual(result["check_out"], new_end)

    def test_invalid_date_range_is_rejected_without_mutation(self):
        with self.assertRaises(HTTPException) as rejected:
            self.update(check_out=self.start)
        self.assertEqual(rejected.exception.status_code, 400)
        self.assertEqual(self.reservation.check_out, self.end)
        self.assertEqual(self.stay.check_out, self.end)

    def test_checked_in_arrival_date_cannot_be_rewritten(self):
        self.reservation.status = "checked_in"
        self.stay.status = "checked_in"
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.update(check_in=self.start + timedelta(days=1))
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.stay.check_in, self.start)

    def test_multiple_rate_segments_keep_interior_boundary_while_outer_dates_move(self):
        second = StayRateSegment(
            stay_id=self.stay.id,
            from_date=self.start + timedelta(days=2),
            to_date=self.end,
            rate=Decimal("150.00"),
            source="manual",
        )
        self.segment.to_date = self.start + timedelta(days=2)
        self.db.add(second)
        self.db.flush()
        new_start = self.start + timedelta(days=1)
        new_end = self.end + timedelta(days=1)
        self.update(check_in=new_start, check_out=new_end)
        self.assertEqual(self.segment.from_date, new_start)
        self.assertEqual(self.segment.to_date, second.from_date)
        self.assertEqual(second.to_date, new_end)

    def test_date_change_without_rate_segments_still_recalculates_deposit(self):
        self.db.delete(self.segment)
        self.db.flush()
        self.update(check_out=self.end + timedelta(days=1))
        self.assertEqual(self.stay.deposit_required, Decimal("625.00"))

    def test_rate_segment_period_cannot_become_empty_after_date_change(self):
        self.segment.to_date = self.start + timedelta(days=1)
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.update(check_in=self.start + timedelta(days=1))
        self.assertEqual(rejected.exception.status_code, 409)
        self.db.rollback()

    def test_reservation_date_change_keeps_room_allocation_unchanged(self):
        room_ids_before = self.db.scalars(
            select(ReservationRoom.room_id).where(
                ReservationRoom.reservation_id == self.reservation.id
            )
        ).all()
        self.update(check_out=self.end + timedelta(days=1))
        room_ids_after = self.db.scalars(
            select(ReservationRoom.room_id).where(
                ReservationRoom.reservation_id == self.reservation.id
            )
        ).all()
        self.assertEqual(room_ids_after, room_ids_before)

    def test_reservation_date_change_updates_audit_record(self):
        from app.models import AuditLog
        self.update(check_out=self.end + timedelta(days=1))
        audit_row = self.db.scalar(
            select(AuditLog).where(
                AuditLog.entity_type == "reservation",
                AuditLog.entity_id == str(self.reservation.id),
                AuditLog.action == "update",
            ).order_by(AuditLog.id.desc())
        )
        self.assertIsNotNone(audit_row)
        self.assertIn(str(self.end + timedelta(days=1)), audit_row.details)

    def prepare_in_house_stay(self):
        today = date.today()
        self.reservation.check_in = today - timedelta(days=2)
        self.reservation.check_out = today + timedelta(days=2)
        self.reservation.status = "checked_in"
        self.stay.check_in = self.reservation.check_in
        self.stay.check_out = self.reservation.check_out
        self.stay.status = "checked_in"
        self.segment.from_date = self.reservation.check_in
        self.segment.to_date = self.reservation.check_out
        self.stay.deposit_required = Decimal("500.00")
        self.db.flush()

    def test_extension_recalculates_deposit_and_extends_single_rate_period(self):
        self.prepare_in_house_stay()
        new_end = self.reservation.check_out + timedelta(days=2)
        result = extend_stay(
            self.reservation.id, ExtendStay(new_check_out=new_end), self.db, self.user
        )
        self.assertEqual(result["new_check_out"], new_end)
        self.assertEqual(self.stay.deposit_required, Decimal("750.00"))
        self.assertEqual(self.segment.to_date, new_end)

    def test_extension_updates_last_segment_without_rewriting_prior_rate_period(self):
        self.prepare_in_house_stay()
        old_end = self.reservation.check_out
        middle = self.reservation.check_in + timedelta(days=2)
        self.segment.to_date = middle
        last = StayRateSegment(
            stay_id=self.stay.id, from_date=middle, to_date=old_end,
            rate=Decimal("150.00"), source="manual",
        )
        self.db.add(last)
        self.db.flush()
        new_end = old_end + timedelta(days=1)
        extend_stay(
            self.reservation.id, ExtendStay(new_check_out=new_end), self.db, self.user
        )
        self.assertEqual(self.segment.to_date, middle)
        self.assertEqual(last.to_date, new_end)
        self.assertEqual(self.stay.deposit_required, Decimal("625.00"))

    def test_extension_rejects_checkout_on_or_before_property_business_date(self):
        self.prepare_in_house_stay()
        with self.assertRaises(HTTPException) as rejected:
            extend_stay(
                self.reservation.id,
                ExtendStay(new_check_out=date.today()),
                self.db,
                self.user,
            )
        self.assertEqual(rejected.exception.status_code, 400)
        self.db.rollback()

    def test_extension_requires_a_later_checkout(self):
        self.prepare_in_house_stay()
        with self.assertRaises(HTTPException) as rejected:
            extend_stay(
                self.reservation.id,
                ExtendStay(new_check_out=self.reservation.check_out),
                self.db,
                self.user,
            )
        self.assertEqual(rejected.exception.status_code, 400)

    def test_multiple_stays_recalculate_each_required_deposit_from_its_own_rate(self):
        second_room = Room(
            property_id=self.property.id,
            room_type_id=self.room_type.id,
            number=f"DI-SECOND-{uuid4().hex[:8]}",
            status="reserved",
        )
        self.db.add(second_room)
        self.db.flush()
        second_stay = Stay(
            reservation_id=self.reservation.id, room_id=second_room.id,
            guest_id=self.guest.id, status="reserved",
            check_in=self.start, check_out=self.end,
            agreed_rate=Decimal("200.00"), deposit_required=Decimal("800.00"),
        )
        self.db.add(second_stay)
        self.db.flush()
        self.db.add(StayRateSegment(
            stay_id=second_stay.id, from_date=self.start, to_date=self.end,
            rate=Decimal("200.00"), source="reservation",
        ))
        self.db.flush()
        self.update(check_out=self.end + timedelta(days=1))
        self.assertEqual(self.stay.deposit_required, Decimal("625.00"))
        self.assertEqual(second_stay.deposit_required, Decimal("1000.00"))

    def test_date_change_does_not_rewrite_deposit_received_amount(self):
        self.stay.deposit_received = Decimal("75.00")
        self.db.flush()
        self.update(check_out=self.end + timedelta(days=1))
        self.assertEqual(self.stay.deposit_received, Decimal("75.00"))
        self.assertEqual(self.stay.deposit_required, Decimal("625.00"))

    def test_repeating_identical_date_update_is_idempotent(self):
        target = self.end + timedelta(days=1)
        self.update(check_out=target)
        first_required = self.stay.deposit_required
        self.update(check_out=target)
        self.assertEqual(self.stay.deposit_required, first_required)
        self.assertEqual(self.segment.to_date, target)

    def test_multi_segment_overlap_is_rejected_without_commit(self):
        second = StayRateSegment(
            stay_id=self.stay.id,
            from_date=self.start + timedelta(days=1),
            to_date=self.end,
            rate=Decimal("150.00"),
            source="manual",
        )
        self.segment.to_date = self.start + timedelta(days=2)
        self.db.add(second)
        self.db.flush()
        second.from_date = self.start + timedelta(days=1)
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.update(check_out=self.end + timedelta(days=1))
        self.assertEqual(rejected.exception.status_code, 409)
        self.db.rollback()

    def test_rate_period_outside_new_reservation_window_is_rejected(self):
        self.segment.from_date = self.start - timedelta(days=1)
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.update(check_in=self.start + timedelta(days=1))
        self.assertEqual(rejected.exception.status_code, 409)
        self.db.rollback()

    def test_extension_without_rate_segments_still_updates_required_deposit(self):
        self.prepare_in_house_stay()
        self.db.delete(self.segment)
        self.db.flush()
        new_end = self.reservation.check_out + timedelta(days=1)
        extend_stay(
            self.reservation.id, ExtendStay(new_check_out=new_end), self.db, self.user
        )
        self.assertEqual(self.stay.deposit_required, Decimal("625.00"))

    def test_legacy_reservation_without_stay_rows_can_change_dates(self):
        self.db.delete(self.segment)
        self.db.delete(self.stay)
        self.db.flush()
        new_end = self.end + timedelta(days=1)
        result = self.update(check_out=new_end)
        self.assertEqual(result["check_out"], new_end)
        self.assertEqual(self.reservation.check_out, new_end)

    def test_date_amendment_audit_includes_deposit_and_rate_period_deltas(self):
        import json
        from app.models import AuditLog
        new_end = self.end + timedelta(days=1)
        self.update(check_out=new_end)
        audit_row = self.db.scalar(
            select(AuditLog).where(
                AuditLog.entity_type == "reservation",
                AuditLog.entity_id == str(self.reservation.id),
                AuditLog.action == "update",
            ).order_by(AuditLog.id.desc())
        )
        details = json.loads(audit_row.details)
        change = details["stay_schedule_changes"][0]
        self.assertEqual(change["stay_id"], self.stay.id)
        self.assertEqual(change["from_deposit_required"], "500.00")
        self.assertEqual(change["to_deposit_required"], "625.00")
        self.assertEqual(change["rate_periods_after"][0]["to_date"], str(new_end))

    def test_extension_audit_includes_deposit_requirement_delta(self):
        import json
        from app.models import AuditLog
        self.prepare_in_house_stay()
        new_end = self.reservation.check_out + timedelta(days=1)
        extend_stay(
            self.reservation.id, ExtendStay(new_check_out=new_end), self.db, self.user
        )
        audit_row = self.db.scalar(
            select(AuditLog).where(
                AuditLog.entity_type == "reservation",
                AuditLog.entity_id == str(self.reservation.id),
                AuditLog.action == "extend",
            ).order_by(AuditLog.id.desc())
        )
        details = json.loads(audit_row.details)
        self.assertEqual(
            details["stay_schedule_changes"][0]["to_deposit_required"],
            "625.00",
        )

    def test_extension_preserves_actual_arrival_timestamps(self):
        from datetime import datetime
        self.prepare_in_house_stay()
        actual = datetime.utcnow().replace(microsecond=0)
        self.stay.actual_check_in = actual
        self.reservation.checked_in_at = actual
        self.db.flush()
        new_end = self.reservation.check_out + timedelta(days=1)
        extend_stay(
            self.reservation.id, ExtendStay(new_check_out=new_end), self.db, self.user
        )
        self.assertEqual(self.stay.actual_check_in, actual)
        self.assertEqual(self.reservation.checked_in_at, actual)

    def test_date_change_rejects_overlap_with_another_reservation(self):
        other = Reservation(
            property_id=self.property.id,
            guest_id=self.guest.id,
            check_in=self.end + timedelta(days=1),
            check_out=self.end + timedelta(days=3),
            status="reserved",
        )
        self.db.add(other)
        self.db.flush()
        self.db.add(ReservationRoom(
            reservation_id=other.id,
            room_id=self.room.id,
        ))
        self.db.flush()
        with self.assertRaises(HTTPException) as rejected:
            self.update(check_out=self.end + timedelta(days=2))
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.reservation.check_out, self.end)
        self.assertEqual(self.stay.check_out, self.end)

    def test_extension_validates_against_property_business_date(self):
        self.prepare_in_house_stay()
        business_date = date.today() + timedelta(days=1)
        with patch(
            "app.reservation_workflows.get_current_business_date",
            return_value=business_date,
        ):
            with self.assertRaises(HTTPException) as rejected:
                extend_stay(
                    self.reservation.id,
                    ExtendStay(new_check_out=business_date),
                    self.db,
                    self.user,
                )
        self.assertEqual(rejected.exception.status_code, 400)
        self.db.rollback()

    def test_in_house_shortening_uses_property_business_date(self):
        self.prepare_in_house_stay()
        business_date = date.today() + timedelta(days=2)
        target = date.today() + timedelta(days=1)
        with patch(
            "app.reservation_workflows.get_current_business_date",
            return_value=business_date,
        ):
            with self.assertRaises(HTTPException) as rejected:
                self.update(check_out=target)
        self.assertEqual(rejected.exception.status_code, 409)
        self.db.rollback()

    def test_audit_records_each_stay_when_reservation_has_multiple_rooms(self):
        import json
        from app.models import AuditLog
        second_room = Room(
            property_id=self.property.id,
            room_type_id=self.room_type.id,
            number=f"DI-AUDIT-{uuid4().hex[:8]}",
            status="reserved",
        )
        self.db.add(second_room)
        self.db.flush()
        second_stay = Stay(
            reservation_id=self.reservation.id, room_id=second_room.id,
            guest_id=self.guest.id, status="reserved",
            check_in=self.start, check_out=self.end,
            agreed_rate=Decimal("200.00"), deposit_required=Decimal("800.00"),
        )
        self.db.add(second_stay)
        self.db.flush()
        self.db.add(StayRateSegment(
            stay_id=second_stay.id, from_date=self.start, to_date=self.end,
            rate=Decimal("200.00"), source="reservation",
        ))
        self.db.flush()
        self.update(check_out=self.end + timedelta(days=1))
        audit_row = self.db.scalar(
            select(AuditLog).where(
                AuditLog.entity_type == "reservation",
                AuditLog.entity_id == str(self.reservation.id),
                AuditLog.action == "update",
            ).order_by(AuditLog.id.desc())
        )
        changes = json.loads(audit_row.details)["stay_schedule_changes"]
        self.assertEqual({item["stay_id"] for item in changes}, {self.stay.id, second_stay.id})

    def test_date_amendment_does_not_change_room_operational_state(self):
        self.room.status = "dirty"
        self.db.flush()
        self.update(check_out=self.end + timedelta(days=1))
        self.assertEqual(self.room.status, "dirty")

    def test_date_amendment_does_not_change_stay_room_assignment(self):
        original_room_id = self.stay.room_id
        self.update(check_in=self.start + timedelta(days=1))
        self.assertEqual(self.stay.room_id, original_room_id)

    def test_required_deposit_recalculation_preserves_currency_precision(self):
        self.stay.agreed_rate = Decimal("123.45")
        self.db.flush()
        self.update(check_out=self.end + timedelta(days=1))
        self.assertEqual(self.stay.deposit_required, Decimal("617.25"))

    def test_reserved_date_amendment_does_not_fake_arrival_or_change_status(self):
        result = self.update(check_out=self.end + timedelta(days=1))
        self.assertEqual(result["status"], "reserved")
        self.assertEqual(self.reservation.status, "reserved")
        self.assertIsNone(self.reservation.checked_in_at)
        self.assertIsNone(self.stay.actual_check_in)
        self.assertEqual(self.stay.status, "reserved")

    def test_reserved_date_edit_does_not_require_business_date_state(self):
        with patch("app.reservation_workflows.get_current_business_date") as business_date:
            self.update(check_out=self.end + timedelta(days=1))
        business_date.assert_not_called()

    def test_stay_rows_are_locked_and_refreshed_before_date_mutation(self):
        from unittest.mock import MagicMock
        from app.reservation_workflows import lock_reservation_stays
        db = MagicMock()
        db.scalars.return_value.all.return_value = []
        self.assertEqual(lock_reservation_stays(db, 55), [])
        statement = db.scalars.call_args.args[0]
        self.assertIsNotNone(statement._for_update_arg)
        self.assertTrue(statement.get_execution_options().get("populate_existing"))
        self.assertIn("ORDER BY stays.id", str(statement))


if __name__ == "__main__":
    unittest.main()
