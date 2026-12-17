"""Focused regression tests for reservation terminal-state financial guards."""

import unittest
from decimal import Decimal
from unittest.mock import MagicMock, patch
from types import SimpleNamespace

from fastapi import HTTPException

from app.db import Base
from app.models import FinancialTransaction, Guest, LedgerEntry, Reservation, ReservationRoom, Role, Room, RoomType, User
from app.phase_a_workflows import (
    DepositRequest,
    lock_stay_for_deposit_mutation,
    receive_deposit,
    refund_deposit,
)
from app.pms_core import Stay
from app.reservation_workflows import (
    ActionReason,
    cancel_reservation,
    ensure_no_outstanding_reservation_deposits,
    mark_no_show,
    lock_rooms,
    locked_authorized_reservation_or_404,
)
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session
from tenant_test_support import ensure_test_property, ensure_test_property_access
from datetime import date, timedelta


class ReservationTerminalDepositGuardTests(unittest.TestCase):
    def make_db(self, stay_ids):
        db = MagicMock()
        db.scalars.return_value.all.return_value = [SimpleNamespace(id=stay_id) for stay_id in stay_ids]
        return db

    def test_room_lock_helper_empty_input_avoids_database_query(self):
        db = MagicMock()
        self.assertEqual(lock_rooms(db, []), {})
        db.scalars.assert_not_called()

    def test_room_lock_helper_sorts_deduplicates_and_refreshes_rows(self):
        db = MagicMock()
        db.scalars.return_value.all.return_value = [
            SimpleNamespace(id=2),
            SimpleNamespace(id=5),
        ]
        locked = lock_rooms(db, [5, 2, 5])
        self.assertEqual(set(locked), {2, 5})
        statement = db.scalars.call_args.args[0]
        self.assertEqual(statement.get_execution_options().get("populate_existing"), True)
        self.assertIsNotNone(statement._for_update_arg)
        self.assertIn([2, 5], statement.compile().params.values())
        self.assertIn("ORDER BY rooms.id", str(statement))

    def test_deposit_guard_locks_and_refreshes_stays_before_balance_reads(self):
        db = self.make_db([101, 102])
        with patch(
            "app.deposit_transfer.stay_deposit_balance",
            side_effect=[Decimal("0.00"), Decimal("0.00")],
        ):
            ensure_no_outstanding_reservation_deposits(db, 41)
        statement = db.scalars.call_args.args[0]
        self.assertIsNotNone(statement._for_update_arg)
        self.assertEqual(statement.get_execution_options().get("populate_existing"), True)
        self.assertIn("ORDER BY stays.id", str(statement))

    def test_reservation_without_stays_can_be_terminated(self):
        db = self.make_db([])
        with patch("app.deposit_transfer.stay_deposit_balance") as balance:
            ensure_no_outstanding_reservation_deposits(db, 41)
        balance.assert_not_called()

    def test_reservation_with_fully_cleared_deposits_can_be_terminated(self):
        db = self.make_db([101, 102])
        with patch(
            "app.deposit_transfer.stay_deposit_balance",
            side_effect=[Decimal("0.00"), Decimal("0.00")],
        ):
            ensure_no_outstanding_reservation_deposits(db, 41)

    def test_one_outstanding_stay_deposit_blocks_termination(self):
        db = self.make_db([101])
        with patch(
            "app.deposit_transfer.stay_deposit_balance",
            return_value=Decimal("125.50"),
        ):
            with self.assertRaises(HTTPException) as rejected:
                ensure_no_outstanding_reservation_deposits(db, 41)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertIn("125.50", rejected.exception.detail)

    def test_outstanding_deposits_are_aggregated_across_all_stays(self):
        db = self.make_db([101, 102, 103])
        with patch(
            "app.deposit_transfer.stay_deposit_balance",
            side_effect=[
                Decimal("50.25"),
                Decimal("0.00"),
                Decimal("74.75"),
            ],
        ):
            with self.assertRaises(HTTPException) as rejected:
                ensure_no_outstanding_reservation_deposits(db, 41)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertIn("125.00", rejected.exception.detail)

    def test_zero_and_negative_balances_do_not_create_liability(self):
        db = self.make_db([101, 102])
        with patch(
            "app.deposit_transfer.stay_deposit_balance",
            side_effect=[Decimal("0.00"), Decimal("-1.00")],
        ):
            ensure_no_outstanding_reservation_deposits(db, 41)



class ReservationTerminalEndpointTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        Base.metadata.create_all(bind=cls.engine)

    def setUp(self):
        self.db = Session(self.engine)
        self.property = ensure_test_property(self.db)
        role = Role(name=f"reservation-terminal-{id(self)}")
        self.db.add(role)
        self.db.flush()
        self.user = User(username=f"reservation-terminal-{id(self)}", password_hash="test", role_id=role.id)
        self.db.add(self.user)
        self.db.flush()
        ensure_test_property_access(self.db, self.user.id, self.property.id)
        guest = Guest(property_id=self.property.id, full_name="Terminal guard guest")
        room_type = RoomType(property_id=self.property.id, name=f"Terminal type {id(self)}", base_rate=100)
        self.db.add_all([guest, room_type])
        self.db.flush()
        self.room = Room(property_id=self.property.id, number=f"RT-{id(self)}", room_type_id=room_type.id, status="reserved")
        self.db.add(self.room)
        self.db.flush()
        self.reservation = Reservation(
            property_id=self.property.id,
            guest_id=guest.id,
            check_in=date.today(),
            check_out=date.today() + timedelta(days=1),
            status="reserved",
        )
        self.db.add(self.reservation)
        self.db.flush()
        self.db.add(ReservationRoom(reservation_id=self.reservation.id, room_id=self.room.id))
        self.stay = Stay(
            reservation_id=self.reservation.id,
            room_id=self.room.id,
            guest_id=guest.id,
            status="reserved",
            check_in=self.reservation.check_in,
            check_out=self.reservation.check_out,
            agreed_rate=Decimal("100.00"),
        )
        self.db.add(self.stay)
        self.db.commit()

    def tearDown(self):
        self.db.rollback()
        self.db.close()

    def test_deposit_receipt_uses_reservation_first_lock(self):
        from types import SimpleNamespace
        db = MagicMock()
        stay = SimpleNamespace(id=101, reservation_id=41)
        user = SimpleNamespace(id=7)
        with (
            patch("app.phase_a_workflows.lock_stay_for_deposit_mutation", return_value=stay) as lock,
            patch("app.phase_a_workflows.post_transaction"),
            patch("app.phase_a_workflows.audit"),
            patch("app.phase_a_workflows.deposit_balance", return_value=Decimal("10.00")),
        ):
            result = receive_deposit(101, DepositRequest(amount=Decimal("10.00")), db, user)
        lock.assert_called_once_with(db, 101, 7)
        self.assertEqual(result["stay_id"], 101)

    def test_deposit_refund_uses_reservation_first_lock(self):
        from types import SimpleNamespace
        db = MagicMock()
        stay = SimpleNamespace(id=101, reservation_id=41)
        user = SimpleNamespace(id=7)
        with (
            patch("app.phase_a_workflows.lock_stay_for_deposit_mutation", return_value=stay) as lock,
            patch("app.phase_a_workflows.post_transaction"),
            patch("app.phase_a_workflows.audit"),
            patch("app.phase_a_workflows.deposit_balance", side_effect=[Decimal("20.00"), Decimal("10.00")]),
        ):
            result = refund_deposit(101, DepositRequest(amount=Decimal("10.00")), db, user)
        lock.assert_called_once_with(db, 101, 7)
        self.assertEqual(result["stay_id"], 101)

    def test_cancel_endpoint_rejects_real_outstanding_ledger_deposit(self):
        received = FinancialTransaction(
            property_id=self.property.id,
            transaction_no=f"RT-CANCEL-DEP-{id(self)}",
            business_date=date.today(),
            transaction_type="deposit_received",
            description="Synthetic deposit receipt",
            created_by=self.user.id,
        )
        self.db.add(received)
        self.db.flush()
        self.db.add(LedgerEntry(
            transaction_id=received.id,
            account="Guest Deposits",
            direction="credit",
            amount=Decimal("40.00"),
            stay_id=self.stay.id,
        ))
        self.db.commit()

        with self.assertRaises(HTTPException) as rejected:
            cancel_reservation(self.reservation.id, None, self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.db.get(Reservation, self.reservation.id).status, "reserved")
        self.assertEqual(self.db.get(Room, self.room.id).status, "reserved")

    def test_real_ledger_deposit_liability_blocks_until_refunded(self):
        received = FinancialTransaction(
            property_id=self.property.id,
            transaction_no=f"RT-DEP-IN-{id(self)}",
            business_date=date.today(),
            transaction_type="deposit_received",
            description="Synthetic deposit receipt",
            created_by=self.user.id,
        )
        self.db.add(received)
        self.db.flush()
        self.db.add(LedgerEntry(
            transaction_id=received.id,
            account="Guest Deposits",
            direction="credit",
            amount=Decimal("85.25"),
            stay_id=self.stay.id,
        ))
        self.db.commit()

        with self.assertRaises(HTTPException) as rejected:
            ensure_no_outstanding_reservation_deposits(self.db, self.reservation.id)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertIn("85.25", rejected.exception.detail)

        refunded = FinancialTransaction(
            property_id=self.property.id,
            transaction_no=f"RT-DEP-OUT-{id(self)}",
            business_date=date.today(),
            transaction_type="deposit_refund",
            description="Synthetic deposit refund",
            created_by=self.user.id,
        )
        self.db.add(refunded)
        self.db.flush()
        self.db.add(LedgerEntry(
            transaction_id=refunded.id,
            account="Guest Deposits",
            direction="debit",
            amount=Decimal("85.25"),
            stay_id=self.stay.id,
        ))
        self.db.commit()
        ensure_no_outstanding_reservation_deposits(self.db, self.reservation.id)

    def test_reservation_lock_helper_refreshes_stale_identity_map_state(self):
        original = self.reservation.notes
        self.db.execute(
            update(Reservation)
            .where(Reservation.id == self.reservation.id)
            .values(notes="updated by concurrent transaction")
            .execution_options(synchronize_session=False)
        )
        locked = locked_authorized_reservation_or_404(
            self.db, self.reservation.id, self.user.id
        )
        self.assertEqual(locked.notes, "updated by concurrent transaction")
        self.assertNotEqual(locked.notes, original)

    def test_deposit_mutation_lock_helper_returns_authorized_stay(self):
        locked = lock_stay_for_deposit_mutation(self.db, self.stay.id, self.user.id)
        self.assertEqual(locked.id, self.stay.id)
        self.assertEqual(locked.reservation_id, self.reservation.id)

    def test_cancel_does_not_mutate_reservation_or_room_when_deposit_guard_rejects(self):
        with patch(
            "app.reservation_workflows.ensure_no_outstanding_reservation_deposits",
            side_effect=HTTPException(status_code=409, detail="Outstanding deposit"),
        ):
            with self.assertRaises(HTTPException) as rejected:
                cancel_reservation(self.reservation.id, ActionReason(reason="guest cancelled"), self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.db.get(Reservation, self.reservation.id).status, "reserved")
        self.assertEqual(self.db.get(Room, self.room.id).status, "reserved")

    def test_no_show_does_not_mutate_reservation_or_room_when_deposit_guard_rejects(self):
        with patch(
            "app.reservation_workflows.ensure_no_outstanding_reservation_deposits",
            side_effect=HTTPException(status_code=409, detail="Outstanding deposit"),
        ):
            with self.assertRaises(HTTPException) as rejected:
                mark_no_show(self.reservation.id, ActionReason(reason="arrival not taken"), self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        self.assertEqual(self.db.get(Reservation, self.reservation.id).status, "reserved")
        self.assertEqual(self.db.get(Room, self.room.id).status, "reserved")

    def test_checked_in_reservation_cannot_be_cancelled(self):
        self.reservation.status = "checked_in"
        self.db.commit()
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits") as guard:
            with self.assertRaises(HTTPException) as rejected:
                cancel_reservation(self.reservation.id, None, self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        guard.assert_not_called()
        self.assertEqual(self.db.get(Reservation, self.reservation.id).status, "checked_in")
        self.assertEqual(self.db.get(Room, self.room.id).status, "reserved")

    def test_checked_in_reservation_cannot_be_marked_no_show(self):
        self.reservation.status = "checked_in"
        self.db.commit()
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits") as guard:
            with self.assertRaises(HTTPException) as rejected:
                mark_no_show(self.reservation.id, None, self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        guard.assert_not_called()
        self.assertEqual(self.db.get(Reservation, self.reservation.id).status, "checked_in")
        self.assertEqual(self.db.get(Room, self.room.id).status, "reserved")

    def test_repeated_cancellation_does_not_run_financial_guard_twice(self):
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits") as guard:
            cancel_reservation(self.reservation.id, None, self.db, self.user)
            with self.assertRaises(HTTPException) as rejected:
                cancel_reservation(self.reservation.id, None, self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        guard.assert_called_once_with(self.db, self.reservation.id)
        self.assertEqual(self.db.get(Reservation, self.reservation.id).status, "cancelled")

    def test_cancelled_reservation_cannot_later_be_marked_no_show(self):
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits") as guard:
            cancel_reservation(self.reservation.id, None, self.db, self.user)
            with self.assertRaises(HTTPException) as rejected:
                mark_no_show(self.reservation.id, None, self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        guard.assert_called_once()
        self.assertEqual(self.db.get(Reservation, self.reservation.id).status, "cancelled")

    def test_cancel_handles_reservation_without_room_assignments(self):
        self.db.query(ReservationRoom).filter(
            ReservationRoom.reservation_id == self.reservation.id
        ).delete()
        self.db.commit()
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits") as guard:
            result = cancel_reservation(self.reservation.id, None, self.db, self.user)
        guard.assert_called_once_with(self.db, self.reservation.id)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(result["room_ids"], [])

    def test_no_show_handles_reservation_without_room_assignments(self):
        self.db.query(ReservationRoom).filter(
            ReservationRoom.reservation_id == self.reservation.id
        ).delete()
        self.db.commit()
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits") as guard:
            result = mark_no_show(self.reservation.id, None, self.db, self.user)
        guard.assert_called_once_with(self.db, self.reservation.id)
        self.assertEqual(result["status"], "no_show")
        self.assertEqual(result["room_ids"], [])

    def test_cancel_preserves_out_of_order_room_state(self):
        self.room.status = "out_of_order"
        self.db.commit()
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits"):
            cancel_reservation(self.reservation.id, None, self.db, self.user)
        self.assertEqual(self.db.get(Room, self.room.id).status, "out_of_order")

    def test_no_show_preserves_occupied_room_state(self):
        self.room.status = "occupied"
        self.db.commit()
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits"):
            mark_no_show(self.reservation.id, None, self.db, self.user)
        self.assertEqual(self.db.get(Room, self.room.id).status, "occupied")

    def test_cancel_does_not_mark_dirty_room_available(self):
        self.room.status = "dirty"
        self.db.commit()
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits"):
            cancel_reservation(self.reservation.id, None, self.db, self.user)
        self.assertEqual(self.db.get(Room, self.room.id).status, "dirty")

    def test_no_show_does_not_mark_dirty_room_available(self):
        self.room.status = "dirty"
        self.db.commit()
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits"):
            mark_no_show(self.reservation.id, None, self.db, self.user)
        self.assertEqual(self.db.get(Room, self.room.id).status, "dirty")

    def test_future_reservation_cannot_be_marked_no_show(self):
        self.reservation.check_in = date.today() + timedelta(days=1)
        self.db.commit()
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits") as guard:
            with self.assertRaises(HTTPException) as rejected:
                mark_no_show(self.reservation.id, None, self.db, self.user)
        self.assertEqual(rejected.exception.status_code, 409)
        guard.assert_not_called()
        self.assertEqual(self.db.get(Reservation, self.reservation.id).status, "reserved")
        self.assertEqual(self.db.get(Room, self.room.id).status, "reserved")

    def test_cancel_releases_reserved_room_after_financial_guard_passes(self):
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits") as guard:
            result = cancel_reservation(self.reservation.id, None, self.db, self.user)
        guard.assert_called_once_with(self.db, self.reservation.id)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual(self.db.get(Room, self.room.id).status, "available")

    def test_no_show_releases_reserved_room_after_financial_guard_passes(self):
        with patch("app.reservation_workflows.ensure_no_outstanding_reservation_deposits") as guard:
            result = mark_no_show(self.reservation.id, None, self.db, self.user)
        guard.assert_called_once_with(self.db, self.reservation.id)
        self.assertEqual(result["status"], "no_show")
        self.assertEqual(self.db.get(Room, self.room.id).status, "available")


if __name__ == "__main__":
    unittest.main()
