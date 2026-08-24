# CareBridge Clinic

A healthcare appointment and follow-up platform with three portals - patient, doctor and
admin. Patients describe their symptoms while booking; the doctor gets a prepared briefing
with an urgency level before the consultation; the patient gets a plain-language summary and
medication reminders afterwards. Both sides are kept informed by email and Google Calendar.

---

## Contents

1. [What it does](#what-it-does)
2. [Tech stack](#tech-stack)
3. [Quick start](#quick-start)
4. [Demo accounts](#demo-accounts)
5. [Project structure](#project-structure)
6. [Database schema](#database-schema)
7. [API reference](#api-reference)
8. [Summary prompts](#summary-prompts)
9. [Email setup](#email-setup)
10. [Google Calendar setup](#google-calendar-setup)
11. [Background jobs](#background-jobs)
12. [Tests](#tests)
13. [Deployment](#deployment)
14. [Design notes](#design-notes)

---

## What it does

**Patient portal**
- Register and sign in
- Search doctors by specialisation or name
- See live availability for the next 14 days
- Reserve a slot for 10 minutes while filling in a symptom form
- Confirm the booking, receive an email and a calendar invitation
- Cancel or reschedule
- Read a plain-language summary of the visit afterwards

**Doctor portal**
- Day-by-day schedule
- Pre-visit briefing for each patient: urgency level, chief complaint, three suggested questions
- Submit consultation notes, a diagnosis, a follow-up date and prescriptions
- The patient summary and the medication reminder schedule are produced automatically

**Admin portal**
- Create doctors with specialisation, working days, working hours and slot length
- Activate or deactivate a doctor
- Mark leave days - existing bookings on that date are cancelled and those patients emailed
- Live operational counters
- The email outbox with per-message retry state

---

## Tech stack

| Layer | Choice | Why |
| --- | --- | --- |
| API | FastAPI | Type-driven validation and an OpenAPI document generated from the code |
| ORM | SQLModel (SQLAlchemy 2 + Pydantic) | One model definition for both the table and the validation |
| Database | SQLite by default, PostgreSQL in production | Runs with zero setup locally; real row locking in production |
| Auth | JWT (HS256), bcrypt | Stateless API tokens; an HttpOnly cookie for the browser portals |
| Frontend | Jinja2 templates, compiled Tailwind CSS, vanilla JavaScript | One deployable service, no build step at runtime, no CDN dependency |
| Summaries | Google Gemini over REST, with a deterministic fallback | Free tier; the fallback means the clinic never stops working |
| Email | SMTP, or a console backend for development | Works with Gmail, Resend, Mailgun or SendGrid without code changes |
| Calendar | Google Calendar API with OAuth 2.0 | Per-user tokens, events on both participants' calendars |
| Jobs | APScheduler | Periodic sweeps; state lives in the database, so jobs are restartable |
| Tests | pytest | Includes a real 20-thread concurrency test |

---

## Quick start

Requires Python 3.11 or newer.

```bash
# 1. create and activate a virtual environment
python -m venv .venv
source .venv/bin/activate           # Windows: .venv\Scripts\activate

# 2. install
pip install -r requirements.txt

# 3. configure (optional - it runs fine with the defaults)
cp .env.example .env

# 4. create demo data
python seed.py

# 5. run
uvicorn app.main:app --reload
```

Open <http://localhost:8000>. Interactive API documentation is at
<http://localhost:8000/docs>.

With no `.env` at all the application uses SQLite, prints emails to the console instead of
sending them, and produces summaries with the built-in rule-based generator. Nothing is
required to see the whole system work.

### Rebuilding the stylesheet

The Tailwind output is committed, so you only need this after editing a template:

```bash
npm install
npx tailwindcss -i tailwind.input.css -o app/static/tailwind.css --minify
```

---

## Demo accounts

`python seed.py` creates these. The password for every one is `Password123`.

| Role | Email | Notes |
| --- | --- | --- |
| Admin | `admin@clinic.test` | Manage doctors, leave, outbox |
| Doctor | `dr.rao@clinic.test` | Cardiology, Mon-Fri 09:00-15:00, 30 min |
| Doctor | `dr.khan@clinic.test` | Dermatology, Mon/Wed/Fri 10:00-16:00, 20 min |
| Doctor | `dr.iyer@clinic.test` | General Medicine, Mon-Sat 08:30-13:30, 15 min |
| Doctor | `dr.mehta@clinic.test` | Orthopaedics, Tue/Thu/Sat 11:00-17:00, 30 min |
| Patient | `asha@example.test` | |
| Patient | `rohit@example.test` | |
| Patient | `fatima@example.test` | |

---

## Project structure

```
app/
  main.py               application entry point, router wiring, health check
  config.py             settings, read from environment or .env
  clock.py              the single source of "what time is it"
  database.py           engine and session helpers
  models.py             every database table
  schemas.py            request and response models for the API
  security.py           password hashing, JWT, role dependencies
  routers/
    auth.py             register, login, logout, me
    admin.py            doctor profiles, leave, outbox, stats
    doctors.py          search and availability
    appointments.py     hold, book, cancel, reschedule, notes
    integrations.py     Google Calendar OAuth flow
    pages.py            server-rendered portal pages
  services/
    booking.py          the booking engine (holds, races, leave)
    slots.py            slot generation
    visits.py           post-visit notes, summary, reminder scheduling
    llm.py              summary generation, validation and fallback
    notifications.py    the email outbox and message bodies
    email_service.py    SMTP and console transports
    calendar_service.py Google Calendar operations
  jobs/
    scheduler.py        the five background jobs
  templates/            login, patient, doctor, admin
  static/               compiled stylesheet
tests/
  test_concurrency.py   20 threads racing for one slot
seed.py                 demo data
```

---

## Database schema

```
users                    id, email (unique), password_hash, full_name, phone,
                         role (patient|doctor|admin), is_active, created_at

doctor_profiles          id, user_id (unique -> users), specialisation, qualification,
                         bio, consultation_fee, working_days ("0,1,2,3,4"),
                         work_start, work_end, slot_duration_minutes, is_active

leave_days               id, doctor_id -> doctor_profiles, leave_date, reason
                         UNIQUE (doctor_id, leave_date)

slots                    id, doctor_id -> doctor_profiles, start_at, end_at,
                         status (available|held|booked|blocked),
                         held_by_patient_id -> users, held_until
                         UNIQUE (doctor_id, start_at)          <- prevents double booking

appointments             id, slot_id (unique -> slots), doctor_id, patient_id,
                         start_at, end_at, status (confirmed|cancelled|completed),
                         reason_for_visit, cancellation_reason, reminder_sent,
                         patient_event_id, doctor_event_id, created_at, updated_at

symptom_reports          id, appointment_id (unique -> appointments),
                         symptoms, duration, severity, existing_conditions,
                         current_medications, allergies,
                         urgency_level, chief_complaint, suggested_questions (JSON),
                         generated_by (model|fallback), model_name, generation_error

visit_notes              id, appointment_id (unique -> appointments),
                         clinical_notes, diagnosis, follow_up_date,
                         patient_summary, medication_schedule (JSON),
                         follow_up_steps (JSON), generated_by, model_name

prescriptions            id, appointment_id, patient_id, medicine_name, dosage,
                         times_per_day, duration_days, instructions, start_date

medication_reminders     id, prescription_id, patient_id, due_at, queued
                         UNIQUE (prescription_id, due_at)      <- makes reminders idempotent

notifications            id, recipient_email, recipient_name, subject, body, category,
                         status (pending|sent|failed|dead), attempts, last_error,
                         next_attempt_at, sent_at, appointment_id

google_credentials       id, user_id (unique -> users), token, refresh_token,
                         token_uri, scopes, expiry, connected_at
```

Two unique constraints do the heavy lifting: `slots (doctor_id, start_at)` makes a
duplicate booking impossible at the storage layer, and
`medication_reminders (prescription_id, due_at)` means the reminder job can run twice
without a patient being messaged twice.

---

## API reference

Every endpoint is documented interactively at `/docs`. Authentication accepts either
`Authorization: Bearer <token>` or the `access_token` cookie set at login.

### Auth

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| POST | `/api/auth/register` | public | Create a patient account |
| POST | `/api/auth/login` | public | Returns a token and sets the session cookie |
| POST | `/api/auth/logout` | any | Clears the cookie |
| GET | `/api/auth/me` | any | Current user |

### Doctors and availability

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| GET | `/api/doctors/specialisations` | any | Distinct specialisations |
| GET | `/api/doctors?specialisation=&name=` | any | Search |
| GET | `/api/doctors/{id}/slots?from_date=&to_date=` | any | Bookable slots |

### Appointments

| Method | Path | Role | Purpose |
| --- | --- | --- | --- |
| POST | `/api/appointments/hold` | patient | Reserve a slot for 10 minutes |
| POST | `/api/appointments/release` | patient | Give a hold back |
| POST | `/api/appointments` | patient | Confirm booking with the symptom form |
| GET | `/api/appointments/mine` | any | Own appointments |
| GET | `/api/appointments/doctor/schedule?on_date=` | doctor | One day's list |
| GET | `/api/appointments/{id}` | owner | One appointment |
| POST | `/api/appointments/{id}/cancel` | owner | Cancel and notify |
| POST | `/api/appointments/{id}/reschedule` | patient | Move to another slot |
| GET | `/api/appointments/{id}/pre-visit` | owner | Urgency, complaint, questions |
| POST | `/api/appointments/{id}/visit-note` | doctor | Notes, diagnosis, prescriptions |
| GET | `/api/appointments/{id}/visit-note` | owner | Patient-facing summary |

### Admin

| Method | Path | Purpose |
| --- | --- | --- |
| POST | `/api/admin/doctors` | Create a doctor and generate slots |
| GET | `/api/admin/doctors` | List |
| PATCH | `/api/admin/doctors/{id}` | Edit profile or working hours |
| GET | `/api/admin/doctors/{id}/leave` | Leave days |
| POST | `/api/admin/doctors/{id}/leave` | Mark leave, cancel and notify affected bookings |
| DELETE | `/api/admin/doctors/{id}/leave/{leave_id}` | Remove leave, reopen slots |
| GET | `/api/admin/notifications` | The email outbox with retry state |
| GET | `/api/admin/stats` | Operational counters |

### Integrations and system

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/integrations/google/status` | Whether Calendar is configured and connected |
| GET | `/integrations/google/connect` | Start the OAuth consent flow |
| GET | `/integrations/google/callback` | OAuth redirect target |
| POST | `/integrations/google/disconnect` | Forget the stored tokens |
| GET | `/health` | Liveness probe used by the host |

### Status codes

| Code | Meaning here |
| --- | --- |
| 400 | The request is invalid (slot in the past, wrong doctor for a reschedule) |
| 401 | Not signed in |
| 403 | Signed in, wrong role |
| 404 | Not found, or found but not yours |
| 409 | The slot was taken while you were deciding - refresh availability |

### Example: booking

```bash
TOKEN=$(curl -s -X POST localhost:8000/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"email":"asha@example.test","password":"Password123"}' | jq -r .access_token)

curl -s -X POST localhost:8000/api/appointments/hold \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"slot_id": 1}'

curl -s -X POST localhost:8000/api/appointments \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{
        "slot_id": 1,
        "reason_for_visit": "Chest discomfort",
        "symptom_form": {
          "symptoms": "Chest pain radiating to the left arm since this morning",
          "duration": "6 hours",
          "severity": "Severe",
          "existing_conditions": "Hypertension",
          "current_medications": "Amlodipine 5mg",
          "allergies": "None"
        }
      }'
```

---

## Summary prompts

Both prompts live in `app/services/llm.py` as module constants, so they are versioned with
the code and can be reviewed in a diff. Both demand strict JSON, and the response is
validated against a required shape before it is stored - an answer with a missing field or
an urgency value outside Low/Medium/High is rejected and the fallback is used instead.

### Pre-visit briefing

```
You are a clinical intake assistant preparing a briefing for a doctor.

Analyse these symptoms and return: urgency level (Low / Medium / High), chief complaint,
and three suggested questions for the doctor.

Patient-reported information:
- Symptoms: {symptoms}
- Duration: {duration}
- Severity as described by patient: {severity}
- Existing conditions: {existing_conditions}
- Current medications: {current_medications}
- Known allergies: {allergies}

Rules:
- "High" means the description contains red-flag features that warrant being seen urgently.
- "Medium" means the problem is persistent, worsening, or affects daily function.
- "Low" means a routine or mild complaint.
- The chief complaint must be one sentence in clinical language, under 25 words.
- The three questions must be ones the DOCTOR should ask the patient at the visit.
- Do not diagnose, do not prescribe, do not invent information that was not provided.

Return ONLY valid JSON in exactly this shape:
{"urgency_level": "Low|Medium|High", "chief_complaint": "string",
 "suggested_questions": ["string", "string", "string"]}
```

### Post-visit summary

```
You are helping a clinic explain a consultation to the patient.

Convert these clinical notes into a patient-friendly summary with medication schedule and
follow-up steps.

Clinical notes: {clinical_notes}
Diagnosis recorded by the doctor: {diagnosis}
Prescribed medicines: {prescriptions}
Follow-up date: {follow_up_date}

Rules:
- Write at roughly a 12-year-old reading level, warm and plain, second person ("you").
- Do not add any medicine, dose or instruction that is not in the list above.
- Do not contradict or reinterpret the diagnosis.
- The summary must be 3 to 5 sentences.
- Each medication schedule line must name the medicine, the dose, when to take it and for
  how long.
- Follow-up steps must be concrete actions the patient can take.

Return ONLY valid JSON in exactly this shape:
{"patient_summary": "string", "medication_schedule": ["string"], "follow_up_steps": ["string"]}
```

### When generation fails

Every failure - a timeout, an HTTP error, malformed JSON, a missing field, a bad urgency
value - falls through to a deterministic generator in the same module. The pre-visit
fallback classifies urgency from a red-flag keyword list (chest pain, breathlessness,
bleeding, stroke symptoms and so on), takes the chief complaint from the patient's own first
sentence, and supplies three standard history-taking questions. The post-visit fallback
builds the summary and the medication schedule directly from the prescription rows, which
are structured data and need no interpretation.

The record stores which path was used (`generated_by`) and the error text, so a degraded
summary is visible in the interface rather than silently passed off as a full one.

---

## Email setup

Set `EMAIL_BACKEND=console` (the default) and every message is written to the application
log, including its full body. This is enough to demonstrate the whole notification system.

For real delivery set `EMAIL_BACKEND=smtp` and fill in the SMTP variables. Two options that
take about two minutes:

**Gmail** - enable 2-step verification on the account, then create an App Password
(Google Account > Security > App passwords). Use `smtp.gmail.com`, port 587, your address as
`SMTP_USER` and the 16-character app password as `SMTP_PASSWORD`.

**Resend** - sign up at resend.com, create an API key, then use `smtp.resend.com`, port 587,
`resend` as `SMTP_USER` and the API key as `SMTP_PASSWORD`.

Nothing is sent directly from a request. Every message is written to the `notifications`
table in the same transaction as the change that caused it, and a background worker delivers
it with exponential backoff (1, 2, 4, 8, 16 minutes, capped at 30). After five failed
attempts a message is marked `dead` and shown in red on the admin outbox.

---

## Google Calendar setup

Six steps, about ten minutes.

1. Go to <https://console.cloud.google.com> and create a project.
2. **APIs & Services > Library** > search for **Google Calendar API** > **Enable**.
3. **APIs & Services > OAuth consent screen** > choose **External** > fill in the app name
   and your email. Under **Scopes** add
   `https://www.googleapis.com/auth/calendar.events`. Under **Test users**, add every Google
   account you plan to sign in with - while the app is unpublished only listed test users
   can consent.
4. **APIs & Services > Credentials > Create credentials > OAuth client ID** > application
   type **Web application**.
5. Under **Authorised redirect URIs** add exactly:
   - `http://localhost:8000/integrations/google/callback` for local use
   - `https://YOUR-APP.onrender.com/integrations/google/callback` once deployed
6. Copy the client ID and secret into `.env` as `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`,
   and set `GOOGLE_REDIRECT_URI` to the matching URI.

Restart the application. "Connect Google Calendar" now appears in the portal header. Each
user connects their own account once; tokens are stored per user in `google_credentials` and
refreshed automatically.

What happens then:

| Event | Calendar action |
| --- | --- |
| Booking confirmed | An event is created on the patient's and the doctor's calendars |
| Rescheduled | Both existing events are updated in place |
| Cancelled | Both events are deleted |

If a user has not connected Google, or the API returns an error, the appointment is still
created - the calendar step is best effort and the response reports `calendar_synced: false`.

---

## Background jobs

Five jobs run inside the application process (APScheduler). Set `ENABLE_SCHEDULER=false` to
turn them off, which is what the test suite does.

| Job | Every | Purpose |
| --- | --- | --- |
| `process_outbox` | 30 seconds | Send queued email, apply backoff, retire dead messages |
| `release_expired_holds` | 1 minute | Return abandoned slot holds to the pool |
| `send_appointment_reminders` | 15 minutes | Queue reminders 24 hours before an appointment |
| `send_medication_reminders` | 10 minutes | Queue each prescribed dose as it falls due |
| `top_up_slots` | 01:00 daily | Extend the rolling 14-day booking horizon |

Each job takes its work from the database and marks what it has done, so running twice or
restarting mid-batch is harmless.

---

## Tests

```bash
pytest -q
```

`tests/test_concurrency.py` is the interesting one. It launches twenty threads, each with
its own database session exactly as twenty simultaneous web requests would have, and points
all of them at the same slot:

- `test_only_one_patient_can_hold_a_slot` - exactly one hold succeeds, nineteen get 409
- `test_only_one_booking_survives_a_race` - exactly one appointment row exists afterwards
- `test_expired_hold_is_reclaimed` - an abandoned hold is reusable, and the sweeper clears it

---

## Deployment

### Render (recommended - free tier, no card)

1. Push this repository to GitHub.
2. In Render choose **New + > Blueprint** and select the repository. `render.yaml` provisions
   the web service and a PostgreSQL database, and generates `SECRET_KEY` for you.
3. After the first deploy, set these in the service's **Environment** tab:
   - `APP_BASE_URL` - your live URL, e.g. `https://carebridge-clinic.onrender.com`
   - `LLM_API_KEY` - your Gemini key (leave blank to run on the fallback generator)
   - `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI` - if using Calendar
   - `EMAIL_BACKEND=smtp` plus the SMTP variables - if sending real email
4. Add the deployed callback URL to the Google Cloud credentials (step 5 above).

The free tier sleeps after inactivity; the first request afterwards takes about thirty
seconds. Background jobs pause while the service is asleep and resume on wake - queued email
is delivered then, because it is stored in the database rather than in memory.

### Railway or Fly.io

Both detect the `Dockerfile`. Provision a PostgreSQL add-on, set `DATABASE_URL` to its
connection string, then set the same environment variables as above.

---

## Design notes

The system design write-up covering double-booking prevention, doctor leave conflicts, the
slot hold mechanism and notification failure handling is in **[DESIGN.md](DESIGN.md)**.

A file-by-file explanation of the code is in **[WALKTHROUGH.md](WALKTHROUGH.md)**.
