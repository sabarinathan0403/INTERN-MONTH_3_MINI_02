# Final Report — EventSync - Live Workshop Check-In (SRS 03)

## 1. Project Registration & Metadata
- **Assigned Project Title:** `EventSync - Live Workshop Check-In`
- **Framework Decision:** Flask 3.1.3 (Python) with SQLite WAL + Server-Sent Events (SSE)
- **SRS Version:** 2.0 (Brief 03 of 13)
- **Team / Student / Mentor:** Fill in Student ID, Batch, Department, Assigned Mentor, and Review Dates before submission.

---

## 2. Problem Description, Personas & Measurable Objectives
Student workshops require instant attendance counts and secure token-based check-ins without collecting unnecessary personal details (no Aadhaar, health, financial, or residential address data).

### Intended User Personas
1. **Participant (`participant`)**: Views active sessions, issues/refreshes their own short-lived check-in token, and monitors live seat availability.
2. **Volunteer Checker (`checker`)**: Operates a check-in kiosk, validates participant codes/tokens, prevents repeat or invalid entries, and monitors live session capacities.
3. **Event Organizer (`organizer`)**: Creates events and sessions, updates seat capacities, issues/revokes participant passes, reviews audit history, and exports CSV reports.

### Measurable Objectives & Acceptance Criteria
1. **Zero Double Counts:** `SUM(capacities.checked_in_count) == COUNT(*) FROM checkins WHERE status = 'ACCEPTED'` at all times, even under concurrent submissions.
2. **Strict Token & Session Validation:** Expired (e.g., 20s ago), revoked, closed-session, and over-capacity requests are rejected atomically with audit logs.
3. **Two-Browser Live Freshness:** Check-ins on Kiosk A appear on Dashboard/Kiosk B in real time via SSE (`/api/stream/live`), with visible `Last update` timestamp and explicit disconnected/stale alerts.

---

## 3. Role-Permission Matrix & Functional Requirements

| Capability / Endpoint | Unauthenticated | Participant | Volunteer Checker | Event Organizer |
| :--- | :---: | :---: | :---: | :---: |
| Sign In / Out (`/login`, `/logout`) | Login only | Yes | Yes | Yes |
| View Live Dashboard (`/dashboard`, `/api/live/summary`, `/api/stream/live`) | No (401/Redirect) | Yes | Yes | Yes |
| Participant Self-Pass (`/participant`, `/api/tokens/issue` for self) | No | Yes | No (403) | Yes |
| Check-In Kiosk (`/kiosk`, `/api/checkin`) | No | No (403) | Yes | Yes |
| View Audit Log (`/audit`, `/api/audit`) | No | No (403) | Yes | Yes |
| Manage Events / Sessions / Capacities / Revoke Codes (`/organizer`) | No | No (403) | No (403) | Yes |
| Export Audit CSV (`/audit/export`) | No | No (403) | No (403) | Yes |

All functional requirements **FR-01 through FR-08** are implemented and verified in `tests/test_eventsync.py`.

---

## 4. System Architecture, ER Model & State Transitions

### Architecture & Live Update Justification
- **Flask + Jinja2 + SSE:** SSE (`/api/stream/live`) pushes JSON snapshots over standard HTTP with zero external broker overhead. When the stream drops, `static/js/eventsync.js` transitions to polling fallback (`/api/live/summary`) and displays explicit `Stale` or `Disconnected` alerts.
- **SQLite WAL + `BEGIN IMMEDIATE`:** Serializes concurrent writers cleanly inside `immediate_transaction()` while permitting concurrent reads.

### Database Entity-Relationship Diagram
```mermaid
erDiagram
    users ||--o{ events : creates
    users ||--o{ participant_codes : owns
    users ||--o{ checkins : verifies
    events ||--|{ sessions : contains
    sessions ||--|| capacities : tracks
    sessions ||--o{ participant_codes : scopes
    sessions ||--o{ checkins : records
    participant_codes ||--o| checkins : redeems
```

### Check-In & Token State Transitions
```mermaid
stateDiagram-v2
    [*] --> ISSUED: Organizer/Participant issues token
    ISSUED --> REFRESHED: Participant refreshes short-lived TTL
    ISSUED --> REVOKED: Organizer revokes pass
    ISSUED --> EXPIRED: Current UTC > expires_at
    ISSUED --> CHECKED_IN: Atomic Kiosk Check-In (ACCEPTED)
    CHECKED_IN --> CHECKED_IN: Duplicate Scan Blocked (409 REJECTED)
```

---

## 5. Implementation Summary & Security Controls
- **CSRF Protection:** Session-bound token verified on all `POST`/`PATCH`/`PUT`/`DELETE` requests via hidden form field or `X-CSRF-Token` header.
- **Password Hashing:** `werkzeug.security.generate_password_hash` and `check_password_hash`.
- **Idempotency & Concurrency:** Client UUID `idempotency_key` stored in `idempotency_records`, backed by `UNIQUE(session_id, participant_code_id)` on `checkins` and `CHECK(checked_in_count <= max_seats)` on `capacities`.
- **CSV Export Safety:** `sanitize_csv_cell()` prevents spreadsheet formula injection (`=`, `+`, `-`, `@`).

---

## 6. Two-Browser & Concurrency Evidence
1. Open Window A as `checker_kiosk1` (`/kiosk`) and Window B as `organizer_lead` (`/dashboard`).
2. Submit `TKN-LIVE01` on Window A — Window B updates seat counters and recent check-ins automatically via SSE with UTC timestamp.
3. Click **Simulate Disconnect** (or stop the server) — the live status bar immediately switches to **Disconnected** and displays the connection alert banner.
4. Automated concurrency test `test_06_two_kiosks_concurrent_same_checkin_one_accepted` uses `threading.Barrier(2)` to prove two kiosks submitting `TKN-LIVE02` simultaneously yield strictly `1 x 201 ACCEPTED` and `1 x 409 CONFLICT`.

---

## 7. Automated QA Results
Run `python -m unittest discover -s tests -v` to verify all 8 end-to-end test suites covering valid check-in, 20s-expired token, double-scan, idempotent replay, invalid/closed session, revoked code, max seat capacity, concurrent race, RBAC bypass, CSRF, and optimistic locking.

---

## 8. Viva Preparation Quick Notes
- **Why Flask?** Minimal footprint, explicit SQL transaction control, native SSE support without extra brokers, clean blueprint modularization.
- **What happens on simultaneous update?** `BEGIN IMMEDIATE` serializes concurrent check-ins; `UNIQUE(session_id, participant_code_id)` rejects the second writer with `409`; session edits use optimistic `version` locking (`409 VERSION_CONFLICT`).
- **Who can change records?** Only authenticated `organizer` users can mutate events, sessions, capacities, or revoke tokens; `checker` users can only submit check-ins; `participant` users can only refresh their own token.
- **What if the client disconnects?** The SSE client detects stream interruption, switches to `/api/live/summary` polling, marks stale/offline states explicitly, and uses `idempotency_key` so retrying a check-in never double counts.
