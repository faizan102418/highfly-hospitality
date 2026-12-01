"""Release-readiness regressions for front-desk tenant boundaries.

These integration tests run only against the disposable PostgreSQL CI database.
"""
import unittest
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import engine
from app.main import check_in_reservation, check_out_reservation, create_reservation, transfer_room, list_guests, update_guest
from app.models import BusinessDateState, Folio, FolioItem, FinancialTransaction, Guest, Payment, Reservation, ReservationRoom, Role, Room, RoomType, User
from app.schemas import GuestCreate, ReservationCreate, RoomTransferRequest
from app.housekeeping_control import HousekeepingTaskCreate, create_task, start_task, complete_task
from app.billing import PaymentCreate, FolioItemCreate, add_folio_item, add_payment, get_folio
from app.reservation_workflows import (
    ReservationRoomSetup,
    ReservationWorkflowCreate,
    create_reservation_workflow,
    update_reservation,
    ReservationUpdate,
)
from app.pms_core import Stay
from app.phase_a_workflows import stay_or_404 as authorized_stay_or_404
from app.phase_a_workflows import (
    DepositApply,
    DepositRequest,
    apply_deposit,
    receive_deposit,
    refund_deposit,
)
from app.models import DepositTransaction, LedgerEntry
from app.tenancy import Organization, Property, PropertyUserAccess
from tenant_test_support import ensure_test_property


class FrontDeskReleaseRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if engine.dialect.name != "postgresql":
            raise unittest.SkipTest("HMS_DATABASE_URL is not PostgreSQL")

    def test_synthetic_reservation_payment_checkout_and_housekeeping_flow(self):
        suffix = uuid4().hex[:10]
        with Session(engine) as db:
            property_ = ensure_test_property(db)
            role = db.scalar(select(Role).where(Role.name == "admin"))
            if role is None:
                role = Role(name="admin")
                db.add(role)
                db.flush()
            user = User(username=f"frontdesk-e2e-{suffix}", password_hash="test", role_id=role.id)
            db.add(user)
            db.flush()
            db.add(PropertyUserAccess(
                user_id=user.id,
                property_id=property_.id,
                access_scope="property",
                is_primary=True,
            ))
            if db.scalar(select(BusinessDateState.id).where(BusinessDateState.property_id == property_.id)) is None:
                db.add(BusinessDateState(property_id=property_.id, current_business_date=date.today()))
            guest = Guest(property_id=property_.id, full_name=f"Synthetic E2E {suffix}", phone=f"030{suffix[:8]}")
            room_type = RoomType(property_id=property_.id, name=f"E2E type {suffix}", base_rate=Decimal("100.00"))
            db.add_all([guest, room_type])
            db.flush()
            room = Room(property_id=property_.id, number=f"E2E-{suffix}", room_type_id=room_type.id, status="available")
            db.add(room)
            db.commit()

            reservation = create_reservation(
                ReservationCreate(
                    guest_id=guest.id,
                    check_in=date.today(),
                    check_out=date.today() + timedelta(days=1),
                    room_ids=[room.id],
                ),
                db,
                user,
            )
            reservation_id = reservation.id
            folio_id = reservation.folio_id
            self.assertEqual(reservation.status, "reserved")

            checked_in = check_in_reservation(reservation_id, db, user)
            self.assertEqual(checked_in.status, "checked_in")
            with self.assertRaises(HTTPException) as repeated_checkin:
                check_in_reservation(reservation_id, db, user)
            self.assertEqual(repeated_checkin.exception.status_code, 409)

            charge = add_folio_item(
                folio_id,
                FolioItemCreate(
                    description="Synthetic room service",
                    category="other",
                    quantity=Decimal("1.00"),
                    unit_price=Decimal("100.00"),
                    discount=Decimal("0.00"),
                ),
                db,
                user,
            )
            self.assertEqual(Decimal(charge.line_total), Decimal("100.00"))

            transactions_before_rejected_checkout = db.scalar(
                select(func.count(FinancialTransaction.id)).where(FinancialTransaction.folio_id == folio_id)
            )
            items_before_rejected_checkout = db.scalar(
                select(func.count(FolioItem.id)).where(FolioItem.folio_id == folio_id)
            )
            with self.assertRaises(HTTPException) as unsettled_checkout:
                check_out_reservation(reservation_id, db, user)
            self.assertEqual(unsettled_checkout.exception.status_code, 409)
            self.assertEqual(db.get(Reservation, reservation_id).status, "checked_in")
            self.assertEqual(db.get(Folio, folio_id).status, "open")
            self.assertEqual(
                db.scalar(select(func.count(FinancialTransaction.id)).where(FinancialTransaction.folio_id == folio_id)),
                transactions_before_rejected_checkout,
                "failed checkout must roll back any room-night ledger postings",
            )
            self.assertEqual(
                db.scalar(select(func.count(FolioItem.id)).where(FolioItem.folio_id == folio_id)),
                items_before_rejected_checkout,
                "failed checkout must not leave partial folio charges",
            )

            payment_payload = PaymentCreate(amount=Decimal("100.00"), method="cash", reference=f"SYN-{suffix}")
            payment = add_payment(folio_id, payment_payload, f"e2e-{suffix}", db, user)
            replay = add_payment(folio_id, payment_payload, f"e2e-{suffix}", db, user)
            self.assertEqual(payment.id, replay.id)
            self.assertEqual(
                db.scalar(select(func.count(Payment.id)).where(Payment.folio_id == folio_id)),
                1,
            )
            summary = get_folio(folio_id, db, user)
            self.assertEqual(Decimal(summary.total), Decimal("100.00"))
            self.assertEqual(Decimal(summary.paid), Decimal("100.00"))
            self.assertEqual(Decimal(summary.balance), Decimal("0.00"))

            checked_out = check_out_reservation(reservation_id, db, user)
            self.assertEqual(checked_out.status, "checked_out")
            self.assertEqual(db.get(Folio, folio_id).status, "closed")
            self.assertEqual(db.get(Room, room.id).status, "dirty")
            with self.assertRaises(HTTPException) as repeated_checkout:
                check_out_reservation(reservation_id, db, user)
            self.assertEqual(repeated_checkout.exception.status_code, 409)
            self.assertEqual(
                db.scalar(select(func.count(Payment.id)).where(Payment.folio_id == folio_id)),
                1,
            )

            task = create_task(
                room.id,
                HousekeepingTaskCreate(task_type="checkout_clean", reason="Synthetic checkout handoff"),
                db,
                user,
            )
            started = start_task(task["id"], db, user)
            self.assertEqual(started["status"], "in_progress")
            completed = complete_task(task["id"], db, user)
            self.assertEqual(completed["status"], "completed")
            self.assertEqual(db.get(Room, room.id).status, "available")

            ledger_transactions = db.scalars(
                select(FinancialTransaction).where(FinancialTransaction.folio_id == folio_id)
            ).all()
            self.assertTrue(ledger_transactions, "charge/payment must post to the authoritative ledger")
            self.assertEqual(
                db.scalar(select(func.count(FolioItem.id)).where(FolioItem.folio_id == folio_id)),
                1,
            )
            db.rollback()

    def test_room_transfer_rejects_dirty_or_occupied_destination_without_partial_mutation(self):
        suffix = uuid4().hex[:10]
        with Session(engine) as db:
            property_ = ensure_test_property(db)
            if db.scalar(
                select(BusinessDateState.id).where(BusinessDateState.property_id == property_.id)
            ) is None:
                db.add(BusinessDateState(property_id=property_.id, current_business_date=date.today()))
                db.flush()
            role = db.scalar(select(Role).where(Role.name == "admin"))
            if role is None:
                role = Role(name="admin")
                db.add(role)
                db.flush()
            user = User(username=f"room-transfer-{suffix}", password_hash="test", role_id=role.id)
            db.add(user)
            db.flush()
            db.add(PropertyUserAccess(
                user_id=user.id,
                property_id=property_.id,
                access_scope="property",
                is_primary=True,
            ))
            guest = Guest(property_id=property_.id, full_name=f"Transfer guest {suffix}")
            room_type = RoomType(property_id=property_.id, name=f"Transfer type {suffix}", base_rate=Decimal("100.00"))
            db.add_all([guest, room_type])
            db.flush()
            source = Room(property_id=property_.id, number=f"S-{suffix}", room_type_id=room_type.id, status="available")
            dirty_target = Room(property_id=property_.id, number=f"D-{suffix}", room_type_id=room_type.id, status="dirty")
            occupied_target = Room(property_id=property_.id, number=f"O-{suffix}", room_type_id=room_type.id, status="occupied")
            db.add_all([source, dirty_target, occupied_target])
            db.flush()
            reservation = create_reservation(
                ReservationCreate(
                    guest_id=guest.id,
                    check_in=date.today(),
                    check_out=date.today() + timedelta(days=1),
                    room_ids=[source.id],
                ),
                db,
                user,
            )
            db.commit()
            check_in_reservation(reservation.id, db, user)

            original_room_ids = set(db.scalars(
                select(ReservationRoom.room_id).where(ReservationRoom.reservation_id == reservation.id)
            ).all())
            self.assertEqual(original_room_ids, {source.id})

            for target, label in ((dirty_target, "dirty"), (occupied_target, "occupied")):
                with self.subTest(destination=label):
                    with self.assertRaises(HTTPException) as rejected:
                        transfer_room(
                            reservation.id,
                            RoomTransferRequest(from_room_id=source.id, to_room_id=target.id),
                            db,
                            user,
                        )
                    self.assertEqual(rejected.exception.status_code, 409)
                    current_room_ids = set(db.scalars(
                        select(ReservationRoom.room_id).where(ReservationRoom.reservation_id == reservation.id)
                    ).all())
                    self.assertEqual(current_room_ids, original_room_ids)
                    self.assertEqual(db.get(Room, source.id).status, "occupied")
                    self.assertEqual(db.get(Room, target.id).status, label)

            with self.assertRaises(HTTPException) as same_room:
                transfer_room(
                    reservation.id,
                    RoomTransferRequest(from_room_id=source.id, to_room_id=source.id),
                    db,
                    user,
                )
            self.assertEqual(same_room.exception.status_code, 400)
            self.assertEqual(
                set(db.scalars(select(ReservationRoom.room_id).where(ReservationRoom.reservation_id == reservation.id)).all()),
                original_room_ids,
            )

            available_target = Room(
                property_id=property_.id,
                number=f"A2-{suffix}",
                room_type_id=room_type.id,
                status="available",
            )
            db.add(available_target)
            db.flush()
            moved = transfer_room(
                reservation.id,
                RoomTransferRequest(from_room_id=source.id, to_room_id=available_target.id),
                db,
                user,
            )
            self.assertEqual(moved.id, reservation.id)
            self.assertEqual(
                set(db.scalars(select(ReservationRoom.room_id).where(ReservationRoom.reservation_id == reservation.id)).all()),
                {available_target.id},
            )
            self.assertEqual(db.get(Room, source.id).status, "dirty")
            self.assertEqual(db.get(Room, available_target.id).status, "occupied")
            moved_stay = db.scalar(select(Stay).where(Stay.reservation_id == reservation.id))
            self.assertEqual(moved_stay.room_id, available_target.id)
            db.rollback()

    def test_cross_property_frontdesk_reads_writes_and_references_are_denied(self):
        suffix = uuid4().hex[:10]
        with Session(engine) as db:
            allowed_property = ensure_test_property(db)
            organization = Organization(
                name=f"Release isolation org {suffix}",
                slug=f"release-isolation-org-{suffix}",
            )
            db.add(organization)
            db.flush()
            other_property = Property(
                organization_id=organization.id,
                name=f"Release isolation property {suffix}",
                code=f"RLS-{suffix}",
                slug=f"release-isolation-property-{suffix}",
                timezone="UTC",
                currency="PKR",
            )
            db.add(other_property)
            role = db.scalar(select(Role).where(Role.name == "admin"))
            if role is None:
                role = Role(name="admin")
                db.add(role)
                db.flush()
            user = User(
                username=f"release-isolation-{suffix}",
                password_hash="test",
                role_id=role.id,
            )
            db.add(user)
            db.flush()
            db.add(PropertyUserAccess(
                user_id=user.id,
                property_id=allowed_property.id,
                access_scope="property",
                is_primary=True,
            ))

            allowed_guest = Guest(property_id=allowed_property.id, full_name=f"Allowed {suffix}")
            foreign_guest = Guest(property_id=other_property.id, full_name=f"Foreign {suffix}")
            allowed_type = RoomType(property_id=allowed_property.id, name=f"Allowed type {suffix}", base_rate=Decimal("100.00"))
            foreign_type = RoomType(property_id=other_property.id, name=f"Foreign type {suffix}", base_rate=Decimal("100.00"))
            db.add_all([allowed_guest, foreign_guest, allowed_type, foreign_type])
            db.flush()
            allowed_room = Room(property_id=allowed_property.id, number=f"A-{suffix}", room_type_id=allowed_type.id, status="available")
            foreign_room = Room(property_id=other_property.id, number=f"F-{suffix}", room_type_id=foreign_type.id, status="available")
            db.add_all([allowed_room, foreign_room])
            db.flush()

            allowed_reservation = Reservation(
                property_id=allowed_property.id,
                guest_id=allowed_guest.id,
                check_in=date(2026, 10, 1),
                check_out=date(2026, 10, 3),
                status="checked_in",
            )
            db.add(allowed_reservation)
            db.flush()
            db.add(ReservationRoom(reservation_id=allowed_reservation.id, room_id=allowed_room.id))
            db.add(Stay(
                reservation_id=allowed_reservation.id,
                room_id=allowed_room.id,
                guest_id=allowed_guest.id,
                status="checked_in",
                check_in=date(2026, 10, 1),
                check_out=date(2026, 10, 3),
                agreed_rate=Decimal("100.00"),
            ))
            db.flush()

            foreign_reservation = Reservation(
                property_id=other_property.id,
                guest_id=foreign_guest.id,
                check_in=date(2026, 10, 1),
                check_out=date(2026, 10, 3),
                status="reserved",
            )
            db.add(foreign_reservation)
            db.flush()
            foreign_link = ReservationRoom(reservation_id=foreign_reservation.id, room_id=foreign_room.id)
            foreign_stay = Stay(
                reservation_id=foreign_reservation.id,
                room_id=foreign_room.id,
                guest_id=foreign_guest.id,
                status="reserved",
                check_in=date(2026, 10, 1),
                check_out=date(2026, 10, 3),
                agreed_rate=Decimal("100.00"),
            )
            foreign_folio = Folio(reservation_id=foreign_reservation.id, status="open")
            db.add_all([foreign_link, foreign_stay, foreign_folio])
            db.flush()

            visible_guests = list_guests(None, 20, db, user)
            self.assertIn(allowed_guest.id, {guest.id for guest in visible_guests})
            self.assertNotIn(foreign_guest.id, {guest.id for guest in visible_guests})
            reservation_count_before = db.scalar(select(func.count(Reservation.id)))
            denied_calls = (
                (
                    "foreign guest update",
                    lambda: update_guest(
                        foreign_guest.id,
                        GuestCreate(full_name="Unauthorized edit", phone="03011111111"),
                        db,
                        user,
                    ),
                    404,
                ),
                ("foreign reservation read/check-in", lambda: check_in_reservation(foreign_reservation.id, db, user), 404),
                ("foreign reservation checkout", lambda: check_out_reservation(foreign_reservation.id, db, user), 403),
                ("foreign stay read", lambda: authorized_stay_or_404(db, foreign_stay.id, user.id), 403),
                ("foreign folio read", lambda: get_folio(foreign_folio.id, db, user), 404),
                ("foreign folio payment", lambda: add_payment(foreign_folio.id, PaymentCreate(amount=Decimal("1.00"), method="cash"), None, db, user), 404),
                (
                    "foreign guest reference on reservation create",
                    lambda: create_reservation(
                        ReservationCreate(
                            guest_id=foreign_guest.id,
                            check_in=date(2026, 10, 1),
                            check_out=date(2026, 10, 2),
                            room_ids=[allowed_room.id],
                        ),
                        db,
                        user,
                    ),
                    400,
                ),
                (
                    "foreign room reference on reservation create",
                    lambda: create_reservation(
                        ReservationCreate(
                            guest_id=allowed_guest.id,
                            check_in=date(2026, 10, 1),
                            check_out=date(2026, 10, 2),
                            room_ids=[foreign_room.id],
                        ),
                        db,
                        user,
                    ),
                    400,
                ),
                (
                    "foreign occupant reference on workflow create",
                    lambda: create_reservation_workflow(
                        ReservationWorkflowCreate(
                            guest_id=allowed_guest.id,
                            check_in=date(2026, 10, 1),
                            check_out=date(2026, 10, 2),
                            rooms=[ReservationRoomSetup(room_id=allowed_room.id, occupant_guest_id=foreign_guest.id, agreed_rate=Decimal("100.00"))],
                        ),
                        db,
                        user,
                    ),
                    409,
                ),
                (
                    "foreign reservation update",
                    lambda: update_reservation(foreign_reservation.id, ReservationUpdate(notes="cross-tenant"), db, user),
                    403,
                ),
                (
                    "foreign destination room transfer",
                    lambda: transfer_room(
                        allowed_reservation.id,
                        RoomTransferRequest(from_room_id=allowed_room.id, to_room_id=foreign_room.id),
                        db,
                        user,
                    ),
                    404,
                ),
            )
            for label, call, expected_status in denied_calls:
                with self.subTest(action=label):
                    with self.assertRaises(HTTPException) as denied:
                        call()
                    self.assertEqual(denied.exception.status_code, expected_status)

            db.flush()
            self.assertEqual(
                db.scalar(select(func.count(Reservation.id))),
                reservation_count_before,
                "denied front-desk actions must not create reservations",
            )
            self.assertEqual(foreign_reservation.status, "reserved")
            self.assertEqual(foreign_room.status, "available")
            self.assertEqual(
                db.scalar(select(Folio.id).where(Folio.id == foreign_folio.id)),
                foreign_folio.id,
            )
            db.rollback()


    def test_payment_over_limit_retry_parameter_binding_and_no_partial_writes(self):
        suffix = uuid4().hex[:10]
        with Session(engine) as db:
            property_ = ensure_test_property(db)
            if db.scalar(
                select(BusinessDateState.id).where(BusinessDateState.property_id == property_.id)
            ) is None:
                db.add(BusinessDateState(property_id=property_.id, current_business_date=date.today()))
                db.flush()
            role = db.scalar(select(Role).where(Role.name == "admin"))
            if role is None:
                role = Role(name="admin")
                db.add(role)
                db.flush()
            user = User(username=f"payment-guard-{suffix}", password_hash="test", role_id=role.id)
            db.add(user)
            db.flush()
            db.add(PropertyUserAccess(
                user_id=user.id,
                property_id=property_.id,
                access_scope="property",
                is_primary=True,
            ))
            guest = Guest(property_id=property_.id, full_name=f"Payment guest {suffix}")
            room_type = RoomType(
                property_id=property_.id,
                name=f"Payment type {suffix}",
                base_rate=Decimal("100.00"),
            )
            db.add_all([guest, room_type])
            db.flush()
            room = Room(
                property_id=property_.id,
                number=f"P-{suffix}",
                room_type_id=room_type.id,
                status="available",
            )
            db.add(room)
            db.flush()
            reservation = create_reservation(
                ReservationCreate(
                    guest_id=guest.id,
                    check_in=date.today(),
                    check_out=date.today() + timedelta(days=1),
                    room_ids=[room.id],
                ),
                db,
                user,
            )
            folio_id = reservation.folio_id
            add_folio_item(
                folio_id,
                FolioItemCreate(
                    description="Synthetic payment guard charge",
                    category="other",
                    quantity=Decimal("1.00"),
                    unit_price=Decimal("80.00"),
                    discount=Decimal("0.00"),
                ),
                db,
                user,
            )

            first_payload = PaymentCreate(
                amount=Decimal("50.00"),
                method="cash",
                reference=f"PAY-{suffix}",
            )
            first = add_payment(folio_id, first_payload, f"payment-{suffix}", db, user)
            replay = add_payment(folio_id, first_payload, f"payment-{suffix}", db, user)
            self.assertEqual(first.id, replay.id)

            with self.assertRaises(HTTPException) as changed_replay:
                add_payment(
                    folio_id,
                    PaymentCreate(
                        amount=Decimal("49.00"),
                        method="cash",
                        reference=f"PAY-{suffix}",
                    ),
                    f"payment-{suffix}",
                    db,
                    user,
                )
            self.assertEqual(changed_replay.exception.status_code, 409)

            with self.assertRaises(HTTPException) as overpayment:
                add_payment(
                    folio_id,
                    PaymentCreate(amount=Decimal("30.01"), method="card"),
                    f"overpay-{suffix}",
                    db,
                    user,
                )
            self.assertEqual(overpayment.exception.status_code, 400)

            with self.assertRaises(HTTPException) as blank_key:
                add_payment(
                    folio_id,
                    PaymentCreate(amount=Decimal("1.00"), method="cash"),
                    "   ",
                    db,
                    user,
                )
            self.assertEqual(blank_key.exception.status_code, 400)

            self.assertEqual(
                db.scalar(select(func.count(Payment.id)).where(Payment.folio_id == folio_id)),
                1,
                "rejected retries and overpayments must not create payment rows",
            )
            self.assertEqual(
                db.scalar(
                    select(func.count(FinancialTransaction.id)).where(
                        FinancialTransaction.folio_id == folio_id,
                        FinancialTransaction.transaction_type == "folio_payment",
                    )
                ),
                1,
                "rejected requests must not create ledger payment transactions",
            )
            summary = get_folio(folio_id, db, user)
            self.assertEqual(Decimal(summary.balance), Decimal("30.00"))

            final_payload = PaymentCreate(amount=Decimal("30.00"), method="bank_transfer")
            final_payment = add_payment(folio_id, final_payload, f"final-{suffix}", db, user)
            self.assertIsNotNone(final_payment.id)
            # A delayed retry remains replayable even after the folio reaches zero.
            delayed_replay = add_payment(folio_id, first_payload, f"payment-{suffix}", db, user)
            self.assertEqual(delayed_replay.id, first.id)
            final_summary = get_folio(folio_id, db, user)
            self.assertEqual(Decimal(final_summary.balance), Decimal("0.00"))
            self.assertEqual(
                db.scalar(select(func.count(Payment.id)).where(Payment.folio_id == folio_id)),
                2,
            )
            db.rollback()


    def test_deposit_receive_refund_and_apply_preserve_balances_and_ledger(self):
        suffix = uuid4().hex[:10]
        with Session(engine) as db:
            property_ = ensure_test_property(db)
            if db.scalar(select(BusinessDateState.id).where(BusinessDateState.property_id == property_.id)) is None:
                db.add(BusinessDateState(property_id=property_.id, current_business_date=date.today()))
                db.flush()
            role = db.scalar(select(Role).where(Role.name == "admin"))
            if role is None:
                role = Role(name="admin")
                db.add(role)
                db.flush()
            user = User(username=f"deposit-flow-{suffix}", password_hash="test", role_id=role.id)
            db.add(user)
            db.flush()
            db.add(PropertyUserAccess(
                user_id=user.id,
                property_id=property_.id,
                access_scope="property",
                is_primary=True,
            ))
            guest = Guest(property_id=property_.id, full_name=f"Deposit guest {suffix}")
            room_type = RoomType(property_id=property_.id, name=f"Deposit type {suffix}", base_rate=Decimal("100.00"))
            db.add_all([guest, room_type])
            db.flush()
            room = Room(property_id=property_.id, number=f"DEP-{suffix}", room_type_id=room_type.id, status="reserved")
            db.add(room)
            db.flush()
            reservation = Reservation(
                property_id=property_.id,
                guest_id=guest.id,
                check_in=date.today(),
                check_out=date.today() + timedelta(days=1),
                status="reserved",
            )
            db.add(reservation)
            db.flush()
            folio = Folio(reservation_id=reservation.id, status="open")
            stay = Stay(
                reservation_id=reservation.id,
                room_id=room.id,
                guest_id=guest.id,
                status="reserved",
                check_in=reservation.check_in,
                check_out=reservation.check_out,
                agreed_rate=Decimal("100.00"),
            )
            db.add_all([folio, stay])
            db.flush()
            db.add(ReservationRoom(reservation_id=reservation.id, room_id=room.id))
            db.commit()

            received = receive_deposit(
                stay.id,
                DepositRequest(amount=Decimal("80.00"), payment_method="cash", reference=f"DEP-{suffix}"),
                db,
                user,
            )
            self.assertEqual(Decimal(received["balance"]), Decimal("80.00"))
            received_rows = db.scalars(
                select(DepositTransaction).where(DepositTransaction.stay_id == stay.id)
            ).all()
            self.assertEqual(len(received_rows), 1)
            self.assertEqual(received_rows[0].transaction_type, "received")

            with self.assertRaises(HTTPException) as excessive_refund:
                refund_deposit(
                    stay.id,
                    DepositRequest(amount=Decimal("80.01"), payment_method="cash"),
                    db,
                    user,
                )
            self.assertEqual(excessive_refund.exception.status_code, 409)
            self.assertEqual(
                db.scalar(select(func.count(DepositTransaction.id)).where(DepositTransaction.stay_id == stay.id)),
                1,
                "rejected refund must not create a deposit transaction",
            )

            refunded = refund_deposit(
                stay.id,
                DepositRequest(amount=Decimal("20.00"), payment_method="cash", reference=f"REF-{suffix}"),
                db,
                user,
            )
            self.assertEqual(Decimal(refunded["balance"]), Decimal("60.00"))

            applied = apply_deposit(
                stay.id,
                DepositApply(amount=Decimal("60.00"), notes="Apply remaining advance"),
                db,
                user,
            )
            self.assertEqual(Decimal(applied["balance"]), Decimal("0.00"))
            self.assertEqual(applied["folio_id"], folio.id)
            self.assertEqual(
                db.scalar(select(func.count(Payment.id)).where(Payment.folio_id == folio.id)),
                1,
            )
            payment = db.scalar(select(Payment).where(Payment.folio_id == folio.id))
            self.assertEqual(Decimal(payment.amount), Decimal("60.00"))
            self.assertEqual(payment.method, "deposit")

            transactions = db.scalars(
                select(FinancialTransaction).where(FinancialTransaction.reservation_id == reservation.id)
            ).all()
            self.assertEqual(
                {tx.transaction_type for tx in transactions},
                {"deposit_received", "deposit_refund", "deposit_applied"},
            )
            for tx in transactions:
                entries = db.scalars(select(LedgerEntry).where(LedgerEntry.transaction_id == tx.id)).all()
                debits = sum((Decimal(entry.amount) for entry in entries if entry.direction == "debit"), Decimal("0.00"))
                credits = sum((Decimal(entry.amount) for entry in entries if entry.direction == "credit"), Decimal("0.00"))
                self.assertEqual(debits, credits, f"ledger transaction {tx.id} must balance")
            self.assertEqual(
                db.scalar(select(func.count(DepositTransaction.id)).where(DepositTransaction.stay_id == stay.id)),
                3,
            )
            db.rollback()

    def test_deposit_application_rejects_amount_above_balance_without_payment_or_ledger_rows(self):
        suffix = uuid4().hex[:10]
        with Session(engine) as db:
            property_ = ensure_test_property(db)
            if db.scalar(select(BusinessDateState.id).where(BusinessDateState.property_id == property_.id)) is None:
                db.add(BusinessDateState(property_id=property_.id, current_business_date=date.today()))
                db.flush()
            role = db.scalar(select(Role).where(Role.name == "admin"))
            if role is None:
                role = Role(name="admin")
                db.add(role)
                db.flush()
            user = User(username=f"deposit-guard-{suffix}", password_hash="test", role_id=role.id)
            db.add(user)
            db.flush()
            db.add(PropertyUserAccess(user_id=user.id, property_id=property_.id, access_scope="property", is_primary=True))
            guest = Guest(property_id=property_.id, full_name=f"Deposit guard guest {suffix}")
            room_type = RoomType(property_id=property_.id, name=f"Deposit guard type {suffix}", base_rate=Decimal("100.00"))
            db.add_all([guest, room_type])
            db.flush()
            room = Room(property_id=property_.id, number=f"DGA-{suffix}", room_type_id=room_type.id, status="reserved")
            reservation = Reservation(property_id=property_.id, guest_id=guest.id, check_in=date.today(), check_out=date.today() + timedelta(days=1), status="reserved")
            db.add_all([room, reservation])
            db.flush()
            folio = Folio(reservation_id=reservation.id, status="open")
            stay = Stay(reservation_id=reservation.id, room_id=room.id, guest_id=guest.id, status="reserved", check_in=reservation.check_in, check_out=reservation.check_out, agreed_rate=Decimal("100.00"))
            db.add_all([folio, stay])
            db.flush()
            db.commit()

            receive_deposit(stay.id, DepositRequest(amount=Decimal("25.00"), payment_method="bank_transfer"), db, user)
            payment_count = db.scalar(select(func.count(Payment.id)).where(Payment.folio_id == folio.id))
            ledger_count = db.scalar(select(func.count(FinancialTransaction.id)).where(FinancialTransaction.reservation_id == reservation.id))
            with self.assertRaises(HTTPException) as excessive_apply:
                apply_deposit(stay.id, DepositApply(amount=Decimal("25.01")), db, user)
            self.assertEqual(excessive_apply.exception.status_code, 409)
            self.assertEqual(db.scalar(select(func.count(Payment.id)).where(Payment.folio_id == folio.id)), payment_count)
            self.assertEqual(db.scalar(select(func.count(FinancialTransaction.id)).where(FinancialTransaction.reservation_id == reservation.id)), ledger_count)
            self.assertEqual(Decimal(db.scalar(select(DepositTransaction.amount).where(DepositTransaction.stay_id == stay.id))), Decimal("25.00"))
            db.rollback()


if __name__ == "__main__":
    unittest.main()
