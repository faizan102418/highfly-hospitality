import unittest
from datetime import date, datetime, timedelta
from decimal import Decimal

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from tenant_test_support import ensure_test_property, ensure_test_property_access
from app.db import Base
import app.financial_models  # noqa: F401
import app.models  # noqa: F401
import app.pms_core  # noqa: F401
from app.models import BusinessDateState, FinancialTransaction, LedgerEntry, Role, User
from app.tenancy import Organization, Property
from app.reports import _financial_period_summary, dashboard_trend


class HistoricalBusinessDateReportTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:")
        Base.metadata.create_all(self.engine)

    def tearDown(self):
        self.engine.dispose()

    def test_closed_day_remains_reproducible_after_rollover(self):
        closed_day = date(2026, 9, 10)
        next_day = date(2026, 9, 11)
        with Session(self.engine) as db:
            property_ = ensure_test_property(db)
            charge = FinancialTransaction(
                property_id=property_.id,
                transaction_no="TX-20260910-TEST1",
                business_date=closed_day,
                transaction_type="folio_charge",
                status="posted",
                description="historical room charge",
            )
            payment = FinancialTransaction(
                property_id=property_.id,
                transaction_no="TX-20260910-TEST2",
                business_date=closed_day,
                transaction_type="folio_payment",
                status="posted",
                description="historical payment",
            )
            db.add_all([charge, payment]); db.flush()
            db.add_all([
                LedgerEntry(transaction_id=charge.id, account="Guest Receivables", direction="debit", amount=Decimal("31231.50")),
                LedgerEntry(transaction_id=charge.id, account="Revenue - room", direction="credit", amount=Decimal("25000.00")),
                LedgerEntry(transaction_id=charge.id, account="Revenue - food", direction="credit", amount=Decimal("5665.00")),
                LedgerEntry(transaction_id=charge.id, account="Revenue - service_charge", direction="credit", amount=Decimal("566.50")),
                LedgerEntry(transaction_id=payment.id, account="Cash", direction="debit", amount=Decimal("31231.50"), payment_method="cash"),
                LedgerEntry(transaction_id=payment.id, account="Guest Receivables", direction="credit", amount=Decimal("31231.50"), payment_method="cash"),
            ])
            db.commit()

            # The current operational day is now 2026-09-11, but the report for
            # 2026-09-10 must still read the immutable financial business date.
            result = _financial_period_summary(db, closed_day, next_day, property_.id)
            self.assertEqual(result["net"], Decimal("31231.50"))
            self.assertEqual(result["payments_received"], Decimal("31231.50"))
            self.assertEqual(result["payments_net"], Decimal("31231.50"))
            self.assertEqual(result["outstanding_balance"], Decimal("0.00"))
            self.assertEqual(result["financial_source"], "financial_transactions.business_date + ledger_entries")

    def test_next_business_day_does_not_steal_prior_day_activity(self):
        closed_day = date(2026, 9, 10)
        next_day = date(2026, 9, 11)
        with Session(self.engine) as db:
            property_ = ensure_test_property(db)
            tx = FinancialTransaction(
                property_id=property_.id,
                transaction_no="TX-20260910-TEST3",
                business_date=closed_day,
                transaction_type="folio_charge",
                status="posted",
                description="prior day",
                created_at=datetime(2026, 9, 11, 0, 5),
            )
            db.add(tx); db.flush()
            db.add_all([
                LedgerEntry(transaction_id=tx.id, account="Guest Receivables", direction="debit", amount=Decimal("100.00")),
                LedgerEntry(transaction_id=tx.id, account="Revenue - room", direction="credit", amount=Decimal("100.00")),
            ])
            db.commit()
            result = _financial_period_summary(db, closed_day, next_day, property_.id)
            self.assertEqual(result["net"], Decimal("100.00"))

    def test_financial_summary_isolated_between_properties(self):
        business_day = date(2026, 9, 10)
        next_day = date(2026, 9, 11)
        with Session(self.engine) as db:
            property_a = ensure_test_property(db)
            organization = db.scalar(
                select(Organization).where(Organization.slug == "ci-test-org")
            )
            property_b = Property(
                organization_id=organization.id,
                name="Other report property",
                code="OTHER-REPORT",
                slug="other-report-property",
                timezone="UTC",
                currency="PKR",
            )
            db.add(property_b)
            db.flush()

            for property_, suffix, amount in (
                (property_a, "A", Decimal("100.00")),
                (property_b, "B", Decimal("900.00")),
            ):
                tx = FinancialTransaction(
                    property_id=property_.id,
                    transaction_no=f"TX-REPORT-{suffix}",
                    business_date=business_day,
                    transaction_type="folio_payment",
                    status="posted",
                    description=f"payment {suffix}",
                )
                db.add(tx)
                db.flush()
                db.add_all([
                    LedgerEntry(transaction_id=tx.id, account="Cash", direction="debit", amount=amount, payment_method="cash"),
                    LedgerEntry(transaction_id=tx.id, account="Guest Receivables", direction="credit", amount=amount, payment_method="cash"),
                    LedgerEntry(transaction_id=tx.id, account="Revenue - room", direction="credit", amount=amount),
                ])
            db.commit()

            result = _financial_period_summary(db, business_day, next_day, property_a.id)
            self.assertEqual(result["net"], Decimal("100.00"))
            self.assertEqual(result["payments_received"], Decimal("100.00"))
            self.assertEqual(result["payments_net"], Decimal("100.00"))
            self.assertEqual(result["outstanding_balance"], Decimal("0.00"))
            self.assertEqual(result["revenue_accounts"], [{"account": "Revenue - room", "amount": 100.0}])

    def test_dashboard_trend_has_30_scoped_business_dates_and_refreshes_postings(self):
        current = date(2026, 9, 11)
        with Session(self.engine) as db:
            property_ = ensure_test_property(db)
            other = Property(organization_id=property_.organization_id, name="Other hotel",
                             slug="other-trend", code="OTHER-TREND", timezone="UTC", currency="PKR")
            role = Role(name="admin")
            db.add_all([other, role])
            db.flush()
            user = User(username="trend-admin", password_hash="unused", role_id=role.id)
            db.add(user)
            db.flush()
            ensure_test_property_access(db, user.id, property_.id)
            db.add(BusinessDateState(
                property_id=property_.id, current_business_date=current,
                last_closed_business_date=current - timedelta(days=1),
            ))

            def add_entry(number, posting_date, property_id, amount, currency="PKR"):
                tx = FinancialTransaction(
                    property_id=property_id, transaction_no=number, business_date=posting_date,
                    transaction_type="folio_charge", status="posted", description="trend fixture",
                )
                db.add(tx)
                db.flush()
                db.add(LedgerEntry(transaction_id=tx.id, account="Revenue - room",
                                   direction="credit", amount=Decimal(amount), currency=currency))
                db.flush()

            add_entry("START", current - timedelta(days=29), property_.id, "20.00")
            add_entry("OUTSIDE", current - timedelta(days=30), property_.id, "300.00")
            add_entry("OTHER", current, other.id, "900.00")
            rows = dashboard_trend(db, user)
            self.assertEqual(len(rows), 30)
            self.assertEqual(rows[0], {"date": current - timedelta(days=29), "revenues": {"PKR": 20.0}, "closed": True})
            self.assertEqual(rows[-1], {"date": current, "revenues": {}, "closed": False})

            add_entry("LIVE-PKR", current, property_.id, "125.25")
            add_entry("LIVE-USD", current, property_.id, "10.00", "USD")
            self.assertEqual(dashboard_trend(db, user)[-1]["revenues"], {"PKR": 125.25, "USD": 10.0})


if __name__ == "__main__":
    unittest.main()
