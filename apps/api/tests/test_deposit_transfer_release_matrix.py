"""Deposit-transfer acceptance matrix for the front-desk release.

These integration tests use only the disposable PostgreSQL CI database.
"""
import unittest
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import BusinessDateState, DepositTransaction, FinancialTransaction, Guest, Reservation, Role, Room, RoomType, User, Folio, Payment
from app.pms_core import Stay
from app.phase_a_workflows import (
    DepositRequest,
    DepositApply,
    DepositTransfer,
    deposit_balance,
    receive_deposit,
    refund_deposit,
    apply_deposit,
    transfer_deposit,
)
from app.tenancy import PropertyUserAccess
from tenant_test_support import ensure_test_property


class DepositTransferReleaseMatrixTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if engine.dialect.name != "postgresql":
            raise unittest.SkipTest("HMS_DATABASE_URL is not PostgreSQL")

    def make_context(self, db, suffix=None):
        suffix = suffix or uuid4().hex[:10]
        property_ = ensure_test_property(db)
        if db.scalar(select(BusinessDateState.id).where(BusinessDateState.property_id == property_.id)) is None:
            db.add(BusinessDateState(property_id=property_.id, current_business_date=date.today()))
            db.flush()
        role = db.scalar(select(Role).where(Role.name == "admin"))
        if role is None:
            role = Role(name="admin")
            db.add(role)
            db.flush()
        user = User(username=f"deposit-transfer-{suffix}", password_hash="test", role_id=role.id)
        db.add(user)
        db.flush()
        db.add(PropertyUserAccess(
            user_id=user.id, property_id=property_.id,
            access_scope="property", is_primary=True,
        ))
        room_type = RoomType(
            property_id=property_.id, name=f"Transfer type {suffix}",
            base_rate=Decimal("100.00"),
        )
        db.add(room_type)
        db.flush()

        def make_stay(label):
            guest = Guest(property_id=property_.id, full_name=f"Transfer {label} {suffix}")
            db.add(guest)
            db.flush()
            room = Room(
                property_id=property_.id, number=f"{label}-{suffix}",
                room_type_id=room_type.id, status="reserved",
            )
            db.add(room)
            db.flush()
            reservation = Reservation(
                property_id=property_.id, guest_id=guest.id,
                check_in=date.today(), check_out=date.today() + timedelta(days=1),
                status="reserved",
            )
            db.add(reservation)
            db.flush()
            folio = Folio(reservation_id=reservation.id, status="open")
            stay = Stay(
                reservation_id=reservation.id, room_id=room.id, guest_id=guest.id,
                status="reserved", check_in=reservation.check_in,
                check_out=reservation.check_out, agreed_rate=Decimal("100.00"),
            )
            db.add_all([folio, stay])
            db.flush()
            return stay, reservation, folio

        source, source_reservation, source_folio = make_stay("SRC")
        target, target_reservation, target_folio = make_stay("DST")
        db.commit()
        return {
            "property": property_, "user": user,
            "source": source, "target": target,
            "source_reservation": source_reservation,
            "target_reservation": target_reservation,
            "source_folio": source_folio, "target_folio": target_folio,
        }

    def receive(self, db, stay, user, amount):
        return receive_deposit(
            stay.id,
            DepositRequest(amount=Decimal(amount), payment_method="cash"),
            db, user,
        )

    def test_transfer_moves_exact_amount_between_different_stays(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "100.00")
            result = transfer_deposit(
                ctx["source"].id,
                DepositTransfer(target_stay_id=ctx["target"].id, amount=Decimal("35.00")),
                db, ctx["user"],
            )
            self.assertEqual(Decimal(result["transferred"]), Decimal("35.00"))
            self.assertEqual(Decimal(result["source_balance"]), Decimal("65.00"))
            self.assertEqual(Decimal(result["target_balance"]), Decimal("35.00"))
            rows = db.scalars(select(DepositTransaction).where(
                DepositTransaction.stay_id.in_([ctx["source"].id, ctx["target"].id])
            )).all()
            self.assertEqual(
                {(row.stay_id, row.transaction_type, Decimal(row.amount)) for row in rows},
                {
                    (ctx["source"].id, "received", Decimal("100.00")),
                    (ctx["source"].id, "transfer_out", Decimal("35.00")),
                    (ctx["target"].id, "transfer_in", Decimal("35.00")),
                },
            )
            db.rollback()


