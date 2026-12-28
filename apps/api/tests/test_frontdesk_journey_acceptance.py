"""PostgreSQL acceptance coverage for a complete front-desk room-transfer journey.

All records are synthetic and the suite is skipped outside PostgreSQL CI.
"""
import unittest
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.main import check_in_reservation, check_out_reservation, create_reservation, transfer_room
from app.models import (
    AuditLog, BusinessDateState, FinancialTransaction, Folio, FolioItem,
    Guest, Payment, Reservation, ReservationRoom, Role, Room, RoomType, User,
)
from app.schemas import ReservationCreate, RoomTransferRequest
from app.billing import PaymentCreate, FolioItemCreate, add_folio_item, add_payment, get_folio
from app.housekeeping_control import HousekeepingTaskCreate, create_task, start_task, complete_task
from app.pms_core import Stay
from app.tenancy import PropertyUserAccess
from tenant_test_support import ensure_test_property


class FrontDeskJourneyAcceptanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if engine.dialect.name != "postgresql":
            raise unittest.SkipTest("HMS_DATABASE_URL is not PostgreSQL")

    def setUp(self):
        self.db = Session(engine)
        self.addCleanup(self.db.close)
        self.suffix = uuid4().hex[:10]
        self.property = ensure_test_property(self.db)
        role = self.db.scalar(select(Role).where(Role.name == "admin"))
        if role is None:
            role = Role(name="admin")
            self.db.add(role)
            self.db.flush()
        self.user = User(
            username=f"journey-{self.suffix}",
            password_hash="synthetic-test",
            role_id=role.id,
        )
        self.db.add(self.user)
        self.db.flush()
        self.db.add(PropertyUserAccess(
            user_id=self.user.id,
            property_id=self.property.id,
            access_scope="property",
            is_primary=True,
        ))
        business = self.db.scalar(select(BusinessDateState).where(
            BusinessDateState.property_id == self.property.id
        ))
        if business is None:
            self.db.add(BusinessDateState(
                property_id=self.property.id,
                current_business_date=date.today(),
            ))
        else:
            business.current_business_date = date.today()

        self.guest = Guest(
            property_id=self.property.id,
            full_name=f"Synthetic journey guest {self.suffix}",
        )
        self.room_type = RoomType(
            property_id=self.property.id,
            name=f"Journey type {self.suffix}",
            base_rate=Decimal("100.00"),
        )
        self.db.add_all([self.guest, self.room_type])
        self.db.flush()
        self.source = Room(
            property_id=self.property.id,
            number=f"J-S-{self.suffix}",
            room_type_id=self.room_type.id,
            status="available",
        )
        self.target = Room(
            property_id=self.property.id,
            number=f"J-T-{self.suffix}",
            room_type_id=self.room_type.id,
            status="available",
        )
        self.dirty_target = Room(
            property_id=self.property.id,
            number=f"J-D-{self.suffix}",
            room_type_id=self.room_type.id,
            status="dirty",
        )
        self.ooo_target = Room(
            property_id=self.property.id,
            number=f"J-O-{self.suffix}",
            room_type_id=self.room_type.id,
            status="out_of_order",
        )
        self.db.add_all([self.source, self.target, self.dirty_target, self.ooo_target])
        self.db.commit()

    def make_reservation(self):
        return create_reservation(
            ReservationCreate(
                guest_id=self.guest.id,
                check_in=date.today(),
                check_out=date.today() + timedelta(days=1),
                room_ids=[self.source.id],
            ),
            self.db,
            self.user,
        )

    def checked_in_reservation(self):
        reservation = self.make_reservation()
        self.db.commit()
        check_in_reservation(reservation.id, self.db, self.user)
        return reservation

    def assigned_room_ids(self, reservation_id):
        return set(self.db.scalars(
            select(ReservationRoom.room_id).where(
                ReservationRoom.reservation_id == reservation_id
            )
        ).all())

    def test_complete_journey_transfers_room_then_checks_out_and_cleans(self):
        reservation = self.checked_in_reservation()
        folio_id = reservation.folio_id

        moved = transfer_room(
            reservation.id,
            RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id),
            self.db,
            self.user,
        )
        self.assertEqual(moved.id, reservation.id)
        self.assertEqual(self.assigned_room_ids(reservation.id), {self.target.id})
        stay = self.db.scalar(select(Stay).where(Stay.reservation_id == reservation.id))
        self.assertEqual(stay.room_id, self.target.id)
        self.assertEqual(self.db.get(Room, self.source.id).status, "dirty")
        self.assertEqual(self.db.get(Room, self.target.id).status, "occupied")
        self.assertEqual(reservation.folio_id, folio_id)

        charge = add_folio_item(
            folio_id,
            FolioItemCreate(
                description="Synthetic transferred-room service",
                category="other",
                quantity=Decimal("1.00"),
                unit_price=Decimal("100.00"),
                discount=Decimal("0.00"),
            ),
            self.db,
            self.user,
        )
        self.assertEqual(Decimal(charge.line_total), Decimal("100.00"))
        payment = add_payment(
            folio_id,
            PaymentCreate(amount=Decimal("100.00"), method="cash", reference=f"J-{self.suffix}"),
            f"journey-{self.suffix}",
            self.db,
            self.user,
        )
        replay = add_payment(
            folio_id,
            PaymentCreate(amount=Decimal("100.00"), method="cash", reference=f"J-{self.suffix}"),
            f"journey-{self.suffix}",
            self.db,
            self.user,
        )
        self.assertEqual(payment.id, replay.id)
        summary = get_folio(folio_id, self.db, self.user)
        self.assertEqual(Decimal(summary.balance), Decimal("0.00"))

        checked_out = check_out_reservation(reservation.id, self.db, self.user)
        self.assertEqual(checked_out.status, "checked_out")
        self.assertEqual(self.db.get(Folio, folio_id).status, "closed")
        self.assertEqual(self.db.get(Room, self.target.id).status, "dirty")
        self.assertEqual(self.db.get(Stay, stay.id).status, "completed")

        task = create_task(
            self.target.id,
            HousekeepingTaskCreate(task_type="checkout_clean", reason="Synthetic transfer journey"),
            self.db,
            self.user,
        )
        self.assertEqual(task["status"], "pending")
        started = start_task(task["id"], self.db, self.user)
        self.assertEqual(started["status"], "in_progress")
        completed = complete_task(task["id"], self.db, self.user)
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(self.db.get(Room, self.target.id).status, "available")

        transfer_audits = self.db.scalars(select(AuditLog).where(
            AuditLog.property_id == self.property.id,
            AuditLog.entity_type == "reservation",
            AuditLog.entity_id == str(reservation.id),
            AuditLog.action == "room_transfer",
        )).all()
        self.assertEqual(len(transfer_audits), 1)
        self.assertEqual(
            self.db.scalar(select(func.count(Payment.id)).where(Payment.folio_id == folio_id)),
            1,
        )
        self.db.rollback()

    def test_dirty_destination_rejection_preserves_active_room_assignment(self):
        reservation = self.checked_in_reservation()
        with self.assertRaises(HTTPException) as rejected:
            transfer_room(
                reservation.id,
                RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.dirty_target.id),
                self.db,
                self.user,
            )
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.assigned_room_ids(reservation.id), {self.source.id})
        self.assertEqual(self.db.get(Room, self.source.id).status, "occupied")
        self.assertEqual(self.db.get(Room, self.dirty_target.id).status, "dirty")
        self.assertEqual(
            self.db.scalar(select(func.count(AuditLog.id)).where(
                AuditLog.entity_type == "reservation",
                AuditLog.entity_id == str(reservation.id),
                AuditLog.action == "room_transfer",
            )),
            0,
        )
        self.db.rollback()

    def test_out_of_order_destination_rejection_preserves_active_room_assignment(self):
        reservation = self.checked_in_reservation()
        with self.assertRaises(HTTPException) as rejected:
            transfer_room(
                reservation.id,
                RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.ooo_target.id),
                self.db,
                self.user,
            )
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.assigned_room_ids(reservation.id), {self.source.id})
        self.assertEqual(self.db.get(Room, self.source.id).status, "occupied")
        self.assertEqual(self.db.get(Room, self.ooo_target.id).status, "out_of_order")
        self.db.rollback()

    def test_same_room_transfer_is_rejected_without_state_change(self):
        reservation = self.checked_in_reservation()
        with self.assertRaises(HTTPException) as rejected:
            transfer_room(
                reservation.id,
                RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.source.id),
                self.db,
                self.user,
            )
        self.assertEqual(rejected.exception.status_code, 400)
        self.assertEqual(self.assigned_room_ids(reservation.id), {self.source.id})
        self.assertEqual(self.db.get(Room, self.source.id).status, "occupied")
        self.db.rollback()


