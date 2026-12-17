# Front-desk reservation terminal-state integrity

## Invariants

- A reservation cancellation or no-show transition is serialized by locking the reservation row first.
- Assigned room rows are then locked in ascending room-ID order and refreshed before room state is changed.
- A room is released only when its current operational status is `reserved`; dirty, occupied, and out-of-order states are preserved.
- A reservation cannot be cancelled or marked no-show while any linked stay has an unapplied guest-deposit liability.
- Linked stay rows are locked in ascending stay-ID order before deposit balances are checked. Deposit receipt and refund use the same reservation-then-stay lock order, preventing a receipt from racing past the terminal-state guard.
- A failed guard must leave reservation status and room state unchanged.

## Validation scope

The focused regression module is `apps/api/tests/test_reservation_terminal_integrity.py`. It covers cleared and outstanding balances, aggregation across multiple stays, reservation cancellation and no-show behavior, invalid lifecycle transitions, room-state preservation, and the reservation-first deposit mutation lock.

The existing PostgreSQL integration suite remains responsible for database-backed lifecycle and concurrency validation. SQLite unit tests validate deterministic endpoint behavior but are not evidence of PostgreSQL row-lock semantics.

## Operational boundary

All tests use synthetic data. This change does not authorize production data access, deployment, schema migration, or a live cancellation/refund operation.