if __name__ == "__main__":
    unittest.main()

    def test_full_transfer_exhausts_source_balance(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "40.00")
            result = transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("40.00"),
            ), db, ctx["user"])
            self.assertEqual(Decimal(result["source_balance"]), Decimal("0.00"))
            self.assertEqual(Decimal(result["target_balance"]), Decimal("40.00"))
            self.assertEqual(deposit_balance(db, ctx["source"].id), Decimal("0.00"))
            db.rollback()

    def test_partial_transfer_preserves_unmoved_source_balance(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "99.99")
            result = transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("0.01"),
            ), db, ctx["user"])
            self.assertEqual(Decimal(result["source_balance"]), Decimal("99.98"))
            self.assertEqual(Decimal(result["target_balance"]), Decimal("0.01"))
            db.rollback()

    def test_multiple_transfers_accumulate_without_overdrawing_source(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "75.00")
            first = transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("20.00"),
            ), db, ctx["user"])
            second = transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("15.00"),
            ), db, ctx["user"])
            self.assertEqual(Decimal(first["source_balance"]), Decimal("55.00"))
            self.assertEqual(Decimal(second["source_balance"]), Decimal("40.00"))
            self.assertEqual(Decimal(second["target_balance"]), Decimal("35.00"))
            db.rollback()

    def test_insufficient_transfer_is_rejected_without_partial_rows(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "10.00")
            before = db.scalar(select(DepositTransaction.id).order_by(DepositTransaction.id.desc()))
            with self.assertRaises(HTTPException) as rejected:
                transfer_deposit(ctx["source"].id, DepositTransfer(
                    target_stay_id=ctx["target"].id, amount=Decimal("10.01"),
                ), db, ctx["user"])
            self.assertEqual(rejected.exception.status_code, 409)
            self.assertEqual(deposit_balance(db, ctx["source"].id), Decimal("10.00"))
            self.assertEqual(deposit_balance(db, ctx["target"].id), Decimal("0.00"))
            self.assertEqual(db.scalar(select(DepositTransaction.id).order_by(DepositTransaction.id.desc())), before)
            db.rollback()

    def test_transfer_to_same_stay_is_rejected_without_rows(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "20.00")
            before = db.scalar(select(DepositTransaction.id).order_by(DepositTransaction.id.desc()))
            with self.assertRaises(HTTPException) as rejected:
                transfer_deposit(ctx["source"].id, DepositTransfer(
                    target_stay_id=ctx["source"].id, amount=Decimal("5.00"),
                ), db, ctx["user"])
            self.assertEqual(rejected.exception.status_code, 400)
            self.assertEqual(db.scalar(select(DepositTransaction.id).order_by(DepositTransaction.id.desc())), before)
            self.assertEqual(deposit_balance(db, ctx["source"].id), Decimal("20.00"))
            db.rollback()

    def test_transfer_between_stays_of_same_reservation_is_rejected(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            ctx["target"].reservation_id = ctx["source"].reservation_id
            db.flush()
            self.receive(db, ctx["source"], ctx["user"], "20.00")
            before = db.scalar(select(DepositTransaction.id).order_by(DepositTransaction.id.desc()))
            with self.assertRaises(HTTPException) as rejected:
                transfer_deposit(ctx["source"].id, DepositTransfer(
                    target_stay_id=ctx["target"].id, amount=Decimal("5.00"),
                ), db, ctx["user"])
            self.assertEqual(rejected.exception.status_code, 400)
            self.assertEqual(db.scalar(select(DepositTransaction.id).order_by(DepositTransaction.id.desc())), before)
            db.rollback()

    def test_transfer_payload_rejects_zero_and_negative_amounts(self):
        for amount in (Decimal("0.00"), Decimal("-0.01")):
            with self.subTest(amount=amount):
                with self.assertRaises(ValidationError):
                    DepositTransfer(target_stay_id=123, amount=amount)

    def test_transfer_requires_property_authorization(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            role = db.scalar(select(Role).where(Role.name == "admin"))
            outsider = User(username=f"deposit-outsider-{uuid4().hex[:10]}", password_hash="test", role_id=role.id)
            db.add(outsider)
            db.commit()
            with self.assertRaises(HTTPException) as denied:
                transfer_deposit(ctx["source"].id, DepositTransfer(
                    target_stay_id=ctx["target"].id, amount=Decimal("1.00"),
                ), db, outsider)
            self.assertEqual(denied.exception.status_code, 403)
            self.assertEqual(deposit_balance(db, ctx["source"].id), Decimal("0.00"))
            db.rollback()

    def test_transfer_adds_to_existing_target_deposit_balance(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "30.00")
            self.receive(db, ctx["target"], ctx["user"], "12.50")
            result = transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("7.50"),
            ), db, ctx["user"])
            self.assertEqual(Decimal(result["source_balance"]), Decimal("22.50"))
            self.assertEqual(Decimal(result["target_balance"]), Decimal("20.00"))
            db.rollback()

    def test_transfer_metadata_is_copied_to_both_transaction_rows(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "15.00")
            transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("5.00"),
                reference="MOVE-ADVANCE-01", notes="Guest changed reservation",
            ), db, ctx["user"])
            rows = db.scalars(select(DepositTransaction).where(
                DepositTransaction.reference == "MOVE-ADVANCE-01"
            )).all()
            self.assertEqual(len(rows), 2)
            self.assertEqual({row.notes for row in rows}, {"Guest changed reservation"})
            self.assertEqual({row.created_by for row in rows}, {ctx["user"].id})
            self.assertEqual({row.transaction_type for row in rows}, {"transfer_out", "transfer_in"})
            db.rollback()

    def test_target_can_refund_deposit_received_by_transfer(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "50.00")
            transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("20.00"),
            ), db, ctx["user"])
            refunded = refund_deposit(ctx["target"].id, DepositRequest(
                amount=Decimal("5.00"), payment_method="cash",
            ), db, ctx["user"])
            self.assertEqual(Decimal(refunded["balance"]), Decimal("15.00"))
            self.assertEqual(deposit_balance(db, ctx["source"].id), Decimal("30.00"))
            db.rollback()

    def test_target_can_apply_transferred_deposit_to_its_open_folio(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "50.00")
            transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("18.00"),
            ), db, ctx["user"])
            result = apply_deposit(ctx["target"].id, DepositApply(
                amount=Decimal("8.00"),
            ), db, ctx["user"])
            self.assertEqual(Decimal(result["balance"]), Decimal("10.00"))
            payment = db.scalar(select(Payment).where(Payment.folio_id == ctx["target_folio"].id))
            self.assertIsNotNone(payment)
            self.assertEqual(Decimal(payment.amount), Decimal("8.00"))
            self.assertEqual(payment.method, "deposit")
            db.rollback()

    def test_transfer_to_closed_folio_stay_can_be_refunded_but_not_applied(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "20.00")
            transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("10.00"),
            ), db, ctx["user"])
            ctx["target_folio"].status = "closed"
            db.commit()
            with self.assertRaises(HTTPException) as rejected:
                apply_deposit(ctx["target"].id, DepositApply(
                    amount=Decimal("5.00"),
                ), db, ctx["user"])
            self.assertEqual(rejected.exception.status_code, 409)
            self.assertEqual(deposit_balance(db, ctx["target"].id), Decimal("10.00"))
            self.assertEqual(db.scalar(select(Payment.id).where(
                Payment.folio_id == ctx["target_folio"].id
            )), None)
            db.rollback()

    def test_transfer_changes_deposit_liability_without_creating_folio_payment(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "25.00")
            transactions_before = db.scalar(select(func.count(FinancialTransaction.id)))
            payments_before = db.scalar(select(func.count(Payment.id)))
            transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("10.00"),
            ), db, ctx["user"])
            self.assertEqual(db.scalar(select(func.count(FinancialTransaction.id))), transactions_before)
            self.assertEqual(db.scalar(select(func.count(Payment.id))), payments_before)
            self.assertEqual(ctx["source_folio"].status, "open")
            self.assertEqual(ctx["target_folio"].status, "open")
            db.rollback()

    def test_combined_source_and_target_deposit_value_is_conserved_by_transfer(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "123.45")
            before = deposit_balance(db, ctx["source"].id) + deposit_balance(db, ctx["target"].id)
            transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("23.45"),
            ), db, ctx["user"])
            after = deposit_balance(db, ctx["source"].id) + deposit_balance(db, ctx["target"].id)
            self.assertEqual(before, Decimal("123.45"))
            self.assertEqual(after, before)
            db.rollback()

    def test_transfer_from_zero_balance_is_rejected(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            with self.assertRaises(HTTPException) as rejected:
                transfer_deposit(ctx["source"].id, DepositTransfer(
                    target_stay_id=ctx["target"].id, amount=Decimal("0.01"),
                ), db, ctx["user"])
            self.assertEqual(rejected.exception.status_code, 409)
            self.assertEqual(deposit_balance(db, ctx["source"].id), Decimal("0.00"))
            self.assertEqual(deposit_balance(db, ctx["target"].id), Decimal("0.00"))
            self.assertEqual(db.scalar(select(func.count(DepositTransaction.id))), 0)
            db.rollback()

    def test_transfer_to_missing_stay_is_rejected_without_debiting_source(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "12.00")
            with self.assertRaises(HTTPException) as rejected:
                transfer_deposit(ctx["source"].id, DepositTransfer(
                    target_stay_id=999999999, amount=Decimal("4.00"),
                ), db, ctx["user"])
            self.assertEqual(rejected.exception.status_code, 404)
            self.assertEqual(deposit_balance(db, ctx["source"].id), Decimal("12.00"))
            db.rollback()

    def test_transfer_from_missing_source_stay_is_not_found(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            with self.assertRaises(HTTPException) as rejected:
                transfer_deposit(999999999, DepositTransfer(
                    target_stay_id=ctx["target"].id, amount=Decimal("1.00"),
                ), db, ctx["user"])
            self.assertEqual(rejected.exception.status_code, 404)
            self.assertEqual(deposit_balance(db, ctx["target"].id), Decimal("0.00"))
            db.rollback()

    def test_transfer_uses_net_balance_after_prior_refund(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            self.receive(db, ctx["source"], ctx["user"], "30.00")
            refund_deposit(ctx["source"].id, DepositRequest(
                amount=Decimal("8.00"), payment_method="cash",
            ), db, ctx["user"])
            result = transfer_deposit(ctx["source"].id, DepositTransfer(
                target_stay_id=ctx["target"].id, amount=Decimal("22.00"),
            ), db, ctx["user"])
            self.assertEqual(Decimal(result["source_balance"]), Decimal("0.00"))
            self.assertEqual(Decimal(result["target_balance"]), Decimal("22.00"))
            db.rollback()

    def test_transfer_payload_rejects_subcent_amounts(self):
        with self.assertRaises(ValidationError):
            DepositTransfer(target_stay_id=456, amount=Decimal("0.001"))

    def test_receive_and_apply_payloads_reject_subcent_amounts(self):
        with self.assertRaises(ValidationError):
            DepositRequest(amount=Decimal("0.001"))
        with self.assertRaises(ValidationError):
            DepositApply(amount=Decimal("0.001"))
