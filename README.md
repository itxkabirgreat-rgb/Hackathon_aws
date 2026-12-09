# Trackify

Intelligent Lost & Found Matching, Fraud Detection and Item Recovery Platform for a university campus.

## 1. Overview and problem

Lost items are rarely reunited with their owners. Notice boards and group chats are unstructured, and handing a valuable item to the wrong person is a real risk. Trackify lets people file LOST and FOUND reports. A deterministic engine suggests ranked matches. A human verification and consent workflow then controls the recovery:

```
LOST report -> FOUND report -> automatic matching -> ranked suggestion -> owner notification
-> owner verification answer -> finder approval -> mutual contact consent
-> physical handover -> owner receipt confirmation -> RECOVERY COMPLETED
```

The engine never declares that an item belongs to someone. It only suggests candidates. Verification, approval and receipt are always done by people.

## 2. Features

- Registration, login and logout (session auth for the website, DRF token auth for the API).
- Lost and found reports with image upload (Pillow validation, EXIF orientation applied, EXIF stripped, 5 MB limit, dimension limit).
- Immediate, explainable matching on every new report, in either submission order.
- Rule-based fraud heuristics for reports and claims, with staff review in Django admin.
- Private verification question set by the finder. The owner's answer is visible only to the finder.
- Mutual contact consent. Contacts are never exposed before both sides agree.
- Handover marking, receipt confirmation, cancellation, and automatic cancellation of other suggestions after recovery.
- In-app, database-backed notifications (unread count, mark one read, mark all read).
- REST API with OpenAPI docs (Swagger UI and ReDoc).
- Bootstrap dashboard, report forms, match review pages and notification page.
- `seed_demo` management command for demo data.

## 3. Technology stack

Python 3.11, Django 5.2, Django REST Framework (+ authtoken), SQLite, RapidFuzz, Pillow, django-filter, drf-spectacular, django-environ, Django Templates + Bootstrap + custom CSS, pytest + pytest-django, Ruff, Git.
No React, Node, Docker, Redis, Celery, Channels, ML frameworks, external AI APIs or external notification services.

## 4. Architecture

Single Django app `reports` (modular monolith). Business logic lives only in services. The website and the API call the same workflow functions.

```
config/                  settings, root urls, wsgi/asgi
reports/
  models.py              Report, Match, Notification (persistence + basic validation)
  forms.py               website input validation
  serializers.py         API validation and output (role-specific match serializers)
  permissions.py         DRF permission classes
  views.py               thin web views
  api_views.py           thin API views
  urls.py                web and API routes
  admin.py               admin, fraud-clearing actions
  context_processors.py  unread notification badge
  services/
    images.py            validation, dHash, histogram, photo similarity
    matching.py          normalization, scoring, ranking, Match creation
    fraud.py             report and claim fraud heuristics
    workflow.py          every state transition (claim, respond, consent, handover, ...)
    notifications.py     idempotent notification creation and read state
  management/commands/seed_demo.py
  tests/                 test_matching, test_fraud, test_workflow, test_permissions, test_web, test_smoke, test_seed_demo
templates/               base, home, dashboard, registration/, reports/, matches/, notifications/
static/css/style.css
manage.py  pytest.ini  requirements.txt  .env.example
```

## 5. Database design

Three principal models plus `django.contrib.auth.User`. There is no custom user model and no Handover model. Handover data lives in `Match`.

- **Report**: `reporter` (FK User, CASCADE), `report_type` (LOST/FOUND), title, description, category (9 choices), brand_model, color, distinctive_features, location, event_datetime (timezone-aware, not in the future), optional image, `verification_question` (required for FOUND, blank for LOST), status (OPEN/CLAIM_PENDING/RESOLVED), `image_hash` (64-bit dHash as 16 hex chars), `image_hist` (24 normalized values), fraud_score/fraud_level/fraud_reasons/fraud_reviewed, timestamps. There is no stored verification answer.
- **Match**: `lost_report` and `found_report` (FKs to Report), `score` (0-100), `match_level` (STRONG/POSSIBLE/REVIEW), `attribute_scores`, `matching_reasons`, `confidence_note`, `status` (SUGGESTED, CLAIM_REQUESTED, APPROVED, CONTACT_SHARED, HANDOVER_PENDING, COMPLETED, REJECTED_BY_OWNER, REJECTED_BY_FINDER, CANCELLED), claim fields (`claim_answer`, `claim_requested_at`, claim fraud score/level/reasons/reviewed), `owner_contact_consent`, `finder_contact_consent`, contact notes, `finder_handed_over_at`, `owner_received_at`, timestamps. A database unique constraint covers `(lost_report, found_report)`. Check constraints cover score range, different reports, and valid status.
- **Notification**: `recipient` (FK User), `match` (FK Match), `notification_type`, title, message, `is_read`, `created_at`. Unique on `(recipient, match, notification_type)`, so creation is idempotent.

