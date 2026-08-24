# Code walkthrough

A guided tour of the codebase, in the order that makes it easiest to understand. If you read
the five files in **The five files that matter** you will understand ninety per cent of the
system.

---

## The shape of the thing

```
Browser (Jinja2 page + a little JavaScript)
        |  fetch(), session cookie
        v
Routers          app/routers/*   - HTTP concerns only: parse, authorise, translate errors
        |
        v
Services         app/services/*  - all the business rules live here
        |
        v
Models           app/models.py   - tables and constraints
        |
        v
PostgreSQL / SQLite

Background jobs  app/jobs/scheduler.py  - reach into the same services on a timer
```

The rule the code follows: **routers never contain business logic, services never know about
HTTP.** A router's job is to check who you are, call a service, and convert an exception into
a status code. That is why `booking.py` raises `SlotUnavailable` rather than
`HTTPException` - the same function is called by the web request *and* by the leave handler
*and* by the tests.

---

## The five files that matter

### 1. `app/models.py` - the shape of the data

Read this first; everything else follows from it. Two lines carry most of the design weight:

```python
class Slot(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("doctor_id", "start_at", name="uq_slot_doctor_start"),)
```

```python
class MedicationReminder(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("prescription_id", "due_at", name="uq_reminder_dose"),)
```

The first makes double-booking impossible. The second makes the reminder job safe to run
twice. Both push a correctness property down into the database rather than trusting code to
remember it.

Note also that slots are **rows**, not a calculation. This is the single most important
modelling decision in the project - see the design write-up.

### 2. `app/services/booking.py` - the engine

The file has a long comment at the top explaining the three layers of defence. The parts to
be able to point at in a review:

**`hold_slot`** - one `UPDATE` with the precondition in the `WHERE` clause:

```python
update(Slot)
  .where(Slot.id == slot_id)
  .where(Slot.start_at > current)
  .where(or_(
      Slot.status == SlotStatus.AVAILABLE,
      and_(Slot.status == SlotStatus.HELD, Slot.held_until < current),   # expired hold
      and_(Slot.status == SlotStatus.HELD, Slot.held_by_patient_id == patient_id),
  ))
  .values(status=SlotStatus.HELD, held_by_patient_id=patient_id, held_until=held_until)
```

then `if result.rowcount != 1: raise SlotUnavailable`. This is a compare-and-swap. The check
and the write are one indivisible statement, so two simultaneous requests cannot both see
"available".

**`_claim_slot_for_booking`** - `select(Slot).where(...).with_for_update()`. Confirmation
touches several rows, so it takes a lock and lets rivals queue behind it.

**`confirm_booking`** - read the step comments. The ordering is deliberate:

1. lock, validate, write the appointment, mark the slot booked, **commit**
2. generate the pre-visit summary and save it
3. queue the emails
4. write the calendar events

Step 1 is the only part that has to be perfect. Steps 2-4 are allowed to degrade. That is why
they come after the commit.

**`apply_doctor_leave`** - write the leave row first (closes the door), then cancel affected
appointments through the ordinary `cancel_appointment` path (so notifications and calendar
cleanup are identical to any other cancellation), then block whatever is left on that day.

### 3. `app/services/llm.py` - generation you can trust

Three ideas:

- **The prompts are module constants.** They are versioned with the code and reviewable in a
  diff, not buried in a function call.
- **The output is untrusted until validated.** `_validate_pre_visit` insists on a urgency
  value from the allowed set, a non-empty chief complaint and exactly three questions.
  Anything else raises, which triggers a retry and then the fallback.
- **The fallback is deterministic.** `_fallback_pre_visit` scores urgency from a red-flag
  keyword list; `_fallback_post_visit` builds the medication schedule directly from the
  prescription rows, which are structured data and need no interpretation.

Every result carries `generated_by`, so the interface can tell the doctor when a briefing
came from the fallback.

### 4. `app/services/notifications.py` - the outbox

`queue_email` adds a row and deliberately **does not commit**. The caller commits, which is
what makes the email part of the same transaction as the booking. That single design choice
is what the phrase "transactional outbox" means, and it is why a confirmed booking can never
be missing its confirmation email.

`backoff_delay` gives 1, 2, 4, 8, 16 minutes, capped at 30.

### 5. `app/jobs/scheduler.py` - the five sweeps

Every job takes its work from the database and records what it did:

- `process_outbox` writes `status`, `attempts`, `next_attempt_at`
- `send_appointment_reminders` sets `reminder_sent = True`
- `send_medication_reminders` sets `queued = True`

