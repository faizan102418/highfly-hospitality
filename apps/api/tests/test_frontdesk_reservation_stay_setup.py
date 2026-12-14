"""Front-desk reservation stay setup acceptance matrix.

All records are synthetic and this suite runs against the disposable PostgreSQL CI database.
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
from app.models import (
    AuditLog,
    BusinessDateState,
    DepositTransaction,
    FinancialTransaction,
    Folio,
    Guest,
    LedgerEntry,
    Reservation,
    Role,
    Room,
    RoomType,
    User,
)
from app.pms_core import Stay, StayCreate, create_reservation_stays
from app.tenancy import Organization, Property, PropertyUserAccess
from tenant_test_support import ensure_test_property


class FrontDeskReservationStaySetupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if engine.dialect.name != "postgresql":
            raise unittest.SkipTest("HMS_DATABASE_URL is not PostgreSQL")

    def make_context(self, db):
        suffix = uuid4().hex[:10]
        property_ = ensure_test_property(db)
        if db.scalar(select(BusinessDateState.id).where(
            BusinessDateState.property_id == property_.id
        )) is None:
            db.add(BusinessDateState(
                property_id=property_.id,
                current_business_date=date.today(),
            ))
            db.flush()

        role = db.scalar(select(Role).where(Role.name == "admin"))
        if role is None:
            role = Role(name="admin")
            db.add(role)
            db.flush()
        user = User(
            username=f"stay-setup-{suffix}",
            password_hash="test",
            role_id=role.id,
        )
        db.add(user)
        db.flush()
        db.add(PropertyUserAccess(
            user_id=user.id,
            property_id=property_.id,
            access_scope="property",
            is_primary=True,
        ))

        guest = Guest(
            property_id=property_.id,
            full_name=f"Stay setup guest {suffix}",
        )
        room_type = RoomType(
            property_id=property_.id,
            name=f"Stay setup type {suffix}",
            base_rate=Decimal("100.00"),
        )
        db.add_all([guest, room_type])
        db.flush()
        room = Room(
            property_id=property_.id,
            number=f"SS-{suffix}",
            room_type_id=room_type.id,
            status="available",
        )
        second_room = Room(
            property_id=property_.id,
            number=f"SS2-{suffix}",
            room_type_id=room_type.id,
            status="available",
        )
        db.add_all([room, second_room])
        db.flush()

        reservation = Reservation(
            property_id=property_.id,
            guest_id=guest.id,
            check_in=date.today(),
            check_out=date.today() + timedelta(days=2),
            status="reserved",
        )
        db.add(reservation)
        db.flush()
        folio = Folio(reservation_id=reservation.id, status="open")
        db.add(folio)
        db.flush()
        return {
            "suffix": suffix,
            "property": property_,
            "user": user,
            "guest": guest,
            "room_type": room_type,
            "room": room,
            "second_room": second_room,
            "reservation": reservation,
            "folio": folio,
        }

    def payload(self, room_id, **overrides):
        values = {
            "room_id": room_id,
            "agreed_rate": Decimal("100.00"),
        }
        values.update(overrides)
        return StayCreate(**values)

    def stay_count(self, db, reservation_id):
        return db.scalar(select(func.count(Stay.id)).where(
            Stay.reservation_id == reservation_id
        ))

    def test_create_one_stay_for_reserved_room(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(
                ctx["reservation"].id,
                [self.payload(ctx["room"].id)],
                db,
                ctx["user"],
            )
            self.assertEqual(result["reservation_id"], ctx["reservation"].id)
            self.assertEqual(len(result["stays"]), 1)
            stay = db.scalar(select(Stay).where(
                Stay.reservation_id == ctx["reservation"].id
            ))
            self.assertEqual(stay.room_id, ctx["room"].id)
            self.assertEqual(stay.guest_id, ctx["guest"].id)
            self.assertEqual(stay.status, "reserved")

    def test_create_multiple_distinct_stays_for_one_reservation(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(
                ctx["reservation"].id,
                [
                    self.payload(ctx["room"].id),
                    self.payload(ctx["second_room"].id, agreed_rate=Decimal("125.00")),
                ],
                db,
                ctx["user"],
            )
            self.assertEqual(len(result["stays"]), 2)
            self.assertEqual(
                {item["room_id"] for item in result["stays"]},
                {ctx["room"].id, ctx["second_room"].id},
            )

    def test_empty_stay_payload_is_rejected_without_rows(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(ctx["reservation"].id, [], db, ctx["user"])
            self.assertEqual(rejected.exception.status_code, 400)
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 0)
            db.rollback()

    def test_duplicate_room_ids_are_rejected_without_rows(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            payload = self.payload(ctx["room"].id)
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(
                    ctx["reservation"].id,
                    [payload, payload],
                    db,
                    ctx["user"],
                )
            self.assertEqual(rejected.exception.status_code, 400)
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 0)
            db.rollback()

    def test_second_stay_setup_attempt_is_rejected(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            create_reservation_stays(
                ctx["reservation"].id,
                [self.payload(ctx["room"].id)],
                db,
                ctx["user"],
            )
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(
                    ctx["reservation"].id,
                    [self.payload(ctx["second_room"].id)],
                    db,
                    ctx["user"],
                )
            self.assertEqual(rejected.exception.status_code, 409)
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 1)

    def test_missing_room_is_rejected_without_stay_rows(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(
                    ctx["reservation"].id,
                    [self.payload(999999999)],
                    db,
                    ctx["user"],
                )
            self.assertEqual(rejected.exception.status_code, 400)
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 0)
            db.rollback()

    def test_room_from_another_property_is_rejected(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            other_property = Property(
                organization_id=ctx["property"].organization_id,
                name=f"Other property {ctx['suffix']}",
                code=f"OTHER-{ctx['suffix']}",
                slug=f"other-{ctx['suffix']}",
            )
            db.add(other_property)
            db.flush()
            other_type = RoomType(
                property_id=other_property.id,
                name=f"Other type {ctx['suffix']}",
                base_rate=Decimal("100.00"),
            )
            db.add(other_type)
            db.flush()
            foreign_room = Room(
                property_id=other_property.id,
                number=f"FOREIGN-{ctx['suffix']}",
                room_type_id=other_type.id,
                status="available",
            )
            db.add(foreign_room)
            db.flush()
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(
                    ctx["reservation"].id,
                    [self.payload(foreign_room.id)],
                    db,
                    ctx["user"],
                )
            self.assertEqual(rejected.exception.status_code, 409)
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 0)
            db.rollback()

    def test_missing_stay_guest_is_rejected(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(
                    ctx["reservation"].id,
                    [self.payload(ctx["room"].id, guest_id=999999999)],
                    db,
                    ctx["user"],
                )
            self.assertEqual(rejected.exception.status_code, 400)
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 0)
            db.rollback()

    def test_foreign_property_guest_is_rejected(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            other_property = Property(
                organization_id=ctx["property"].organization_id,
                name=f"Guest property {ctx['suffix']}",
                code=f"GUEST-{ctx['suffix']}",
                slug=f"guest-{ctx['suffix']}",
            )
            db.add(other_property)
            db.flush()
            foreign_guest = Guest(
                property_id=other_property.id,
                full_name=f"Foreign guest {ctx['suffix']}",
            )
            db.add(foreign_guest)
            db.flush()
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(
                    ctx["reservation"].id,
                    [self.payload(ctx["room"].id, guest_id=foreign_guest.id)],
                    db,
                    ctx["user"],
                )
            self.assertEqual(rejected.exception.status_code, 409)
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 0)
            db.rollback()

    def test_received_deposit_cannot_exceed_required_deposit(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(
                    ctx["reservation"].id,
                    [self.payload(
                        ctx["room"].id,
                        deposit_required=Decimal("20.00"),
                        deposit_received=Decimal("20.01"),
                    )],
                    db,
                    ctx["user"],
                )
            self.assertEqual(rejected.exception.status_code, 400)
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 0)
            self.assertEqual(
                db.scalar(
                    select(func.count(DepositTransaction.id))
                    .join(Stay, Stay.id == DepositTransaction.stay_id)
                    .where(Stay.reservation_id == ctx["reservation"].id)
                ),
                0,
            )
            db.rollback()

    def test_received_deposit_requires_a_reservation_folio(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            db.delete(ctx["folio"])
            db.flush()
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(
                    ctx["reservation"].id,
                    [self.payload(
                        ctx["room"].id,
                        deposit_required=Decimal("20.00"),
                        deposit_received=Decimal("10.00"),
                    )],
                    db,
                    ctx["user"],
                )
            self.assertEqual(rejected.exception.status_code, 409)
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 0)
            db.rollback()

    def test_zero_received_deposit_creates_no_deposit_transaction(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(
                ctx["reservation"].id,
                [self.payload(
                    ctx["room"].id,
                    deposit_required=Decimal("20.00"),
                    deposit_received=Decimal("0.00"),
                )],
                db,
                ctx["user"],
            )
            self.assertEqual(len(result["stays"]), 1)
            self.assertEqual(
                db.scalar(
                    select(func.count(DepositTransaction.id))
                    .join(Stay, Stay.id == DepositTransaction.stay_id)
                    .where(Stay.reservation_id == ctx["reservation"].id)
                ),
                0,
            )

    def test_received_deposit_posts_transaction_and_balanced_ledger(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(
                ctx["reservation"].id,
                [self.payload(
                    ctx["room"].id,
                    deposit_required=Decimal("50.00"),
                    deposit_received=Decimal("25.00"),
                )],
                db,
                ctx["user"],
            )
            stay_id = result["stays"][0]["id"]
            deposit = db.scalar(select(DepositTransaction).where(
                DepositTransaction.stay_id == stay_id
            ))
            self.assertIsNotNone(deposit)
            self.assertEqual(deposit.transaction_type, "received")
            self.assertEqual(Decimal(deposit.amount), Decimal("25.00"))
            financial = db.scalar(select(FinancialTransaction).where(
                FinancialTransaction.reservation_id == ctx["reservation"].id
            ))
            self.assertIsNotNone(financial)
            entries = db.scalars(select(LedgerEntry).where(
                LedgerEntry.transaction_id == financial.id
            )).all()
            debits = sum(
                (Decimal(entry.amount) for entry in entries if entry.direction == "debit"),
                Decimal("0.00"),
            )
            credits = sum(
                (Decimal(entry.amount) for entry in entries if entry.direction == "credit"),
                Decimal("0.00"),
            )
            self.assertEqual(debits, credits)

    def test_stay_setup_audit_records_room_ids(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            create_reservation_stays(
                ctx["reservation"].id,
                [self.payload(ctx["room"].id)],
                db,
                ctx["user"],
            )
            audit_row = db.scalar(select(AuditLog).where(
                AuditLog.action == "create",
                AuditLog.entity_type == "stay",
                AuditLog.entity_id == str(ctx["reservation"].id),
            ).order_by(AuditLog.id.desc()))
            self.assertIsNotNone(audit_row)
            self.assertEqual(audit_row.property_id, ctx["property"].id)
            self.assertIn(str(ctx["room"].id), audit_row.details)

    def test_stay_setup_is_denied_without_property_access(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            role = db.scalar(select(Role).where(Role.name == "admin"))
            outsider = User(
                username=f"stay-outsider-{ctx['suffix']}",
                password_hash="test",
                role_id=role.id,
            )
            db.add(outsider)
            db.flush()
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(
                    ctx["reservation"].id,
                    [self.payload(ctx["room"].id)],
                    db,
                    outsider,
                )
            self.assertEqual(rejected.exception.status_code, 403)
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 0)
            db.rollback()

    def test_missing_reservation_returns_not_found(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            with self.assertRaises(HTTPException) as rejected:
                create_reservation_stays(
                    999999999,
                    [self.payload(ctx["room"].id)],
                    db,
                    ctx["user"],
                )
            self.assertEqual(rejected.exception.status_code, 404)
            db.rollback()

    def test_percent_discount_is_applied_to_stay_rate(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(
                ctx["reservation"].id,
                [self.payload(
                    ctx["room"].id,
                    agreed_rate=Decimal("200.00"),
                    discount_percent=Decimal("10.00"),
                )],
                db,
                ctx["user"],
            )
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(Decimal(stay.discount_amount), Decimal("20.00"))
            self.assertEqual(Decimal(stay.agreed_rate), Decimal("180.00"))

    def test_fixed_discount_is_applied_to_stay_rate(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(
                ctx["reservation"].id,
                [self.payload(
                    ctx["room"].id,
                    agreed_rate=Decimal("200.00"),
                    discount_amount=Decimal("15.00"),
                )],
                db,
                ctx["user"],
            )
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(Decimal(stay.discount_amount), Decimal("15.00"))
            self.assertEqual(Decimal(stay.agreed_rate), Decimal("185.00"))

    def test_percentage_and_fixed_discounts_are_combined(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(
                ctx["reservation"].id,
                [self.payload(
                    ctx["room"].id,
                    agreed_rate=Decimal("200.00"),
                    discount_percent=Decimal("10.00"),
                    discount_amount=Decimal("5.00"),
                )],
                db,
                ctx["user"],
            )
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(Decimal(stay.discount_amount), Decimal("25.00"))
            self.assertEqual(Decimal(stay.agreed_rate), Decimal("175.00"))

    def test_discount_is_capped_at_gross_rate(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(
                ctx["reservation"].id,
                [self.payload(
                    ctx["room"].id,
                    agreed_rate=Decimal("100.00"),
                    discount_percent=Decimal("100.00"),
                    discount_amount=Decimal("75.00"),
                )],
                db,
                ctx["user"],
            )
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(Decimal(stay.discount_amount), Decimal("100.00"))
            self.assertEqual(Decimal(stay.agreed_rate), Decimal("0.00"))

    def test_checked_in_reservation_creates_checked_in_stay(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            ctx["reservation"].status = "checked_in"
            db.flush()
            result = create_reservation_stays(
                ctx["reservation"].id,
                [self.payload(ctx["room"].id)],
                db,
                ctx["user"],
            )
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(stay.status, "checked_in")
            self.assertIsNotNone(stay.actual_check_in)

    def test_payload_rejects_negative_rate_and_discounts(self):
        invalid = (
            {"agreed_rate": Decimal("-0.01")},
            {"discount_percent": Decimal("-0.01")},
            {"discount_amount": Decimal("-0.01")},
            {"deposit_required": Decimal("-0.01")},
            {"deposit_received": Decimal("-0.01")},
        )
        for values in invalid:
            with self.subTest(values=values):
                payload = {"room_id": 1, "agreed_rate": Decimal("100.00")}
                payload.update(values)
                with self.assertRaises(ValidationError):
                    StayCreate(**payload)

    def test_payload_rejects_percentage_discount_above_one_hundred(self):
        with self.assertRaises(ValidationError):
            StayCreate(
                room_id=1,
                agreed_rate=Decimal("100.00"),
                discount_percent=Decimal("100.01"),
            )

    def test_payload_rejects_unknown_payment_due_policy(self):
        with self.assertRaises(ValidationError):
            StayCreate(
                room_id=1,
                agreed_rate=Decimal("100.00"),
                payment_due_policy="immediately",
            )

    def test_payload_rejects_unknown_deposit_payment_method(self):
        with self.assertRaises(ValidationError):
            StayCreate(
                room_id=1,
                agreed_rate=Decimal("100.00"),
                deposit_method="crypto",
            )

    def test_invalid_second_room_does_not_persist_partial_stay_after_request_rollback(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            with self.assertRaises(HTTPException):
                create_reservation_stays(
                    ctx["reservation"].id,
                    [
                        self.payload(ctx["room"].id),
                        self.payload(999999999),
                    ],
                    db,
                    ctx["user"],
                )
            db.rollback()
            self.assertEqual(self.stay_count(db, ctx["reservation"].id), 0)

    def test_reservation_guest_is_used_when_stay_guest_is_omitted(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id)
            ], db, ctx["user"])
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(stay.guest_id, ctx["guest"].id)

    def test_stay_notes_are_persisted(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, notes="Late arrival; keep key at reception")
            ], db, ctx["user"])
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(stay.notes, "Late arrival; keep key at reception")

    def test_stay_dates_match_parent_reservation_dates(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id)
            ], db, ctx["user"])
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(stay.check_in, ctx["reservation"].check_in)
            self.assertEqual(stay.check_out, ctx["reservation"].check_out)

    def test_created_stay_retains_parent_reservation_id(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id)
            ], db, ctx["user"])
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(stay.reservation_id, ctx["reservation"].id)

    def test_zero_deposit_requirement_is_stored_as_zero(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, deposit_required=Decimal("0.00"))
            ], db, ctx["user"])
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(Decimal(stay.deposit_required), Decimal("0.00"))

    def test_received_deposit_equal_to_required_is_accepted(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, deposit_required=Decimal("30.00"),
                             deposit_received=Decimal("30.00"))
            ], db, ctx["user"])
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(Decimal(stay.deposit_received), Decimal("30.00"))

    def test_card_deposit_method_is_persisted(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, deposit_required=Decimal("20.00"),
                             deposit_received=Decimal("10.00"), deposit_method="card")
            ], db, ctx["user"])
            deposit = db.scalar(select(DepositTransaction).where(
                DepositTransaction.stay_id == result["stays"][0]["id"]))
            self.assertEqual(deposit.payment_method, "card")

    def test_bank_transfer_deposit_method_is_persisted(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, deposit_required=Decimal("20.00"),
                             deposit_received=Decimal("10.00"), deposit_method="bank_transfer")
            ], db, ctx["user"])
            deposit = db.scalar(select(DepositTransaction).where(
                DepositTransaction.stay_id == result["stays"][0]["id"]))
            self.assertEqual(deposit.payment_method, "bank_transfer")

    def test_received_deposit_references_reservation_folio(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, deposit_required=Decimal("20.00"),
                             deposit_received=Decimal("10.00"))
            ], db, ctx["user"])
            deposit = db.scalar(select(DepositTransaction).where(
                DepositTransaction.stay_id == result["stays"][0]["id"]))
            self.assertEqual(deposit.folio_id, ctx["folio"].id)

    def test_no_deposit_receipt_creates_no_financial_transaction(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id)
            ], db, ctx["user"])
            self.assertEqual(db.scalar(select(func.count(FinancialTransaction.id)).where(
                FinancialTransaction.reservation_id == ctx["reservation"].id)), 0)

    def test_multiple_created_stays_have_distinct_ids(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id), self.payload(ctx["second_room"].id)
            ], db, ctx["user"])
            ids = [item["id"] for item in result["stays"]]
            self.assertEqual(len(ids), len(set(ids)))

    def test_deposit_on_second_room_is_linked_to_second_stay(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id),
                self.payload(ctx["second_room"].id, deposit_required=Decimal("15.00"),
                             deposit_received=Decimal("5.00")),
            ], db, ctx["user"])
            deposit = db.scalar(select(DepositTransaction).where(
                DepositTransaction.stay_id == result["stays"][1]["id"]
            ))
            self.assertIsNotNone(deposit)
            self.assertEqual(deposit.stay_id, result["stays"][1]["id"])

    def test_multiple_stay_deposits_create_separate_financial_transactions(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, deposit_required=Decimal("20.00"),
                             deposit_received=Decimal("10.00")),
                self.payload(ctx["second_room"].id, deposit_required=Decimal("30.00"),
                             deposit_received=Decimal("15.00")),
            ], db, ctx["user"])
            self.assertEqual(db.scalar(select(func.count(FinancialTransaction.id)).where(
                FinancialTransaction.reservation_id == ctx["reservation"].id)), 2)

    def test_at_booking_payment_policy_is_persisted(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, payment_due_policy="at_booking")
            ], db, ctx["user"])
            self.assertEqual(db.get(Stay, result["stays"][0]["id"]).payment_due_policy, "at_booking")

    def test_at_checkin_payment_policy_is_persisted(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, payment_due_policy="at_checkin")
            ], db, ctx["user"])
            self.assertEqual(db.get(Stay, result["stays"][0]["id"]).payment_due_policy, "at_checkin")

    def test_partial_payment_policy_is_persisted(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, payment_due_policy="partial")
            ], db, ctx["user"])
            self.assertEqual(db.get(Stay, result["stays"][0]["id"]).payment_due_policy, "partial")

    def test_zero_discount_is_persisted_for_undiscounted_stay(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, agreed_rate=Decimal("123.45"))
            ], db, ctx["user"])
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(Decimal(stay.discount_amount), Decimal("0.00"))
            self.assertEqual(Decimal(stay.agreed_rate), Decimal("123.45"))

    def test_fixed_discount_equal_to_gross_produces_zero_net_rate(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, agreed_rate=Decimal("90.00"),
                             discount_amount=Decimal("90.00"))
            ], db, ctx["user"])
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(Decimal(stay.discount_amount), Decimal("90.00"))
            self.assertEqual(Decimal(stay.agreed_rate), Decimal("0.00"))

    def test_percentage_discount_uses_half_up_currency_rounding(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, agreed_rate=Decimal("12.05"),
                             discount_percent=Decimal("10.00"))
            ], db, ctx["user"])
            stay = db.get(Stay, result["stays"][0]["id"])
            self.assertEqual(Decimal(stay.discount_amount), Decimal("1.21"))
            self.assertEqual(Decimal(stay.agreed_rate), Decimal("10.84"))

    def test_payment_policy_defaults_to_at_checkout(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id)
            ], db, ctx["user"])
            self.assertEqual(db.get(Stay, result["stays"][0]["id"]).payment_due_policy, "at_checkout")

    def test_response_reports_received_and_required_deposit_amounts(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            result = create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id, deposit_required=Decimal("40.00"),
                             deposit_received=Decimal("12.00"))
            ], db, ctx["user"])
            self.assertEqual(result["stays"][0]["deposit_required"], "40.00")
            self.assertEqual(result["stays"][0]["deposit_received"], "12.00")

    def test_stay_setup_does_not_change_parent_reservation_status(self):
        with Session(engine) as db:
            ctx = self.make_context(db)
            create_reservation_stays(ctx["reservation"].id, [
                self.payload(ctx["room"].id)
            ], db, ctx["user"])
            db.refresh(ctx["reservation"])
            self.assertEqual(ctx["reservation"].status, "reserved")