Relationships: User 1-N Report; Report 1-N Match (as lost or found side); User 1-N Notification; Match 1-N Notification.
Active claim states are CLAIM_REQUESTED, APPROVED, CONTACT_SHARED and HANDOVER_PENDING. A report cannot be in two active claims.

## 6. Matching algorithm

`reports/services/matching.py::generate_matches_for_report(report)` runs on every new report.

Eligibility (all required): opposite report types; different reporters; both OPEN; same category; found event time >= lost event time; neither report has uncleared HIGH fraud; pair not already stored; description similarity >= 40. Event date is not a scoring attribute.

Text normalization: lowercase, trim, punctuation normalization, space collapsing, small stopword list. Numbers, brand/model tokens and negations (not, without, no) are preserved. Synonyms (laptop/notebook, grey/gray, mobile/smartphone/cell phone -> phone) and campus aliases (cs, dept, lib) are normalized. Stored descriptions are never overwritten.

| Attribute | Weight | Method |
|---|---|---|
| Category | 20 | hard gate, 100 when equal |
| Brand/model | 15 | `fuzz.ratio` |
| Color | 10 | `fuzz.token_set_ratio` |
| Description (title + description) | 30 | 0.5 * token_set + 0.5 * token_sort; x0.8 if either side has fewer than 4 tokens |
| Location | 15 | `fuzz.token_set_ratio` |
| Distinctive features | 10 | `fuzz.token_set_ratio` |

Missing optional attributes (brand/model, color, distinctive features) are removed from both numerator and denominator: `text_score = sum(score * weight) / sum(available weights)`.

Photo support (only when both reports have images and the text gate passed): `photo = 0.60 * dHash_similarity + 0.40 * histogram_similarity`, then `final = max(text, 0.75 * text + 0.25 * photo)`. A photo can support a match but never creates one. If photo processing fails, matching continues text-only.

Thresholds: 80-100 STRONG, 65-79.99 POSSIBLE, 55-64.99 REVIEW, below 55 no Match. Results are sorted by score descending, then earlier creation time. At most 10 suggestions are stored per new report. The LOST owner is notified for each one. Each Match stores per-attribute scores, dynamically generated reasons and a confidence note.

## 7. Fraud detection

`reports/services/fraud.py` is rule-based. Each triggered rule is stored as a readable reason. Levels: 0-29 LOW, 30-59 MEDIUM, 60+ HIGH (score capped at 100). These are heuristics, not proof of wrongdoing.

Report rules: reused photo by a different user in a report of the same type with dHash hamming <= 4 (+50); same user reusing a photo in >= 2 other own reports (+40); contact bait in the public description such as phone numbers, URLs, WhatsApp or Telegram (+25); >= 5 reports within the previous hour (+30); description >= 95% similar to the user's earlier description (+20); account younger than 10 minutes (+10).

Claim rules: >= 3 claims in the last 24 hours (+25), >= 5 (+40 instead); >= 2 earlier finder-rejected claims (+25); answer shorter than 3 characters (+30); account younger than 10 minutes (+15).

Behavior: LOW and MEDIUM reports stay OPEN and are matched (MEDIUM records reasons). A HIGH report is saved but excluded from matching until staff clear it in admin. The admin action "Clear selected high-risk reports and retry matching" marks it reviewed and re-runs matching. A MEDIUM claim is allowed, the finder is notified and sees the warning. A HIGH claim is blocked, its reasons are stored on the Match, statuses stay unchanged, and staff can clear it so the owner can retry. Nothing is ever deleted automatically.

## 8. Verification and recovery workflow

| Step | Actor | Result |
|---|---|---|
| Suggestion | system | Match SUGGESTED, LOST owner notified |
| Decline | LOST owner | REJECTED_BY_OWNER, reports stay OPEN |
| Claim with answer to the finder's private question | LOST owner | CLAIM_REQUESTED, both reports CLAIM_PENDING, finder notified |
| Accept | FOUND owner | APPROVED, owner notified |
| Reject | FOUND owner | REJECTED_BY_FINDER, reports back to OPEN |
| Contact consent | each participant | when both agree: CONTACT_SHARED, both notified |
| Mark handed over | FOUND owner | HANDOVER_PENDING, owner notified |
| Confirm receipt | LOST owner | COMPLETED, both reports RESOLVED, other SUGGESTED matches CANCELLED, finder notified (RECOVERY_COMPLETED) |
| Cancel | either participant | allowed in CLAIM_REQUESTED, APPROVED, CONTACT_SHARED; reports back to OPEN |

