"""Focused regression tests for reservation terminal-state financial guards."""

import unittest
from decimal import Decimal
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from app.reservation_workflows import ensure_no_outstanding_reservation_deposits


class ReservationTerminalDepositGuardTests(unittest.TestCase):
    def make_db(self, stay_ids):
        db = MagicMock()
        db.scalars.return_value.all.return_value = stay_ids
        return db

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


if __name__ == "__main__":
    unittest.main()
