# Front-desk journey acceptance coverage

## Purpose

Exercise the first-client front-desk workflow as one connected journey in a disposable PostgreSQL test database:

1. Create a synthetic reservation and check the guest in.
2. Transfer the checked-in stay from its original room to an available room.
3. Keep the reservation-room link, operational stay room, and original folio identity aligned.
4. Post a folio charge and payment, then complete checkout.
5. Confirm checkout marks the final assigned room dirty and housekeeping returns it to available only after the task is started and completed.

## Negative-path coverage

The PostgreSQL acceptance module also verifies that:

- A transfer before check-in, from an unassigned source, to a dirty or out-of-order destination, or from a room to itself is rejected.
- Failed transfers leave room links, room states, and transfer audit records unchanged.
- Repeated check-in and checkout attempts are rejected.
- An unsettled folio prevents checkout without leaving partial financial writes or changing the occupied room.
- Housekeeping cannot be started twice, completed before it starts, or completed twice.
- A housekeeping task cannot be created for an occupied room.
- Completing housekeeping does not reopen a closed folio or change the checked-out reservation.

## Validation boundary

The tests use synthetic records and run only when the API test environment is PostgreSQL. They are automated regression coverage, not evidence of a manual hotel acceptance session or live operational readiness. The suite does not access production data, deploy services, or run live migrations. Manual front-desk acceptance remains a separate checklist item tracked in issue #31.