That is what makes them idempotent. If the process dies halfway through, the next run picks
up exactly where it left off, and nothing is sent twice.

---

## The supporting cast

| File | What it does | Worth knowing |
| --- | --- | --- |
| `app/clock.py` | `now()` | One clock for the whole system. Every stored datetime is naive clinic-local time, so slot generation, hold expiry and reminders can never disagree about what time it is |
| `app/config.py` | Settings from environment | `llm_enabled` and `calendar_enabled` are properties, so the code asks "is this configured?" instead of checking for empty strings everywhere |
| `app/database.py` | Engine and sessions | `get_session` is the request dependency, `session_scope` is for background jobs which have no request |
| `app/security.py` | Auth primitives | `_extract_token` accepts a Bearer header *or* a cookie, so the API and the browser portals share one identity path. `require_role(...)` is a dependency factory |
| `app/schemas.py` | API contract | Separate from the tables, so a password hash can never leak into a response and the API can evolve independently of storage |
| `app/services/slots.py` | Slot generation | Idempotent - it only creates slots that do not already exist. `drop_unbooked_future_slots` never touches booked or held rows |
| `app/services/visits.py` | Post-visit flow | Persists the clinical record first, generates the summary second, schedules reminders third |
| `app/services/calendar_service.py` | Google Calendar | Every public function returns a value instead of raising, so calendar problems cannot break booking |
| `app/routers/*.py` | HTTP layer | Thin by design |
| `app/templates/*.html` | The three portals | Plain HTML plus small vanilla-JS functions that call the documented API |

---

## Tracing one request end to end

**"Patient books 10:00 with Dr Rao"**

1. `POST /api/appointments/hold` -> `routers/appointments.py::hold_slot`
   -> `require_role(Role.PATIENT)` establishes identity from the cookie
   -> `services/booking.py::hold_slot` runs the compare-and-swap
   -> 200 with `expires_in_seconds`, or 409 if someone else got there first.
2. The browser opens the symptom form and starts a countdown from that value.
3. `POST /api/appointments` -> `routers/appointments.py::book_appointment`
   -> `services/booking.py::confirm_booking`
   - `_claim_slot_for_booking` takes `SELECT ... FOR UPDATE`
   - writes `appointments`, sets the slot to `booked`, **commits**
   - writes `symptom_reports` with the raw answers
   - calls `llm.generate_pre_visit_summary`, stores urgency, complaint, questions
   - `notifications.queue_email` twice (patient and doctor), commits
   - `calendar_service.create_event` twice, best effort
4. Response: appointment, pre-visit summary, `calendar_synced`.
5. Within thirty seconds `jobs/scheduler.py::process_outbox` delivers both emails and marks
   the rows `sent`. You can watch this happen on the admin portal's outbox table.

**"Admin marks Dr Rao on leave for Tuesday"**

1. `POST /api/admin/doctors/3/leave` -> `routers/admin.py::add_leave`
   -> `services/booking.py::apply_doctor_leave`
2. Writes and commits the `leave_days` row.
3. Finds confirmed appointments that day and passes each to `cancel_appointment` with
   `leave_related=True`, which releases the slot, queues a leave-specific email to the
   patient and a normal one to the doctor, and deletes both calendar events.
4. One `UPDATE` blocks every remaining slot that day.
5. Response reports how many appointments were cancelled, who was emailed, and how many slots
   were blocked - which is what the admin portal shows in its confirmation message.

---

## How to run the interesting bits

```bash
# prove the concurrency handling
pytest tests/test_concurrency.py -v

# watch the summary fallback engage (no API key configured)
python -c "
from app.services.llm import generate_pre_visit_summary
r = generate_pre_visit_summary({'symptoms':'Crushing chest pain and breathlessness','severity':'Severe'})
print(r.generated_by, r.data['urgency_level'])"

# watch the outbox: book something in the UI, then
curl -s localhost:8000/api/admin/notifications -b cookies.txt | python -m json.tool
```

---

## If you had another week

Worth being able to say, because it shows you know where the edges are:

- **Alembic migrations** instead of `create_all`. Fine for a project of this size, not for a
  schema that has to change in production.
- **Move the jobs to a separate worker process** once there is more than one web server, or
  guard each job with a PostgreSQL advisory lock, so two instances do not both drain the
  outbox.
- **A rate limit on login** and an account lockout after repeated failures.
- **Structured audit logging** of who changed what - a clinical system needs it.
- **A retry queue for calendar writes**, so a Google outage eventually reconciles rather than
  leaving `calendar_synced: false` forever.
- **Timezone per doctor** rather than one clinic timezone, if the clinic ever has more than
  one site.