Every transition checks the user, the Match status and both Report statuses inside a short `transaction.atomic()`.

## 9. Installation

```bash
git clone <repo-url> && cd Hackathon_aws
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env     # then edit SECRET_KEY
```

## 10. Environment configuration

`.env` (never committed; see `.env.example`):

```
SECRET_KEY=<long random string>
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1
```

Generate a key: `python -c "import secrets; print(secrets.token_urlsafe(50))"`.

## 11. Migrations and server

```bash
python manage.py migrate
python manage.py createsuperuser     # for /admin/ (staff review)
python manage.py runserver
```

Open http://127.0.0.1:8000/. Swagger UI is at `/api/docs/`, ReDoc at `/api/redoc/`, schema at `/api/schema/`.

## 12. Demo data

```bash
python manage.py seed_demo
```

Creates `demo_owner` and `demo_finder` with random passwords printed to the terminal. Passwords are regenerated every run, and nothing is stored in source. Reports are created through the real fraud and matching services:

1. A strong smartphone pair with similar generated photos.
2. A weaker text-only wallet pair.
3. A different-category pair (keys vs. book) that does not match.
4. A found event earlier than the lost event (excluded).
5. A FOUND report reusing the finder's photo, with contact bait in the text. It is flagged HIGH and left for staff review.

Rerunning skips reports that already exist (same reporter and title). To replay the recovery journey from the start, delete `db.sqlite3`, run `migrate`, then `seed_demo`.

## 13. API reference

Base path `/api/`. Authenticate with `Authorization: Token <token>`.

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/auth/register/` | create user, returns token and safe user data |
| POST | `/api/auth/login/` | returns token |
| POST | `/api/auth/logout/` | deletes token |
| GET, POST | `/api/reports/` | list own reports, create report (JSON or multipart), returns fraud info. `suggestions` is filled only for LOST reports (finders never see SUGGESTED matches). The raw upload is not stored, only the re-encoded EXIF-stripped copy. Staff match views show consent state but not contact notes |
| GET | `/api/reports/mine/` | own reports, newest first |
| GET | `/api/reports/{id}/` | report detail (reporter or staff) |
| GET | `/api/matches/` | matches visible to the user |
| GET | `/api/matches/{id}/` | role-specific match detail |
| POST | `/api/matches/{id}/claim/` | `{"answer": "..."}` (LOST owner) |
| POST | `/api/matches/{id}/decline/` | LOST owner |
| POST | `/api/matches/{id}/respond/` | `{"decision": "accept"\|"reject"}` (FOUND owner) |
| POST | `/api/matches/{id}/contact-consent/` | `{"consent": true, "contact_note": "..."}` |
| GET | `/api/matches/{id}/contacts/` | contacts after mutual consent |
| POST | `/api/matches/{id}/handover/mark/` | FOUND owner |
| POST | `/api/matches/{id}/handover/confirm/` | LOST owner |
| POST | `/api/matches/{id}/cancel/` | either participant |
| GET | `/api/notifications/` | own notifications |
| POST | `/api/notifications/{id}/read/` | mark one read |
| POST | `/api/notifications/read-all/` | mark all read |
| GET | `/api/schema/`, `/api/docs/`, `/api/redoc/` | OpenAPI documentation |

### cURL examples

```bash
B=http://127.0.0.1:8000/api

# Register (returns {"token": "...", "user": {...}})
curl -s -X POST $B/auth/register/ -H 'Content-Type: application/json' \
  -d '{"username":"ali","email":"ali@example.com","password":"S3cure-pass-phrase!"}'

# Login
curl -s -X POST $B/auth/login/ -H 'Content-Type: application/json' \
  -d '{"username":"ali","password":"S3cure-pass-phrase!"}'

TOKEN=<token>

# Create a LOST report
curl -s -X POST $B/reports/ -H "Authorization: Token $TOKEN" -H 'Content-Type: application/json' -d '{
  "report_type":"LOST","title":"Black Samsung phone","description":"Black Samsung smartphone with blue case lost in the library",
  "category":"ELECTRONICS","brand_model":"Samsung Galaxy","color":"black","location":"Main Library",
  "event_datetime":"2025-01-10T09:00:00Z"}'

