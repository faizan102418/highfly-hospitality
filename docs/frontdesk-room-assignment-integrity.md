# Front-desk reservation room-assignment integrity

## Source-of-truth relationship

A reservation's room allocation is represented by `reservation_rooms`, while each operational stay also carries its own `room_id`. A room change must keep these records aligned; changing only the reservation-room links can leave check-in, folio, occupancy, and housekeeping workflows pointing at the previous room.

## Mutation rules

- The reservation row is locked before the room-allocation mutation.
- Old and requested room rows are locked in ascending ID order and refreshed before validation.
- Linked stay rows are locked in ascending stay ID order and refreshed before any stay-to-room changes.
- Existing stay rows must map one-to-one to the reservation's current room links before a room change is accepted.
- A one-stay reservation can use the existing `room_ids` request without additional mapping.
- Multi-stay room changes must provide `stay_room_assignments`, containing each existing stay ID exactly once and mapping to every requested room ID exactly once.
- Multi-stay requests that only reorder the same room set do not change stay mappings.
- Legacy reservations without stay rows can still update reservation-room links. Supplying stay mappings when no stay rows exist is rejected.
- A room is released only if its current state is `reserved`; dirty, occupied, maintenance, and out-of-order states are not reset by the reservation edit.
- A newly assigned room is marked reserved only when the reservation covers the current business date and the room is currently available.

## Failure behavior

Invalid, incomplete, duplicate, or inconsistent mappings are rejected before reservation-room links, stay room IDs, or room statuses are changed. The audit event records each stay's previous and new room IDs.

## Validation boundary

The focused tests in `apps/api/tests/test_reservation_room_assignment_consistency.py` use synthetic records. SQLite validates endpoint mapping and state transitions; PostgreSQL CI remains necessary to validate production-dialect row-lock behavior. This change does not perform deployment, schema migration, or live hotel operations.
