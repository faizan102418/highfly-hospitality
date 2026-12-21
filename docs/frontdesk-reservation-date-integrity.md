# Front-desk reservation date integrity

## Invariants

- Reservation, operational stay, and rate-period dates must remain aligned when a reservation is amended or an in-house stay is extended.
- A stay's required deposit is recalculated from its current net agreed nightly rate and the amended number of nights.
- Cash already received is not rewritten by a date amendment; any resulting excess deposit remains a guest liability and must follow the normal refund or transfer workflow.
- When a rate schedule has a period beginning at the previous stay arrival, its first boundary follows the amended arrival. When its final period ends at the previous departure, its final boundary follows the amended departure.
- Interior rate boundaries are preserved. A proposed amendment is rejected if it would make a rate period empty, invalid, outside the stay window, or overlapping another period.
- Reservation and stay rows are locked in deterministic order before schedule mutation.
- In-house departures are validated against the property's business date, not the server's wall-clock date.

## Validation boundaries

The API tests use synthetic SQLite records for deterministic schedule and financial assertions. The normal CI pipeline also exercises the API suite and PostgreSQL smoke/concurrency checks. These checks do not replace the manual front-desk acceptance workflow or an approved production recovery drill.

No live reservation, guest, folio, or payment data is used by these tests. No deployment or live migration is part of this change.