# Create a FOUND report with photo (multipart)
curl -s -X POST $B/reports/ -H "Authorization: Token $FINDER_TOKEN" \
  -F report_type=FOUND -F title="Found Samsung phone" -F description="Black Samsung phone found on a desk" \
  -F category=ELECTRONICS -F location="Library" -F event_datetime=2025-01-10T12:00:00Z \
  -F verification_question="What sticker is on the case?" -F image=@phone.jpg

# Owner claims with an answer
curl -s -X POST $B/matches/1/claim/ -H "Authorization: Token $TOKEN" -H 'Content-Type: application/json' -d '{"answer":"A space sticker"}'

# Finder accepts
curl -s -X POST $B/matches/1/respond/ -H "Authorization: Token $FINDER_TOKEN" -H 'Content-Type: application/json' -d '{"decision":"accept"}'

# Both consent (run once per user)
curl -s -X POST $B/matches/1/contact-consent/ -H "Authorization: Token $TOKEN" -H 'Content-Type: application/json' -d '{"consent":true,"contact_note":"Library desk"}'

# Contacts (after both consented)
curl -s $B/matches/1/contacts/ -H "Authorization: Token $TOKEN"

# Finder marks handover, owner confirms receipt
curl -s -X POST $B/matches/1/handover/mark/ -H "Authorization: Token $FINDER_TOKEN"
curl -s -X POST $B/matches/1/handover/confirm/ -H "Authorization: Token $TOKEN"
```

## 14. Testing

```bash
python -m pytest -v
ruff check .
python manage.py check
python manage.py makemigrations --check --dry-run
python -m pip check
```

Suites: matching, fraud, workflow (including the full Ali/Sara smartphone acceptance test), permissions, web views, API smoke, seed_demo.

Results from the final verification run in this environment: `manage.py check` clean; `makemigrations --check` reports no changes; `migrate` applied; `pytest -v` 115 passed (114 before the seed_demo test was added, plus 1); `ruff check .` all checks passed; `pip check` no broken requirements. A live `runserver` smoke test returned 200 for `/`, `/register/`, `/login/`, `/admin/login/`, `/api/docs/`, `/api/redoc/`, `/api/schema/`. It returned 302 to login for `/dashboard/`, `/reports/new/`, `/reports/mine/`, `/matches/`, `/notifications/` and `/admin/` when anonymous, and 200 for the same pages after a web login. The full recovery journey was run with curl against the live server using the seeded demo accounts (COMPLETED, owner report RESOLVED, finder received RECOVERY_COMPLETED).

## 15. Five-minute judge demo

1. `python manage.py migrate && python manage.py seed_demo`, then `python manage.py runserver` (note the printed passwords).
2. Open `/`. Explain the workflow, then log in as `demo_owner` at `/login/`.
3. `/dashboard/`: real counts and the unread notification badge. `/matches/`: the smartphone match with score, level, attribute breakdown and reasons. The wallet pair shows a lower, text-only score.
4. Open the smartphone match. Read the finder's verification question and submit an answer (claim).
5. Log in as `demo_finder` in a private window. Notifications show the claim. Open the match, read the answer, accept.
6. Both users give contact consent. Show that contacts appear only after the second consent.
7. Finder marks handed over. Owner confirms receipt. Match is COMPLETED, both reports RESOLVED, finder gets RECOVERY_COMPLETED.
8. `/admin/` (superuser): show the HIGH-risk copied-photo report with its fraud reasons and the "Clear selected high-risk reports and retry matching" action.
9. `/api/docs/`: show the same workflow exposed through the API.

## 16. Known limitations

- Matching is lexical (RapidFuzz) and photo similarity uses only dHash and colour histograms. It cannot recognise semantics or confirm that two photos show the same object.
- Fraud rules are heuristics and can produce false positives. HIGH results need staff review.
- Notifications are in-app only and update on page load, not in real time.
- SQLite has no row-level locking. Transitions use short atomic transactions with state rechecks, so concurrent edits are guarded but not serialized.
- Contact sharing exposes registered emails and optional notes only. Identity of users is not verified beyond registration.
- Cancellation after handover is not available and needs staff intervention.
- Email addresses are unique at the application level (case-insensitive), not by a database constraint.
- `seed_demo` skips existing reports, so the demo journey is replayable only from a fresh database.
- Uploaded media is stored on the local filesystem and is not committed.