if __name__ == "__main__":
    unittest.main()

    def test_transfer_is_rejected_before_checkin(self):
        reservation = self.make_reservation()
        with self.assertRaises(HTTPException) as rejected:
            transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.assigned_room_ids(reservation.id), {self.source.id})
        self.assertEqual(self.db.get(Room, self.source.id).status, "reserved")
        self.db.rollback()

    def test_transfer_rejects_source_not_assigned_to_reservation(self):
        reservation = self.checked_in_reservation()
        with self.assertRaises(HTTPException) as rejected:
            transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.dirty_target.id, to_room_id=self.target.id), self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.assigned_room_ids(reservation.id), {self.source.id})
        self.assertEqual(self.db.get(Room, self.target.id).status, "available")
        self.db.rollback()

    def test_transfer_preserves_actual_checkin_timestamp(self):
        reservation = self.checked_in_reservation()
        stay = self.db.scalar(select(Stay).where(Stay.reservation_id == reservation.id))
        actual_check_in = stay.actual_check_in
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        self.db.refresh(stay)
        self.assertEqual(stay.actual_check_in, actual_check_in)
        self.assertIsNotNone(stay.actual_check_in)
        self.db.rollback()

    def test_transfer_does_not_duplicate_operational_stays(self):
        reservation = self.checked_in_reservation()
        before = self.db.scalar(select(func.count(Stay.id)).where(Stay.reservation_id == reservation.id))
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        after = self.db.scalar(select(func.count(Stay.id)).where(Stay.reservation_id == reservation.id))
        self.assertEqual(before, 1)
        self.assertEqual(after, before)
        self.db.rollback()

    def test_transfer_keeps_original_folio_identity(self):
        reservation = self.checked_in_reservation()
        folio_id = reservation.folio_id
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        self.assertEqual(self.db.get(Reservation, reservation.id).folio_id, folio_id)
        self.assertEqual(self.db.scalar(select(func.count(Folio.id)).where(Folio.reservation_id == reservation.id)), 1)
        self.db.rollback()

    def test_transfer_removes_source_link_and_adds_one_target_link(self):
        reservation = self.checked_in_reservation()
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        links = self.db.scalars(select(ReservationRoom).where(ReservationRoom.reservation_id == reservation.id)).all()
        self.assertEqual(len(links), 1)
        self.assertEqual(links[0].room_id, self.target.id)
        self.assertEqual(self.assigned_room_ids(reservation.id), {self.target.id})
        self.db.rollback()

    def test_failed_transfer_does_not_write_audit_events(self):
        reservation = self.checked_in_reservation()
        before = self.db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "room_transfer"))
        with self.assertRaises(HTTPException):
            transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.dirty_target.id, to_room_id=self.target.id), self.db, self.user)
        after = self.db.scalar(select(func.count(AuditLog.id)).where(AuditLog.action == "room_transfer"))
        self.assertEqual(after, before)
        self.db.rollback()

    def test_transfer_audit_records_both_room_ids(self):
        reservation = self.checked_in_reservation()
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        events = self.db.scalars(select(AuditLog).where(
            AuditLog.action == "room_transfer",
            AuditLog.entity_type == "reservation",
            AuditLog.entity_id == str(reservation.id),
        )).all()
        self.assertEqual(len(events), 1)
        self.assertIn(str(self.source.id), events[0].details)
        self.assertIn(str(self.target.id), events[0].details)
        self.db.rollback()

    def test_repeated_checkin_is_rejected_without_room_state_change(self):
        reservation = self.checked_in_reservation()
        with self.assertRaises(HTTPException) as rejected:
            check_in_reservation(reservation.id, self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.db.get(Reservation, reservation.id).status, "checked_in")
        self.assertEqual(self.db.get(Room, self.source.id).status, "occupied")
        self.db.rollback()

    def test_unsettled_checkout_after_transfer_rolls_back_financial_writes(self):
        reservation = self.checked_in_reservation()
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        add_folio_item(reservation.folio_id, FolioItemCreate(
            description="Unpaid synthetic transfer charge", category="other",
            quantity=Decimal("1.00"), unit_price=Decimal("45.00"), discount=Decimal("0.00"),
        ), self.db, self.user)
        tx_before = self.db.scalar(select(func.count(FinancialTransaction.id)).where(FinancialTransaction.reservation_id == reservation.id))
        item_before = self.db.scalar(select(func.count(FolioItem.id)).where(FolioItem.folio_id == reservation.folio_id))
        with self.assertRaises(HTTPException) as rejected:
            check_out_reservation(reservation.id, self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.db.get(Reservation, reservation.id).status, "checked_in")
        self.assertEqual(self.db.get(Folio, reservation.folio_id).status, "open")
        self.assertEqual(self.db.get(Room, self.target.id).status, "occupied")
        self.assertEqual(self.db.scalar(select(func.count(FinancialTransaction.id)).where(FinancialTransaction.reservation_id == reservation.id)), tx_before)
        self.assertEqual(self.db.scalar(select(func.count(FolioItem.id)).where(FolioItem.folio_id == reservation.folio_id)), item_before)
        self.db.rollback()

    def test_transfer_after_checkout_is_rejected(self):
        reservation = self.checked_in_reservation()
        add_folio_item(reservation.folio_id, FolioItemCreate(
            description="Settlement charge", category="other", quantity=Decimal("1.00"),
            unit_price=Decimal("20.00"), discount=Decimal("0.00"),
        ), self.db, self.user)
        add_payment(reservation.folio_id, PaymentCreate(amount=Decimal("20.00"), method="cash"), f"post-checkout-{self.suffix}", self.db, self.user)
        check_out_reservation(reservation.id, self.db, self.user)
        with self.assertRaises(HTTPException) as rejected:
            transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.assigned_room_ids(reservation.id), {self.source.id})
        self.assertEqual(self.db.get(Room, self.source.id).status, "dirty")
        self.assertEqual(self.db.get(Room, self.target.id).status, "available")
        self.db.rollback()

    def test_housekeeping_task_cannot_be_created_for_occupied_transfer_room(self):
        reservation = self.checked_in_reservation()
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        with self.assertRaises(HTTPException) as rejected:
            create_task(self.target.id, HousekeepingTaskCreate(task_type="manual_clean", reason="Still occupied"), self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.db.get(Room, self.target.id).status, "occupied")
        self.db.rollback()

    def test_housekeeping_task_cannot_start_twice(self):
        reservation = self.checked_in_reservation()
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        check_out_reservation(reservation.id, self.db, self.user)
        task = create_task(self.target.id, HousekeepingTaskCreate(task_type="checkout_clean", reason="Double-start test"), self.db, self.user)
        started = start_task(task["id"], self.db, self.user)
        self.assertEqual(started["status"], "in_progress")
        with self.assertRaises(HTTPException) as rejected:
            start_task(task["id"], self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.db.rollback()

    def test_housekeeping_task_cannot_complete_before_start(self):
        reservation = self.checked_in_reservation()
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        check_out_reservation(reservation.id, self.db, self.user)
        task = create_task(self.target.id, HousekeepingTaskCreate(task_type="checkout_clean", reason="Order test"), self.db, self.user)
        with self.assertRaises(HTTPException) as rejected:
            complete_task(task["id"], self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.db.get(Room, self.target.id).status, "dirty")
        self.db.rollback()

    def test_housekeeping_task_cannot_complete_twice(self):
        reservation = self.checked_in_reservation()
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        check_out_reservation(reservation.id, self.db, self.user)
        task = create_task(self.target.id, HousekeepingTaskCreate(task_type="checkout_clean", reason="Repeat-complete test"), self.db, self.user)
        start_task(task["id"], self.db, self.user)
        complete_task(task["id"], self.db, self.user)
        with self.assertRaises(HTTPException) as rejected:
            complete_task(task["id"], self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.db.get(Room, self.target.id).status, "available")
        self.db.rollback()

    def test_duplicate_active_housekeeping_creation_reuses_task(self):
        reservation = self.checked_in_reservation()
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        check_out_reservation(reservation.id, self.db, self.user)
        payload = HousekeepingTaskCreate(task_type="checkout_clean", reason="Duplicate task guard")
        first = create_task(self.target.id, payload, self.db, self.user)
        second = create_task(self.target.id, payload, self.db, self.user)
        self.assertEqual(first["id"], second["id"])
        self.db.rollback()

    def test_housekeeping_completion_does_not_reopen_folio(self):
        reservation = self.checked_in_reservation()
        folio_id = reservation.folio_id
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        check_out_reservation(reservation.id, self.db, self.user)
        task = create_task(self.target.id, HousekeepingTaskCreate(task_type="checkout_clean", reason="Folio isolation"), self.db, self.user)
        start_task(task["id"], self.db, self.user)
        complete_task(task["id"], self.db, self.user)
        self.assertEqual(self.db.get(Folio, folio_id).status, "closed")
        self.assertEqual(self.db.get(Reservation, reservation.id).status, "checked_out")
        self.db.rollback()

    def test_transfer_keeps_single_stay_room_mapping(self):
        reservation = self.checked_in_reservation()
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        stay = self.db.scalar(select(Stay).where(Stay.reservation_id == reservation.id))
        self.assertEqual(stay.room_id, self.target.id)
        self.assertEqual(self.assigned_room_ids(reservation.id), {stay.room_id})
        self.db.rollback()

    def test_checkout_cannot_be_repeated_after_transfer_journey(self):
        reservation = self.checked_in_reservation()
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        check_out_reservation(reservation.id, self.db, self.user)
        with self.assertRaises(HTTPException) as rejected:
            check_out_reservation(reservation.id, self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.db.get(Room, self.target.id).status, "dirty")
        self.db.rollback()

    def test_charge_posted_before_transfer_remains_on_same_folio(self):
        reservation = self.checked_in_reservation()
        folio_id = reservation.folio_id
        add_folio_item(folio_id, FolioItemCreate(
            description="Pre-transfer synthetic charge", category="other",
            quantity=Decimal("1.00"), unit_price=Decimal("17.50"), discount=Decimal("0.00"),
        ), self.db, self.user)
        transfer_room(reservation.id, RoomTransferRequest(from_room_id=self.source.id, to_room_id=self.target.id), self.db, self.user)
        summary = get_folio(folio_id, self.db, self.user)
        self.assertEqual(Decimal(summary.total), Decimal("17.50"))
        self.assertEqual(self.db.get(Reservation, reservation.id).folio_id, folio_id)
        self.assertEqual(self.db.scalar(select(func.count(FolioItem.id)).where(FolioItem.folio_id == folio_id)), 1)
        self.db.rollback()
