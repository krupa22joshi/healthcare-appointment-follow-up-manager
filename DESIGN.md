# System design write-up

## Double-booking prevention

Availability is stored, not computed. Every bookable time is a row in `slots` with a unique
constraint on `(doctor_id, start_at)`, and `appointments.slot_id` is unique. Computing
availability at read time would leave application logic as the only defence; storing it puts
the guarantee in the database, where it holds however many server processes are running.

Three layers work together.

**The constraints are the guarantee.** Even if every line of Python were wrong, a second
appointment for the same slot cannot be committed. `IntegrityError` is caught in
`confirm_booking` and returned as HTTP 409.

**Compare-and-swap is the fast path.** Claiming a slot is one `UPDATE` whose `WHERE` clause
carries the precondition: update this row *only if* it is available or its hold has expired.
The database applies that atomically and reports how many rows changed. `rowcount == 1` means
this request won; `0` means another did. There is no read-then-write window for a second
request to slip through, and no explicit lock is needed.

**A row lock covers the multi-step path.** Confirmation writes an appointment, updates the
slot and stores the symptom form, so it opens a transaction and takes
`SELECT ... FOR UPDATE` on the slot; concurrent confirmations queue instead of interleaving.
On PostgreSQL that is a genuine row lock, on SQLite the write transaction serialises.

`tests/test_concurrency.py` fires twenty threads, each with its own session, at one slot.
Exactly one booking survives; the other nineteen receive 409.

## Slot hold mechanism

A symptom form must be completed before confirmation, leaving a gap of a minute or two
between choosing a time and committing to it. Losing the slot at the end of that form is the
worst possible moment to fail, so selecting a time places a ten-minute reservation.

The hold is state on the slot row - `status = held`, `held_by_patient_id`, `held_until` - not
an in-memory lock, so it survives a restart, works across several server processes and is
visible for support. The clause that grants a hold treats an expired hold as available, so a
stale reservation never blocks anyone even before the sweeper notices it. A job releases
abandoned holds every minute, the browser releases one if the patient closes the tab, and
held slots are filtered out of availability listings - a courtesy, not the safety mechanism.

## Doctor leave conflict handling

Marking leave is ordered so that no booking can slip through the middle of it. The
`leave_days` row is written and committed first, which closes the door. Then every confirmed
appointment on that date is cancelled through the normal cancellation path, so patients and
the doctor are emailed and any calendar events are removed - reusing that path means leave
cancellations can never diverge from ordinary ones. Patients get a different message that
explains the doctor is unavailable and invites them to rebook. Finally every remaining slot
that day, including the ones just released, is set to `blocked` in a single `UPDATE`, so
nothing can be booked into the gap.

Removing leave reverses it: blocked future slots return to `available`, and slot generation
skips leave dates so a later top-up will not recreate them. Editing working hours applies the
same principle - only free future slots are rebuilt, never booked or held ones, because a
patient's appointment must not vanish when an admin changes a schedule.

## Notification failure handling

No email is sent from inside a request. Every message is written to a `notifications` outbox
row in the same transaction as the change that caused it, so the two cannot disagree: a
confirmed booking always has its email queued, a rolled-back one never sends. Requests also
stay fast, never waiting on a mail server.

A worker drains the outbox every thirty seconds. A failure records the error, increments
`attempts` and schedules the next try with exponential backoff - 1, 2, 4, 8, 16 minutes,
capped at 30. After five attempts the message is marked `dead` and surfaced in red on the
admin outbox, where the whole table is visible with per-message status and error text. A
provider outage of a few minutes costs nothing; a longer one is visible rather than silent.

The same discipline covers the other external dependencies. Summary generation runs *after*
the booking commits, so a slow or failing model can never delay or roll back an appointment -
the worst case is a fallback summary, recorded as such. Calendar writes return a value rather
than raising, so an appointment stays valid when Google is unreachable and the response
reports `calendar_synced: false`. Medication reminders are materialised one row per dose,
unique on `(prescription_id, due_at)`, making the reminder job idempotent: it can run twice,
or restart mid-batch, without messaging a patient about the same dose twice.
